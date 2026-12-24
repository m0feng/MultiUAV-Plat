#!/usr/bin/env python3
"""Headless MultiUAV-Plat Benchmark Runner (supports single- and multi-worker parallel execution).

Reproduces the official controller/check_ui/agent_checker.py workflow and scoring
metrics (Task Pass, Avg. Check, Global Check, Fully Failed) without needing a GUI.

Parallelism model (`--workers N`):
- MultiUAV-Plat's simulation server maintains a single global `current_session_id`.
- Tasks inside the same session run strictly sequentially (preserving exact CheckUI semantics).
- Independent sessions run concurrently across `N` worker processes, each with its own
  dedicated headless simulation server on `port + worker_id` and its own `UAVControlAgent`.
- A single writer in the parent process appends to `results.jsonl` and atomically updates
  `summary.json`, keeping `--resume` safe across restarts or worker count changes.

Secrets (LLM API URL & API key) are read strictly from environment variables
(`QWEN_API_BASE_URL` / `LLM_BASE_URL` / `OPENAI_BASE_URL` and
`QWEN_API_KEY` / `LLM_API_KEY` / `OPENAI_API_KEY`) and never written to disk.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import json
import multiprocessing as mp
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import time
import traceback
from typing import Any, Dict, List, Optional, Set, Tuple
import zipfile

import requests

# Clear proxy env vars (including lowercase no_proxy with IPv6 CIDRs that can break httpx)
# before importing langchain_ollama / httpx-based modules.
for _proxy_key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "no_proxy"):
    os.environ.pop(_proxy_key, None)
os.environ["NO_PROXY"] = "*"

REPO_DIR = Path(__file__).resolve().parent.parent
BENCHMARK_ZIP = REPO_DIR / "benchmark" / "benchmark.zip"
sys.path.insert(0, str(REPO_DIR / "server"))
sys.path.insert(0, str(REPO_DIR / "agent4drone"))

from config.privilege_keys import ADMIN_PRIVILEGE_KEYS  # noqa: E402
from langchain_core.callbacks import BaseCallbackHandler  # noqa: E402
from uav_agent import (  # noqa: E402
    UAVControlAgent,
    resolve_llm_api_key,
    resolve_llm_base_url,
)


class TaskTimeoutException(Exception):
    """Raised when a single task exceeds the configured wall-clock timeout."""


class TimeoutCallback(BaseCallbackHandler):
    """Enforces wall-clock timeout before every chat model, LLM, tool, or chain step."""

    raise_error = True

    def __init__(self, deadline: float, timeout_seconds: float):
        super().__init__()
        self.deadline = deadline
        self.timeout_seconds = timeout_seconds

    def _check(self) -> None:
        if time.monotonic() > self.deadline:
            raise TaskTimeoutException(f"Task exceeded timeout of {self.timeout_seconds:.0f}s")

    def on_chat_model_start(self, serialized: Dict[str, Any], messages: Any, **kwargs: Any) -> Any:
        self._check()

    def on_llm_start(self, serialized: Dict[str, Any], prompts: List[str], **kwargs: Any) -> Any:
        self._check()

    def on_tool_start(self, serialized: Dict[str, Any], input_str: str, **kwargs: Any) -> Any:
        self._check()

    def on_chain_start(self, serialized: Dict[str, Any], inputs: Dict[str, Any], **kwargs: Any) -> Any:
        self._check()


def list_benchmark_sessions(filter_substr: Optional[str] = None, session_name: Optional[str] = None) -> List[str]:
    with zipfile.ZipFile(BENCHMARK_ZIP) as zf:
        files = sorted(name for name in zf.namelist() if name.endswith(".json"))
    if session_name:
        matches = [f for f in files if f == session_name or Path(f).stem == session_name]
        if not matches:
            matches = [f for f in files if session_name.lower() in f.lower()]
        if not matches:
            raise SystemExit(f"No session matching {session_name!r} in {BENCHMARK_ZIP}")
        return matches
    if filter_substr:
        tokens = [tok.strip().lower() for tok in filter_substr.split(",") if tok.strip()]
        files = [f for f in files if all(tok in f.lower() for tok in tokens)]
        if not files:
            raise SystemExit(f"No sessions matching filter {filter_substr!r} in {BENCHMARK_ZIP}")
    return files


def load_session_json(session_file: str) -> Dict[str, Any]:
    with zipfile.ZipFile(BENCHMARK_ZIP) as zf:
        return json.loads(zf.read(session_file))


def parse_session_category(session_file: str) -> Tuple[str, str]:
    stem = Path(session_file).stem
    for difficulty in ("Easy", "Intermediate", "Moderate", "Hard", "Extreme"):
        marker = f"_{difficulty}_"
        if marker in stem:
            scenario = stem.split(marker, 1)[0]
            return scenario, difficulty
    return "Unknown", "Unknown"


def evaluate_execution_check_node(
    session_http: requests.Session,
    uav_base_url: str,
    admin_headers: Dict[str, str],
    node: Any,
    session_id: str,
    depth: int = 0,
) -> Tuple[bool, List[Dict[str, Any]]]:
    """Exact headless equivalent of controller/check_ui/agent_checker.py::evaluate_execution_check_node."""
    if not isinstance(node, dict):
        return False, [{"type": "error", "error": "Invalid node structure", "depth": depth}]

    if "checks" in node:
        logic = str(node.get("logic", "and")).lower()
        checks = node.get("checks") or []
        details: List[Dict[str, Any]] = [
            {"type": "group", "logic": logic.upper(), "depth": depth, "count": len(checks)}
        ]
        results: List[bool] = []
        for child in checks:
            child_ok, child_details = evaluate_execution_check_node(
                session_http, uav_base_url, admin_headers, child, session_id, depth + 1
            )
            results.append(child_ok)
            details.extend(child_details)

        if logic == "and":
            final_result = all(results) if results else True
        elif logic == "or":
            final_result = any(results) if results else False
        elif logic == "not":
            final_result = (not all(results)) if results else True
        else:
            final_result = False
            details.append({"type": "error", "message": f"Unknown logic operator: {logic}", "depth": depth})
        return final_result, details

    endpoint = node.get("endpoint") or node.get("path", "")
    parameters = node.get("parameters") or {}
    expect = node.get("expect", True)
    if isinstance(expect, dict) and "result" in expect:
        expect = bool(expect.get("result"))
    elif not isinstance(expect, bool):
        expect = True

    params_with_session = dict(parameters)
    if "session_id" not in params_with_session and session_id:
        params_with_session["session_id"] = session_id

    try:
        resp = session_http.get(
            f"{uav_base_url}{endpoint}",
            headers=admin_headers,
            params=params_with_session,
            timeout=30,
        )
        resp.raise_for_status()
        body = resp.json()
        actual = body.get("result", False) if isinstance(body, dict) else False
        passed = actual == expect
        return passed, [
            {
                "type": "leaf",
                "endpoint": endpoint,
                "parameters": parameters,
                "expect": expect,
                "actual": actual,
                "result": passed,
                "response": body,
                "depth": depth,
            }
        ]
    except Exception as exc:
        return False, [
            {
                "type": "leaf",
                "endpoint": endpoint,
                "parameters": parameters,
                "expect": expect,
                "actual": None,
                "result": False,
                "error": str(exc),
                "depth": depth,
            }
        ]


def compute_summary(records: List[Dict[str, Any]], model: str) -> Dict[str, Any]:
    def aggregate(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        total_tasks = len(rows)
        if total_tasks == 0:
            return {
                "total_tasks": 0,
                "passed_tasks": 0,
                "fully_failed_tasks": 0,
                "task_pass_rate": 0.0,
                "avg_check_pass_rate": 0.0,
                "global_check_pass_rate": 0.0,
                "fully_failed_rate": 0.0,
                "passed_checks": 0,
                "total_checks": 0,
                "total_elapsed_s": 0.0,
                "total_prompt_tokens": 0,
                "total_completion_tokens": 0,
                "total_llm_calls": 0,
            }
        passed_tasks = sum(1 for r in rows if r["status"] == "passed")
        fully_failed_tasks = sum(1 for r in rows if r["statistics"]["passed_checks"] == 0)
        total_checks = sum(r["statistics"]["total_checks"] for r in rows)
        passed_checks = sum(r["statistics"]["passed_checks"] for r in rows)
        avg_check = sum(r["statistics"]["check_pass_rate"] for r in rows) / total_tasks
        global_check = passed_checks / total_checks if total_checks else 0.0
        total_elapsed = sum(float(r.get("elapsed_s", 0.0)) for r in rows)
        total_prompt = sum(int((r.get("token_usage") or {}).get("prompt_tokens", 0)) for r in rows)
        total_completion = sum(int((r.get("token_usage") or {}).get("completion_tokens", 0)) for r in rows)
        total_calls = sum(int((r.get("token_usage") or {}).get("llm_calls", 0)) for r in rows)
        total_compactions = sum(int((r.get("compaction_stats") or {}).get("compaction_events", 0)) for r in rows)
        total_emergency_retries = sum(int((r.get("compaction_stats") or {}).get("emergency_retries", 0)) for r in rows)
        return {
            "total_tasks": total_tasks,
            "passed_tasks": passed_tasks,
            "fully_failed_tasks": fully_failed_tasks,
            "task_pass_rate": round(passed_tasks / total_tasks, 4),
            "avg_check_pass_rate": round(avg_check, 4),
            "global_check_pass_rate": round(global_check, 4),
            "fully_failed_rate": round(fully_failed_tasks / total_tasks, 4),
            "passed_checks": passed_checks,
            "total_checks": total_checks,
            "total_elapsed_s": round(total_elapsed, 2),
            "total_prompt_tokens": total_prompt,
            "total_completion_tokens": total_completion,
            "total_llm_calls": total_calls,
            "total_compaction_events": total_compactions,
            "total_emergency_compaction_retries": total_emergency_retries,
        }

    by_scenario: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_difficulty: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in records:
        by_scenario[row.get("scenario", "Unknown")].append(row)
        by_difficulty[row.get("difficulty_tier", "Unknown")].append(row)

    return {
        "updated_at": datetime.now().isoformat(),
        "model": model,
        "overall": aggregate(records),
        "by_scenario": {k: aggregate(v) for k, v in sorted(by_scenario.items())},
        "by_difficulty": {k: aggregate(v) for k, v in sorted(by_difficulty.items())},
    }


def write_summary_atomic(summary_path: Path, summary: Dict[str, Any]) -> None:
    tmp_path = summary_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_path, summary_path)


def start_headless_server(python_bin: str, host: str, port: int, log_path: Path) -> subprocess.Popen:
    env = dict(os.environ)
    for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "no_proxy"):
        env.pop(key, None)
    env["NO_PROXY"] = "*"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_fp = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [python_bin, "main.py", "--api-only", "--host", host, "--port", str(port)],
        cwd=str(REPO_DIR / "server"),
        stdout=log_fp,
        stderr=subprocess.STDOUT,
        env=env,
        start_new_session=True,
    )
    uav_url = f"http://{host}:{port}"
    session_http = requests.Session()
    session_http.trust_env = False
    for _ in range(60):
        if proc.poll() is not None:
            log_fp.close()
            raise RuntimeError(f"MultiUAV-Plat server exited early on {uav_url}. Check log: {log_path}")
        try:
            r = session_http.get(f"{uav_url}/docs", timeout=1)
            if r.status_code == 200:
                return proc
        except requests.RequestException:
            pass
        time.sleep(0.5)
    stop_process(proc)
    log_fp.close()
    raise RuntimeError(f"MultiUAV-Plat server did not become ready on {uav_url}. Check log: {log_path}")


def stop_process(proc: Optional[subprocess.Popen]) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        proc.wait(timeout=10)
    except Exception:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def run_session_tasks(
    *,
    session_file: str,
    s_idx: int,
    total_sessions: int,
    completed_keys: Set[Tuple[str, str]],
    http: requests.Session,
    uav_base_url: str,
    admin_headers: Dict[str, str],
    agent: Optional[UAVControlAgent],
    cfg: Dict[str, Any],
    on_session_start: Any,
    on_task_done: Any,
) -> None:
    session_data = load_session_json(session_file)
    session_id = str(session_data["id"])
    session_name = str(session_data.get("name") or Path(session_file).stem)
    scenario, difficulty_tier = parse_session_category(session_file)
    tasks = list(session_data.get("tasks") or [])
    if cfg["max_tasks"] is not None:
        tasks = tasks[: cfg["max_tasks"]]

    pending_tasks = [t for t in tasks if (session_id, str(t["id"])) not in completed_keys]
    if not pending_tasks:
        return

    def load_and_activate_session() -> None:
        payload = dict(session_data)
        payload["status"] = "inactive"
        http.post(
            f"{uav_base_url}/sessions/{session_id}",
            headers=admin_headers,
            json=payload,
            timeout=30,
        ).raise_for_status()
        http.post(
            f"{uav_base_url}/sessions/{session_id}/set-current",
            headers=admin_headers,
            timeout=30,
        ).raise_for_status()

    load_and_activate_session()
    on_session_start(s_idx, total_sessions, session_name, session_file, len(pending_tasks), len(tasks))

    for t_idx, task in enumerate(tasks, 1):
        task_id = str(task["id"])
        task_name = str(task.get("name") or task_id)
        if (session_id, task_id) in completed_keys:
            continue

        if cfg["reload_session"]:
            load_and_activate_session()
        else:
            http.post(
                f"{uav_base_url}/sessions/{session_id}/set-current",
                headers=admin_headers,
                timeout=30,
            ).raise_for_status()

        if cfg["force_land"]:
            http.post(f"{uav_base_url}/drones/land_all", headers=admin_headers, timeout=30)
        if cfg["force_charge"]:
            http.post(f"{uav_base_url}/drones/charge_all", headers=admin_headers, timeout=30)

        task_command = str(task.get("content") or "").strip()
        t0 = time.monotonic()
        agent_success = False
        agent_output = ""
        agent_error: Optional[str] = None
        tool_names: List[str] = []
        token_usage: Dict[str, Any] = {}
        compaction_stats: Dict[str, Any] = {}

        if cfg["dry_run"]:
            agent_output = "[DRY RUN]"
        else:
            assert agent is not None
            timeout_cb = TimeoutCallback(time.monotonic() + cfg["timeout"], cfg["timeout"])
            try:
                # Passing a no-op step_callback switches UAVControlAgent.execute() to streaming mode,
                # which preserves intermediate_steps and token_usage even if a task hits timeout or HTTP 400.
                res = agent.execute(
                    task_command,
                    callbacks=[timeout_cb],
                    step_callback=lambda _steps: None,
                )
                agent_success = bool(res.get("success", False))
                agent_output = str(res.get("output", ""))
                steps = res.get("intermediate_steps") or []
                tool_names = [
                    getattr(step[0], "tool", str(step[0])) if isinstance(step, (list, tuple)) else str(step)
                    for step in steps
                ]
                token_usage = res.get("token_usage") or {}
                compaction_stats = res.get("compaction_stats") or {}
                if not agent_success and not agent_error:
                    agent_error = agent_output[:300]
            except TaskTimeoutException as exc:
                agent_error = str(exc)
            except Exception as exc:
                agent_error = f"{type(exc).__name__}: {exc}"

        elapsed = time.monotonic() - t0

        check_node = task.get("execution_check_apis")
        if isinstance(check_node, dict) and check_node:
            check_passed, check_details = evaluate_execution_check_node(
                http, uav_base_url, admin_headers, check_node, session_id
            )
        else:
            check_passed, check_details = False, []

        leaf_details = [d for d in check_details if d.get("type") == "leaf"]
        task_total_checks = len(leaf_details)
        task_passed_checks = sum(1 for d in leaf_details if d.get("result", False))
        task_check_pass_rate = task_passed_checks / task_total_checks if task_total_checks else 0.0
        status = "passed" if check_passed else "failed"

        record = {
            "timestamp": datetime.now().isoformat(),
            "session_file": session_file,
            "session_id": session_id,
            "session_name": session_name,
            "scenario": scenario,
            "difficulty_tier": difficulty_tier,
            "task_id": task_id,
            "task_name": task_name,
            "task_difficulty": task.get("difficulty"),
            "command": task_command,
            "status": status,
            "agent_success": agent_success,
            "agent_error": agent_error,
            "elapsed_s": round(elapsed, 2),
            "tool_steps": len(tool_names),
            "tools": tool_names,
            "token_usage": token_usage,
            "compaction_stats": compaction_stats,
            "output_preview": agent_output[:500],
            "statistics": {
                "total_checks": task_total_checks,
                "passed_checks": task_passed_checks,
                "failed_checks": task_total_checks - task_passed_checks,
                "check_pass_rate": round(task_check_pass_rate, 4),
            },
            "details": check_details,
        }
        completed_keys.add((session_id, task_id))
        on_task_done(t_idx, len(tasks), record)


def worker_loop(
    worker_id: int,
    port: int,
    work_queue: Any,
    event_queue: Any,
    completed_keys_list: List[Tuple[str, str]],
    cfg: Dict[str, Any],
) -> None:
    """Dedicated worker process: owns one headless simulation server + one UAVControlAgent."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)

    for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "no_proxy"):
        os.environ.pop(key, None)
    os.environ["NO_PROXY"] = "*"

    server_proc: Optional[subprocess.Popen] = None

    def _handle_term(signum: int, _frame: Any) -> None:
        stop_process(server_proc)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _handle_term)

    output_dir = Path(cfg["output_dir"])
    server_log_path = output_dir / f"server_w{worker_id}.log"
    uav_base_url = f"http://{cfg['host']}:{port}"
    admin_headers = {"X-API-Key": ADMIN_PRIVILEGE_KEYS[0]}
    http = requests.Session()
    http.trust_env = False
    completed_keys: Set[Tuple[str, str]] = set(completed_keys_list)

    try:
        server_proc = start_headless_server(sys.executable, cfg["host"], port, server_log_path)
        event_queue.put(("worker_ready", worker_id, uav_base_url))

        agent: Optional[UAVControlAgent] = None
        if not cfg["dry_run"]:
            llm_base_url = resolve_llm_base_url({"base_url_env": "QWEN_API_BASE_URL"})
            llm_api_key = resolve_llm_api_key({"api_key_env": "QWEN_API_KEY"})
            agent = UAVControlAgent(
                base_url=uav_base_url,
                uav_api_key=None,
                llm_provider="openai-compatible",
                llm_model=cfg["model"],
                llm_api_key=llm_api_key,
                llm_base_url=llm_base_url,
                temperature=cfg["temperature"],
                verbose=False,
                debug=False,
                share_blackboard_by_session=cfg["share_blackboard"],
                enable_context_compaction=cfg["context_compaction"],
                toolchain_json_recording=False,
            )

        while True:
            item = work_queue.get()
            if item is None:
                break
            s_idx, total_sessions, session_file = item
            run_session_tasks(
                session_file=session_file,
                s_idx=s_idx,
                total_sessions=total_sessions,
                completed_keys=completed_keys,
                http=http,
                uav_base_url=uav_base_url,
                admin_headers=admin_headers,
                agent=agent,
                cfg=cfg,
                on_session_start=lambda si, ts, sn, sf, pend, tot: event_queue.put(
                    ("session_start", worker_id, si, ts, sn, sf, pend, tot)
                ),
                on_task_done=lambda ti, tot, rec: event_queue.put(
                    ("task_done", worker_id, ti, tot, rec)
                ),
            )
    except SystemExit:
        raise
    except Exception as exc:
        event_queue.put(("worker_error", worker_id, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"))
    finally:
        stop_process(server_proc)
        event_queue.put(("worker_exit", worker_id))


def main() -> int:
    parser = argparse.ArgumentParser(description="Headless MultiUAV-Plat Benchmark Runner")
    parser.add_argument("--session", default=None, help="Run a single session JSON (filename or substring in benchmark.zip)")
    parser.add_argument("--filter", default=None, help="Comma-separated substrings to filter sessions (e.g. Easy or Area_Search,Hard)")
    parser.add_argument("--max-sessions", type=int, default=None, help="Limit number of sessions to run")
    parser.add_argument("--max-tasks", type=int, default=None, help="Limit tasks per session")
    parser.add_argument("--model", default="Qwen3.8-Flash-Next", help="OpenAI-compatible model name")
    parser.add_argument("--temperature", type=float, default=0.1, help="LLM temperature")
    parser.add_argument("--timeout", type=float, default=500.0, help="Per-task wall-clock timeout in seconds (default: 500)")
    parser.add_argument("--host", default="127.0.0.1", help="Simulation server bind host")
    parser.add_argument("--port", type=int, default=18080, help="Base simulation server port (worker i uses port + i)")
    parser.add_argument("--workers", type=int, default=1, help="Number of parallel session workers (default: 1)")
    parser.add_argument("--force-land", action=argparse.BooleanOptionalAction, default=True, help="Force land all drones before each task (default: True)")
    parser.add_argument("--force-charge", action=argparse.BooleanOptionalAction, default=True, help="Force charge all drones before each task (default: True)")
    parser.add_argument("--reload-session", action=argparse.BooleanOptionalAction, default=False, help="Reload session from file before each task (default: False, matches CheckUI)")
    parser.add_argument("--share-blackboard", action=argparse.BooleanOptionalAction, default=True, help="Share perception blackboard across tasks in the same session (default: True, matches llm_settings.example.json)")
    parser.add_argument("--context-compaction", action=argparse.BooleanOptionalAction, default=True, help="Enable blackboard-aware context compaction middleware to prevent context window overflow (default: True)")
    parser.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True, help="Skip tasks already recorded in output_dir/results.jsonl (default: True)")
    parser.add_argument("--output-dir", default=str(REPO_DIR / "benchmark_runs" / "qwen3.8-flash-next"), help="Directory for results.jsonl and summary.json")
    parser.add_argument("--dry-run", action="store_true", help="Verify server startup, session import, and check APIs without calling the LLM")
    args = parser.parse_args()

    if args.workers < 1:
        print("ERROR: --workers must be >= 1", file=sys.stderr)
        return 1

    llm_base_url = resolve_llm_base_url({"base_url_env": "QWEN_API_BASE_URL"})
    llm_api_key = resolve_llm_api_key({"api_key_env": "QWEN_API_KEY"})
    if not args.dry_run and (not llm_base_url or not llm_api_key):
        print(
            "ERROR: Missing LLM endpoint or API key. Export QWEN_API_BASE_URL (or LLM_BASE_URL) "
            "and QWEN_API_KEY (or LLM_API_KEY).",
            file=sys.stderr,
        )
        return 1

    session_files = list_benchmark_sessions(filter_substr=args.filter, session_name=args.session)
    if args.max_sessions is not None:
        session_files = session_files[: args.max_sessions]

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    results_path = output_dir / "results.jsonl"
    summary_path = output_dir / "summary.json"

    existing_records: List[Dict[str, Any]] = []
    completed_keys: Set[Tuple[str, str]] = set()
    if args.resume and results_path.exists():
        for line in results_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                existing_records.append(rec)
                completed_keys.add((str(rec["session_id"]), str(rec["task_id"])))
            except Exception:
                continue
        if completed_keys:
            print(f"Resuming from {results_path}: {len(completed_keys)} task(s) already completed.")

    all_records = list(existing_records)
    total_sessions = len(session_files)

    pending_session_items: List[Tuple[int, int, str]] = []
    for s_idx, sf in enumerate(session_files, 1):
        s_data = load_session_json(sf)
        sid = str(s_data["id"])
        tasks = list(s_data.get("tasks") or [])
        if args.max_tasks is not None:
            tasks = tasks[: args.max_tasks]
        pending_count = sum(1 for t in tasks if (sid, str(t["id"])) not in completed_keys)
        if pending_count == 0:
            print(f"[Session {s_idx}/{total_sessions}] {sf} -> all {len(tasks)} task(s) already completed, skipping.")
        else:
            pending_session_items.append((s_idx, total_sessions, sf))

    cfg: Dict[str, Any] = {
        "model": args.model,
        "temperature": args.temperature,
        "timeout": args.timeout,
        "host": args.host,
        "max_tasks": args.max_tasks,
        "force_land": args.force_land,
        "force_charge": args.force_charge,
        "reload_session": args.reload_session,
        "share_blackboard": args.share_blackboard,
        "context_compaction": args.context_compaction,
        "dry_run": args.dry_run,
        "output_dir": str(output_dir),
    }

    effective_workers = min(args.workers, max(1, len(pending_session_items)))
    wall_t0 = time.monotonic()

    print(
        f"Running benchmark: sessions={total_sessions} (pending={len(pending_session_items)}), "
        f"workers={effective_workers}, base_port={args.port}, model={args.model}, "
        f"force_land={args.force_land}, force_charge={args.force_charge}, "
        f"reload_session={args.reload_session}, share_blackboard={args.share_blackboard}, "
        f"context_compaction={args.context_compaction}, "
        f"timeout={args.timeout:.0f}s, output_dir={output_dir}",
        flush=True,
    )

    def record_task_result(prefix: str, t_idx: int, total_tasks: int, record: Dict[str, Any]) -> None:
        with open(results_path, "a", encoding="utf-8") as fp:
            fp.write(json.dumps(record, ensure_ascii=False) + "\n")
            fp.flush()
        all_records.append(record)
        completed_keys.add((str(record["session_id"]), str(record["task_id"])))
        summary = compute_summary(all_records, args.model)
        write_summary_atomic(summary_path, summary)
        ov = summary["overall"]
        st = record["statistics"]
        print(
            f"{prefix}[{t_idx:02d}/{total_tasks:02d}] {record['status'].upper():6s} "
            f"checks={st['passed_checks']}/{st['total_checks']} "
            f"steps={record['tool_steps']:2d} time={record['elapsed_s']:5.1f}s | "
            f"Overall TaskPass={ov['passed_tasks']}/{ov['total_tasks']} ({ov['task_pass_rate']*100:.2f}%) "
            f"GlobalCheck={ov['global_check_pass_rate']*100:.2f}% | {record['session_name']} :: {record['task_name']}",
            flush=True,
        )

    worker_errors: List[str] = []

    if pending_session_items:
        if effective_workers == 1:
            uav_base_url = f"http://{args.host}:{args.port}"
            admin_headers = {"X-API-Key": ADMIN_PRIVILEGE_KEYS[0]}
            http = requests.Session()
            http.trust_env = False
            server_log_path = output_dir / "server.log"

            print(f"Starting headless MultiUAV-Plat server on {uav_base_url} ...", flush=True)
            server_proc = start_headless_server(sys.executable, args.host, args.port, server_log_path)
            try:
                agent: Optional[UAVControlAgent] = None
                if not args.dry_run:
                    agent = UAVControlAgent(
                        base_url=uav_base_url,
                        uav_api_key=None,
                        llm_provider="openai-compatible",
                        llm_model=args.model,
                        llm_api_key=llm_api_key,
                        llm_base_url=llm_base_url,
                        temperature=args.temperature,
                        verbose=False,
                        debug=False,
                        share_blackboard_by_session=args.share_blackboard,
                        enable_context_compaction=args.context_compaction,
                        toolchain_json_recording=False,
                    )
                for s_idx, tot_s, sf in pending_session_items:
                    run_session_tasks(
                        session_file=sf,
                        s_idx=s_idx,
                        total_sessions=tot_s,
                        completed_keys=completed_keys,
                        http=http,
                        uav_base_url=uav_base_url,
                        admin_headers=admin_headers,
                        agent=agent,
                        cfg=cfg,
                        on_session_start=lambda si, ts, sn, sfile, pend, tot: print(
                            f"\n[Session {si}/{ts}] {sn} ({sfile}) | {pend}/{tot} tasks to run",
                            flush=True,
                        ),
                        on_task_done=lambda ti, tot, rec: record_task_result("  ", ti, tot, rec),
                    )
            finally:
                stop_process(server_proc)
        else:
            ctx = mp.get_context("spawn")
            work_queue: Any = ctx.Queue()
            event_queue: Any = ctx.Queue()

            for item in pending_session_items:
                work_queue.put(item)
            for _ in range(effective_workers):
                work_queue.put(None)

            completed_snapshot = list(completed_keys)
            workers: List[mp.Process] = []
            for wid in range(effective_workers):
                p = ctx.Process(
                    target=worker_loop,
                    args=(wid, args.port + wid, work_queue, event_queue, completed_snapshot, cfg),
                    name=f"benchmark-worker-{wid}",
                )
                p.start()
                workers.append(p)

            exited_workers = 0
            try:
                while exited_workers < effective_workers:
                    try:
                        event = event_queue.get(timeout=1.0)
                    except queue.Empty:
                        alive = sum(1 for p in workers if p.is_alive())
                        if alive == 0 and event_queue.empty():
                            break
                        continue

                    kind = event[0]
                    if kind == "worker_ready":
                        _, wid, url = event
                        print(f"[W{wid}] Headless MultiUAV-Plat server ready on {url}", flush=True)
                    elif kind == "session_start":
                        _, wid, si, ts, sn, sfile, pend, tot = event
                        print(
                            f"\n[W{wid}] [Session {si}/{ts}] {sn} ({sfile}) | {pend}/{tot} tasks to run",
                            flush=True,
                        )
                    elif kind == "task_done":
                        _, wid, ti, tot, rec = event
                        record_task_result(f"  [W{wid}] ", ti, tot, rec)
                    elif kind == "worker_error":
                        _, wid, err_msg = event
                        print(f"[W{wid}] ERROR:\n{err_msg}", file=sys.stderr, flush=True)
                        worker_errors.append(f"W{wid}: {err_msg}")
                    elif kind == "worker_exit":
                        exited_workers += 1
            except KeyboardInterrupt:
                print("\nInterrupted! Stopping workers and simulation servers...", flush=True)
                for p in workers:
                    if p.is_alive():
                        p.terminate()
            finally:
                for p in workers:
                    p.join(timeout=15)
                    if p.is_alive():
                        p.kill()
                        p.join(timeout=5)

    final_summary = compute_summary(all_records, args.model)
    write_summary_atomic(summary_path, final_summary)
    wall_elapsed = time.monotonic() - wall_t0
    ov = final_summary["overall"]
    print("\n" + "=" * 72)
    print(f"BENCHMARK SUMMARY ({args.model})")
    print("=" * 72)
    print(f"Tasks Passed:     {ov['passed_tasks']} / {ov['total_tasks']} ({ov['task_pass_rate']*100:.2f}%)")
    print(f"Fully Failed:     {ov['fully_failed_tasks']} / {ov['total_tasks']} ({ov['fully_failed_rate']*100:.2f}%)")
    print(f"Avg. Check Pass:  {ov['avg_check_pass_rate']*100:.2f}%")
    print(f"Global Check:     {ov['passed_checks']} / {ov['total_checks']} ({ov['global_check_pass_rate']*100:.2f}%)")
    print(f"Sum Task Time:    {ov['total_elapsed_s']:.1f}s | Wall Time (this run): {wall_elapsed:.1f}s")
    print(f"Total Tokens:     prompt={ov['total_prompt_tokens']}, completion={ov['total_completion_tokens']}, calls={ov['total_llm_calls']}")
    print(f"Results JSONL:    {results_path}")
    print(f"Summary JSON:     {summary_path}")
    return 1 if worker_errors else 0


if __name__ == "__main__":
    sys.exit(main())
