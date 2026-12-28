#!/usr/bin/env python3
"""MultiUAV-Plat Benchmark Results Analyzer & Paired Comparison Tool.

Reads one or more `results.jsonl` files produced by `benchmark/run_headless_benchmark.py`
and generates:
- Overall, per-scenario, per-difficulty, and scenario x difficulty summaries
- Endpoint-level validation pass rates
- Failure root-cause breakdown (context overflow, timeout, step limit, near-miss)
- Paired task-level transition matrices (recovered vs. regressed tasks across runs)
- Optional matplotlib charts (PNG) and Markdown / JSON reports
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


DIFFICULTY_ORDER = ("Easy", "Intermediate", "Moderate", "Hard", "Extreme")
FAILURE_CATEGORIES = (
    "check_failed",
    "context_overflow",
    "timeout",
    "step_limit",
    "incomplete_output",
    "other_error",
)
FAILURE_LABELS = {
    "check_failed": "Completed (Checks Unmet)",
    "context_overflow": "HTTP 400 (Context Overflow)",
    "timeout": "Timeout (>500s)",
    "step_limit": "Step Limit Reached",
    "incomplete_output": "Missing [TASK DONE]",
    "other_error": "Other Agent Error",
}


def load_results_jsonl(path: Path) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        records.append(json.loads(line))
    return records


def record_key(record: Dict[str, Any]) -> Tuple[str, str]:
    return (str(record.get("session_id", "")), str(record.get("task_id", "")))


def normalize_template_name(task_name: str) -> str:
    return task_name.rstrip(" 0123456789").strip() or task_name


def classify_failure(record: Dict[str, Any], timeout_s: float = 500.0) -> Optional[str]:
    if record.get("status") == "passed":
        return None
    err = str(record.get("agent_error") or "")
    elapsed = float(record.get("elapsed_s", 0.0) or 0.0)
    if "exceeds the context window" in err or "Error code: 400" in err or "context_length_exceeded" in err:
        return "context_overflow"
    if "exceeded timeout" in err or elapsed > timeout_s:
        return "timeout"
    if not record.get("agent_success"):
        if "[TASK DONE]" in err or "without a final response" in err:
            return "incomplete_output"
        if "maximum of" in err or "step limit" in err.lower():
            return "step_limit"
        return "other_error"
    return "check_failed"


def aggregate_metrics(records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    total_tasks = len(records)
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
            "avg_elapsed_s": 0.0,
            "total_prompt_tokens": 0,
            "total_completion_tokens": 0,
            "total_llm_calls": 0,
            "avg_llm_calls": 0.0,
        }
    passed_tasks = sum(1 for r in records if r.get("status") == "passed")
    fully_failed = sum(1 for r in records if (r.get("statistics") or {}).get("passed_checks", 0) == 0)
    total_checks = sum(int((r.get("statistics") or {}).get("total_checks", 0)) for r in records)
    passed_checks = sum(int((r.get("statistics") or {}).get("passed_checks", 0)) for r in records)
    avg_check = sum(float((r.get("statistics") or {}).get("check_pass_rate", 0.0)) for r in records) / total_tasks
    global_check = passed_checks / total_checks if total_checks else 0.0
    total_elapsed = sum(float(r.get("elapsed_s", 0.0) or 0.0) for r in records)
    total_prompt = sum(int((r.get("token_usage") or {}).get("prompt_tokens", 0) or 0) for r in records)
    total_completion = sum(int((r.get("token_usage") or {}).get("completion_tokens", 0) or 0) for r in records)
    total_calls = sum(int((r.get("token_usage") or {}).get("llm_calls", 0) or 0) for r in records)
    return {
        "total_tasks": total_tasks,
        "passed_tasks": passed_tasks,
        "fully_failed_tasks": fully_failed,
        "task_pass_rate": round(passed_tasks / total_tasks, 4),
        "avg_check_pass_rate": round(avg_check, 4),
        "global_check_pass_rate": round(global_check, 4),
        "fully_failed_rate": round(fully_failed / total_tasks, 4),
        "passed_checks": passed_checks,
        "total_checks": total_checks,
        "total_elapsed_s": round(total_elapsed, 2),
        "avg_elapsed_s": round(total_elapsed / total_tasks, 2),
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_completion,
        "total_llm_calls": total_calls,
        "avg_llm_calls": round(total_calls / total_tasks, 2),
    }


def analyze_run(label: str, records: Sequence[Dict[str, Any]], timeout_s: float = 500.0) -> Dict[str, Any]:
    by_scenario: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_difficulty: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_grid: Dict[str, Dict[str, List[Dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    failure_counts: Counter[str] = Counter()
    template_failures: Counter[str] = Counter()
    endpoint_pass: Counter[str] = Counter()
    endpoint_total: Counter[str] = Counter()
    near_miss_total = 0
    near_miss_check_failed = 0

    for rec in records:
        scenario = str(rec.get("scenario", "Unknown"))
        difficulty = str(rec.get("difficulty_tier", "Unknown"))
        by_scenario[scenario].append(rec)
        by_difficulty[difficulty].append(rec)
        by_grid[scenario][difficulty].append(rec)

        for detail in rec.get("details") or []:
            if detail.get("type") == "leaf":
                ep = str(detail.get("endpoint", ""))
                endpoint_total[ep] += 1
                if detail.get("result"):
                    endpoint_pass[ep] += 1

        fail_cat = classify_failure(rec, timeout_s=timeout_s)
        if fail_cat is not None:
            failure_counts[fail_cat] += 1
            template_failures[normalize_template_name(str(rec.get("task_name", "")))] += 1
            failed_checks = int((rec.get("statistics") or {}).get("failed_checks", 0))
            if failed_checks == 1:
                near_miss_total += 1
                if fail_cat == "check_failed":
                    near_miss_check_failed += 1

    endpoints = {
        ep: {
            "passed": endpoint_pass[ep],
            "total": tot,
            "pass_rate": round(endpoint_pass[ep] / tot, 4) if tot else 0.0,
        }
        for ep, tot in endpoint_total.most_common()
    }

    return {
        "label": label,
        "overall": aggregate_metrics(records),
        "by_scenario": {k: aggregate_metrics(v) for k, v in sorted(by_scenario.items())},
        "by_difficulty": {
            d: aggregate_metrics(by_difficulty[d])
            for d in DIFFICULTY_ORDER
            if d in by_difficulty
        },
        "by_scenario_difficulty": {
            sc: {
                d: aggregate_metrics(diffs[d])
                for d in DIFFICULTY_ORDER
                if d in diffs
            }
            for sc, diffs in sorted(by_grid.items())
        },
        "endpoints": endpoints,
        "failures": {cat: int(failure_counts.get(cat, 0)) for cat in FAILURE_CATEGORIES},
        "near_miss": {
            "all_failed_missing_1_check": near_miss_total,
            "completed_missing_1_check": near_miss_check_failed,
        },
        "top_failing_templates": [
            {"template": tmpl, "failures": cnt}
            for tmpl, cnt in template_failures.most_common(10)
        ],
    }


def compute_paired_transition(
    base_label: str,
    base_records: Sequence[Dict[str, Any]],
    cand_label: str,
    cand_records: Sequence[Dict[str, Any]],
    timeout_s: float = 500.0,
) -> Dict[str, Any]:
    base_map = {record_key(r): r for r in base_records}
    cand_map = {record_key(r): r for r in cand_records}
    shared_keys = sorted(set(base_map) & set(cand_map))

    both_pass = 0
    recovered = 0  # base failed -> cand passed
    regressed = 0  # base passed -> cand failed
    both_fail = 0
    recovered_by_base_failure: Counter[str] = Counter()
    by_scenario: Dict[str, Counter[str]] = defaultdict(Counter)

    for key in shared_keys:
        b = base_map[key]
        c = cand_map[key]
        b_ok = b.get("status") == "passed"
        c_ok = c.get("status") == "passed"
        sc = str(b.get("scenario", "Unknown"))
        if b_ok and c_ok:
            both_pass += 1
            by_scenario[sc]["both_pass"] += 1
        elif (not b_ok) and c_ok:
            recovered += 1
            by_scenario[sc]["recovered"] += 1
            cat = classify_failure(b, timeout_s=timeout_s) or "other_error"
            recovered_by_base_failure[cat] += 1
        elif b_ok and (not c_ok):
            regressed += 1
            by_scenario[sc]["regressed"] += 1
        else:
            both_fail += 1
            by_scenario[sc]["both_fail"] += 1

    return {
        "base_label": base_label,
        "cand_label": cand_label,
        "paired_tasks": len(shared_keys),
        "both_pass": both_pass,
        "recovered": recovered,
        "regressed": regressed,
        "both_fail": both_fail,
        "net_gain": recovered - regressed,
        "recovered_by_base_failure": {
            cat: int(recovered_by_base_failure.get(cat, 0))
            for cat in FAILURE_CATEGORIES
            if recovered_by_base_failure.get(cat, 0) > 0
        },
        "by_scenario": {
            sc: {
                "both_pass": int(cnt["both_pass"]),
                "recovered": int(cnt["recovered"]),
                "regressed": int(cnt["regressed"]),
                "both_fail": int(cnt["both_fail"]),
                "net_gain": int(cnt["recovered"] - cnt["regressed"]),
            }
            for sc, cnt in sorted(by_scenario.items())
        },
    }


def render_charts(
    analyses: Sequence[Dict[str, Any]],
    paired: Optional[Dict[str, Any]],
    charts_dir: Path,
) -> List[Path]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    charts_dir.mkdir(parents=True, exist_ok=True)
    generated: List[Path] = []
    palette = ["#2563eb", "#16a34a", "#ea580c", "#9333ea", "#0891b2"]

    # 1. Scenario comparison bar chart
    scenarios = sorted({sc for a in analyses for sc in a["by_scenario"]})
    if scenarios:
        fig, ax = plt.subplots(figsize=(8.5, 4.6), dpi=160)
        x = np.arange(len(scenarios))
        width = 0.72 / max(1, len(analyses))
        for idx, a in enumerate(analyses):
            vals = [a["by_scenario"].get(sc, {}).get("task_pass_rate", 0.0) * 100.0 for sc in scenarios]
            offset = (idx - (len(analyses) - 1) / 2.0) * width
            bars = ax.bar(x + offset, vals, width=width * 0.92, label=a["label"], color=palette[idx % len(palette)])
            for bar, v in zip(bars, vals):
                ax.text(bar.get_x() + bar.get_width() / 2.0, v + 1.0, f"{v:.1f}%", ha="center", va="bottom", fontsize=8.5)
        ax.set_xticks(x)
        ax.set_xticklabels([s.replace("_", "\n") for s in scenarios], fontsize=9.5)
        ax.set_ylim(0, 105)
        ax.set_ylabel("Task Pass Rate (%)")
        ax.set_title("MultiUAV-Plat Task Pass Rate by Scenario")
        ax.grid(axis="y", linestyle="--", alpha=0.35)
        ax.legend(frameon=False)
        fig.tight_layout()
        out = charts_dir / "scenario_comparison.png"
        fig.savefig(out)
        plt.close(fig)
        generated.append(out)

    # 2. Difficulty curve chart
    diffs = [d for d in DIFFICULTY_ORDER if any(d in a["by_difficulty"] for a in analyses)]
    if diffs:
        fig, ax = plt.subplots(figsize=(8.5, 4.6), dpi=160)
        x = np.arange(len(diffs))
        for idx, a in enumerate(analyses):
            vals = [a["by_difficulty"].get(d, {}).get("task_pass_rate", 0.0) * 100.0 for d in diffs]
            ax.plot(x, vals, marker="o", linewidth=2.2, label=a["label"], color=palette[idx % len(palette)])
            for xi, v in zip(x, vals):
                ax.annotate(f"{v:.1f}%", (xi, v), textcoords="offset points", xytext=(0, 7), ha="center", fontsize=8.5)
        ax.set_xticks(x)
        ax.set_xticklabels(diffs, fontsize=10)
        ax.set_ylim(0, 105)
        ax.set_ylabel("Task Pass Rate (%)")
        ax.set_title("MultiUAV-Plat Task Pass Rate by Difficulty Tier")
        ax.grid(True, linestyle="--", alpha=0.35)
        ax.legend(frameon=False)
        fig.tight_layout()
        out = charts_dir / "difficulty_curves.png"
        fig.savefig(out)
        plt.close(fig)
        generated.append(out)

    # 3. Failure root-cause breakdown chart
    active_cats = [c for c in FAILURE_CATEGORIES if any(a["failures"].get(c, 0) > 0 for a in analyses)]
    if active_cats:
        fig, ax = plt.subplots(figsize=(9.0, 4.6), dpi=160)
        x = np.arange(len(active_cats))
        width = 0.72 / max(1, len(analyses))
        for idx, a in enumerate(analyses):
            vals = [a["failures"].get(c, 0) for c in active_cats]
            offset = (idx - (len(analyses) - 1) / 2.0) * width
            bars = ax.bar(x + offset, vals, width=width * 0.92, label=a["label"], color=palette[idx % len(palette)])
            for bar, v in zip(bars, vals):
                if v > 0:
                    ax.text(bar.get_x() + bar.get_width() / 2.0, v + 2.0, str(v), ha="center", va="bottom", fontsize=8.5)
        ax.set_xticks(x)
        ax.set_xticklabels([FAILURE_LABELS[c].replace(" (", "\n(") for c in active_cats], fontsize=8.5)
        ax.set_ylabel("Failed Tasks")
        ax.set_title("Failure Root-Cause Distribution")
        ax.grid(axis="y", linestyle="--", alpha=0.35)
        ax.legend(frameon=False)
        fig.tight_layout()
        out = charts_dir / "failure_breakdown.png"
        fig.savefig(out)
        plt.close(fig)
        generated.append(out)

    # 4. Paired transition matrix chart (if 2+ runs)
    if paired is not None and paired["paired_tasks"] > 0:
        matrix = np.array(
            [
                [paired["both_pass"], paired["regressed"]],
                [paired["recovered"], paired["both_fail"]],
            ]
        )
        fig, ax = plt.subplots(figsize=(5.8, 4.8), dpi=160)
        ax.imshow(matrix, cmap="Blues")
        cell_labels = [
            [f"Both Pass\n{paired['both_pass']}", f"Pass -> Fail\n(Regressed)\n{paired['regressed']}"],
            [f"Fail -> Pass\n(Recovered)\n{paired['recovered']}", f"Both Fail\n{paired['both_fail']}"],
        ]
        max_val = max(1, int(matrix.max()))
        for r in range(2):
            for c in range(2):
                color = "white" if matrix[r, c] > max_val * 0.55 else "#111827"
                ax.text(c, r, cell_labels[r][c], ha="center", va="center", color=color, fontsize=10.5, fontweight="bold")
        ax.set_xticks([0, 1])
        ax.set_xticklabels(["Candidate Pass", "Candidate Fail"], fontsize=9.5)
        ax.set_yticks([0, 1])
        ax.set_yticklabels(["Baseline Pass", "Baseline Fail"], fontsize=9.5)
        ax.set_title(
            f"Paired Task Transitions (Net Gain: {paired['net_gain']:+d})\n"
            f"Base: {paired['base_label']}  ->  Cand: {paired['cand_label']}",
            fontsize=10,
        )
        fig.tight_layout()
        out = charts_dir / "paired_transitions.png"
        fig.savefig(out)
        plt.close(fig)
        generated.append(out)

    return generated


def render_markdown_report(
    analyses: Sequence[Dict[str, Any]],
    paired: Optional[Dict[str, Any]] = None,
    chart_rel_paths: Optional[Dict[str, str]] = None,
) -> str:
    lines: List[str] = []
    lines.append("# MultiUAV-Plat Benchmark Analysis & Paired Comparison Report\n")

    lines.append("## 1. Overall Summary\n")
    lines.append(
        "| Run | Task Pass | Passed / Total | Avg. Check | Global Check | Fully Failed | API Calls | Prompt Tokens | Total Time |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for a in analyses:
        ov = a["overall"]
        lines.append(
            f"| **{a['label']}** | **{ov['task_pass_rate']*100:.2f}%** | {ov['passed_tasks']} / {ov['total_tasks']} "
            f"| {ov['avg_check_pass_rate']*100:.2f}% | {ov['global_check_pass_rate']*100:.2f}% ({ov['passed_checks']}/{ov['total_checks']}) "
            f"| {ov['fully_failed_rate']*100:.2f}% ({ov['fully_failed_tasks']}) "
            f"| {ov['total_llm_calls']:,} ({ov['avg_llm_calls']:.1f}/task) "
            f"| {ov['total_prompt_tokens']/1e9:.2f}B | {ov['total_elapsed_s']/3600:.2f}h |"
        )
    lines.append("")

    # Scenario comparison
    scenarios = sorted({sc for a in analyses for sc in a["by_scenario"]})
    lines.append("## 2. Breakdown by Scenario\n")
    header = "| Scenario | " + " | ".join(f"{a['label']} Task Pass" for a in analyses)
    if len(analyses) == 2:
        header += " | Delta |"
    else:
        header += " |"
    lines.append(header)
    lines.append("| --- | " + " | ".join("---" for _ in analyses) + (" | --- |" if len(analyses) == 2 else " |"))
    for sc in scenarios:
        cells = []
        rates = []
        for a in analyses:
            st = a["by_scenario"].get(sc)
            if st:
                rate = st["task_pass_rate"] * 100.0
                rates.append(rate)
                cells.append(f"{rate:.2f}% ({st['passed_tasks']}/{st['total_tasks']})")
            else:
                rates.append(0.0)
                cells.append("—")
        row = f"| **{sc}** | " + " | ".join(cells)
        if len(analyses) == 2:
            row += f" | **{rates[1] - rates[0]:+.2f}pp** |"
        else:
            row += " |"
        lines.append(row)
    lines.append("")
    if chart_rel_paths and "scenario_comparison" in chart_rel_paths:
        lines.append(f"![Scenario Comparison]({chart_rel_paths['scenario_comparison']})\n")

    # Difficulty breakdown
    diffs = [d for d in DIFFICULTY_ORDER if any(d in a["by_difficulty"] for a in analyses)]
    lines.append("## 3. Breakdown by Difficulty\n")
    header = "| Difficulty | " + " | ".join(f"{a['label']} Task Pass" for a in analyses)
    header += " | Delta |" if len(analyses) == 2 else " |"
    lines.append(header)
    lines.append("| --- | " + " | ".join("---" for _ in analyses) + (" | --- |" if len(analyses) == 2 else " |"))
    for d in diffs:
        cells = []
        rates = []
        for a in analyses:
            st = a["by_difficulty"].get(d)
            if st:
                rate = st["task_pass_rate"] * 100.0
                rates.append(rate)
                cells.append(f"{rate:.2f}% ({st['passed_tasks']}/{st['total_tasks']})")
            else:
                rates.append(0.0)
                cells.append("—")
        row = f"| **{d}** | " + " | ".join(cells)
        row += f" | **{rates[1] - rates[0]:+.2f}pp** |" if len(analyses) == 2 else " |"
        lines.append(row)
    lines.append("")
    if chart_rel_paths and "difficulty_curves" in chart_rel_paths:
        lines.append(f"![Difficulty Curves]({chart_rel_paths['difficulty_curves']})\n")

    # Failure root-cause breakdown
    lines.append("## 4. Failure Root-Cause & Near-Miss Breakdown\n")
    header = "| Failure Category | " + " | ".join(a["label"] for a in analyses) + " |"
    lines.append(header)
    lines.append("| --- | " + " | ".join("---" for _ in analyses) + " |")
    for cat in FAILURE_CATEGORIES:
        if any(a["failures"].get(cat, 0) > 0 for a in analyses):
            vals = " | ".join(str(a["failures"].get(cat, 0)) for a in analyses)
            lines.append(f"| {FAILURE_LABELS[cat]} | {vals} |")
    nm_vals = " | ".join(
        f"{a['near_miss']['completed_missing_1_check']} (all failed: {a['near_miss']['all_failed_missing_1_check']})"
        for a in analyses
    )
    lines.append(f"| *Near-Miss (Only 1 Check Failed)* | {nm_vals} |")
    lines.append("")
    if chart_rel_paths and "failure_breakdown" in chart_rel_paths:
        lines.append(f"![Failure Breakdown]({chart_rel_paths['failure_breakdown']})\n")

    # Paired transition matrix
    if paired is not None and paired["paired_tasks"] > 0:
        lines.append(f"## 5. Paired Task Transition Analysis ({paired['base_label']} → {paired['cand_label']})\n")
        lines.append(
            f"Across **{paired['paired_tasks']}** paired tasks: "
            f"**{paired['both_pass']}** both pass, "
            f"**{paired['recovered']}** recovered (`Fail → Pass`), "
            f"**{paired['regressed']}** regressed (`Pass → Fail`), "
            f"**{paired['both_fail']}** both fail — "
            f"**Net Gain: `{paired['net_gain']:+d}` tasks ({paired['net_gain']/paired['paired_tasks']*100:+.2f}pp)**.\n"
        )
        lines.append("| Scenario | Both Pass | Fail → Pass (Recovered) | Pass → Fail (Regressed) | Both Fail | Net Gain |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for sc, row in paired["by_scenario"].items():
            lines.append(
                f"| **{sc}** | {row['both_pass']} | +{row['recovered']} | -{row['regressed']} "
                f"| {row['both_fail']} | **{row['net_gain']:+d}** |"
            )
        lines.append("")
        if paired["recovered_by_base_failure"]:
            lines.append("**Recovered tasks by original failure mode in baseline**:\n")
            for cat, cnt in sorted(paired["recovered_by_base_failure"].items(), key=lambda kv: -kv[1]):
                lines.append(f"- {FAILURE_LABELS.get(cat, cat)}: **{cnt}** tasks recovered")
            lines.append("")
        if chart_rel_paths and "paired_transitions" in chart_rel_paths:
            lines.append(f"![Paired Transitions]({chart_rel_paths['paired_transitions']})\n")

    # Top endpoints
    top_eps = list(analyses[0]["endpoints"].keys())[:10]
    if top_eps:
        lines.append("## 6. Key Validation Endpoint Pass Rates\n")
        header = "| Endpoint | Checks | " + " | ".join(a["label"] for a in analyses)
        header += " | Delta |" if len(analyses) == 2 else " |"
        lines.append(header)
        lines.append("| --- | --- | " + " | ".join("---" for _ in analyses) + (" | --- |" if len(analyses) == 2 else " |"))
        for ep in top_eps:
            checks = analyses[0]["endpoints"][ep]["total"]
            rates = []
            cells = []
            for a in analyses:
                info = a["endpoints"].get(ep)
                if info:
                    r = info["pass_rate"] * 100.0
                    rates.append(r)
                    cells.append(f"{r:.2f}%")
                else:
                    rates.append(0.0)
                    cells.append("—")
            row = f"| `{ep}` | {checks:,} | " + " | ".join(cells)
            row += f" | **{rates[1] - rates[0]:+.2f}pp** |" if len(analyses) == 2 else " |"
            lines.append(row)
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def parse_run_spec(spec: str) -> Tuple[str, Path]:
    if "=" in spec:
        label, raw_path = spec.split("=", 1)
        return label.strip(), Path(raw_path.strip())
    path = Path(spec.strip())
    return path.parent.name or path.stem, path


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze and compare MultiUAV-Plat benchmark results.jsonl files")
    parser.add_argument(
        "--run",
        action="append",
        required=True,
        help="Run spec in the form LABEL=path/to/results.jsonl (repeatable; first run is baseline for paired analysis)",
    )
    parser.add_argument("--timeout", type=float, default=500.0, help="Timeout threshold in seconds for failure classification")
    parser.add_argument("--output-md", default=None, help="Optional path to write Markdown report")
    parser.add_argument("--output-json", default=None, help="Optional path to write JSON analysis bundle")
    parser.add_argument("--charts-dir", default=None, help="Optional directory to render PNG comparison charts")
    args = parser.parse_args(argv)

    loaded: List[Tuple[str, List[Dict[str, Any]]]] = []
    analyses: List[Dict[str, Any]] = []
    for spec in args.run:
        label, path = parse_run_spec(spec)
        recs = load_results_jsonl(path)
        loaded.append((label, recs))
        analyses.append(analyze_run(label, recs, timeout_s=args.timeout))

    paired: Optional[Dict[str, Any]] = None
    if len(loaded) >= 2:
        paired = compute_paired_transition(
            loaded[0][0], loaded[0][1], loaded[-1][0], loaded[-1][1], timeout_s=args.timeout
        )

    chart_rel_paths: Dict[str, str] = {}
    if args.charts_dir:
        charts_dir = Path(args.charts_dir)
        generated = render_charts(analyses, paired, charts_dir)
        md_parent = Path(args.output_md).resolve().parent if args.output_md else Path.cwd()
        for chart_path in generated:
            try:
                rel = str(chart_path.resolve().relative_to(md_parent))
            except ValueError:
                rel = chart_path.name
            chart_rel_paths[chart_path.stem] = rel

    report_md = render_markdown_report(analyses, paired=paired, chart_rel_paths=chart_rel_paths or None)

    if args.output_md:
        out_md = Path(args.output_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(report_md, encoding="utf-8")
        print(f"Wrote Markdown report: {out_md}")
    else:
        print(report_md)

    if args.output_json:
        out_json = Path(args.output_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        payload = {"runs": analyses, "paired_transition": paired}
        out_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote JSON analysis: {out_json}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
