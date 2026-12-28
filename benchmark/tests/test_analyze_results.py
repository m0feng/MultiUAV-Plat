import json
from pathlib import Path
import sys

benchmark_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(benchmark_dir))

from analyze_results import (
    analyze_run,
    classify_failure,
    compute_paired_transition,
    main as analyzer_main,
    render_markdown_report,
)


def _make_record(
    *,
    session_id: str = "s1",
    task_id: str = "t1",
    scenario: str = "Area_Search",
    difficulty: str = "Hard",
    task_name: str = "Fleet Target Sweep 1",
    status: str = "passed",
    agent_success: bool = True,
    agent_error: str | None = None,
    elapsed_s: float = 42.0,
    total_checks: int = 2,
    passed_checks: int = 2,
    endpoint: str = "/check/target_is_reached",
    prompt_tokens: int = 10000,
    completion_tokens: int = 500,
    llm_calls: int = 5,
):
    details = []
    for i in range(total_checks):
        details.append({"type": "leaf", "endpoint": endpoint, "result": i < passed_checks})
    return {
        "session_id": session_id,
        "task_id": task_id,
        "scenario": scenario,
        "difficulty_tier": difficulty,
        "task_name": task_name,
        "status": status,
        "agent_success": agent_success,
        "agent_error": agent_error,
        "elapsed_s": elapsed_s,
        "token_usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "llm_calls": llm_calls,
        },
        "statistics": {
            "total_checks": total_checks,
            "passed_checks": passed_checks,
            "failed_checks": total_checks - passed_checks,
            "check_pass_rate": round(passed_checks / total_checks, 4) if total_checks else 0.0,
        },
        "details": details,
    }


def test_classify_failure_modes():
    assert classify_failure(_make_record(status="passed")) is None
    assert (
        classify_failure(
            _make_record(
                status="failed",
                agent_success=False,
                agent_error="Error code: 400 - request exceeds the context window",
            )
        )
        == "context_overflow"
    )
    assert (
        classify_failure(
            _make_record(status="failed", agent_success=False, agent_error="Task exceeded timeout of 500s", elapsed_s=501.2)
        )
        == "timeout"
    )
    assert (
        classify_failure(
            _make_record(status="failed", agent_success=False, agent_error="Stopped after reaching the maximum of 250 ReAct tool step(s).")
        )
        == "step_limit"
    )
    assert (
        classify_failure(
            _make_record(status="failed", agent_success=False, agent_error="Agent final response did not include [TASK DONE]")
        )
        == "incomplete_output"
    )
    assert classify_failure(_make_record(status="failed", agent_success=True, passed_checks=1)) == "check_failed"


def test_analyze_run_and_paired_transition():
    base_records = [
        _make_record(task_id="t1", status="passed", passed_checks=2),
        _make_record(
            task_id="t2",
            status="failed",
            agent_success=False,
            agent_error="Error code: 400 - request exceeds the context window",
            passed_checks=0,
        ),
        _make_record(task_id="t3", status="passed", passed_checks=2),
        _make_record(task_id="t4", status="failed", agent_success=True, passed_checks=1, total_checks=2),
    ]
    cand_records = [
        _make_record(task_id="t1", status="passed", passed_checks=2),
        _make_record(task_id="t2", status="passed", passed_checks=2),  # recovered from context_overflow
        _make_record(task_id="t3", status="failed", agent_success=True, passed_checks=1),  # regressed
        _make_record(task_id="t4", status="passed", passed_checks=2),  # recovered from check_failed
    ]

    base_analysis = analyze_run("Baseline", base_records)
    cand_analysis = analyze_run("Optimized", cand_records)

    assert base_analysis["overall"]["passed_tasks"] == 2
    assert base_analysis["failures"]["context_overflow"] == 1
    assert base_analysis["failures"]["check_failed"] == 1
    assert base_analysis["near_miss"]["completed_missing_1_check"] == 1

    paired = compute_paired_transition("Baseline", base_records, "Optimized", cand_records)
    assert paired["paired_tasks"] == 4
    assert paired["both_pass"] == 1
    assert paired["recovered"] == 2
    assert paired["regressed"] == 1
    assert paired["both_fail"] == 0
    assert paired["net_gain"] == 1
    assert paired["recovered_by_base_failure"] == {"context_overflow": 1, "check_failed": 1}

    md = render_markdown_report([base_analysis, cand_analysis], paired=paired)
    assert "Paired Task Transition Analysis" in md
    assert "Net Gain: `+1`" in md


def test_cli_generates_markdown_json_and_charts(tmp_path):
    base_path = tmp_path / "base.jsonl"
    opt_path = tmp_path / "opt.jsonl"
    base_recs = [
        _make_record(task_id="t1", scenario="Area_Search", difficulty="Easy", status="passed"),
        _make_record(
            task_id="t2",
            scenario="Target_Assignment",
            difficulty="Extreme",
            status="failed",
            agent_success=False,
            agent_error="Error code: 400 - request exceeds the context window",
            passed_checks=0,
        ),
    ]
    opt_recs = [
        _make_record(task_id="t1", scenario="Area_Search", difficulty="Easy", status="passed"),
        _make_record(task_id="t2", scenario="Target_Assignment", difficulty="Extreme", status="passed"),
    ]
    base_path.write_text("\n".join(json.dumps(r) for r in base_recs) + "\n", encoding="utf-8")
    opt_path.write_text("\n".join(json.dumps(r) for r in opt_recs) + "\n", encoding="utf-8")

    out_md = tmp_path / "report.md"
    out_json = tmp_path / "analysis.json"
    charts_dir = tmp_path / "charts"

    rc = analyzer_main(
        [
            "--run",
            f"Isolated={base_path}",
            "--run",
            f"MemoryOpt={opt_path}",
            "--output-md",
            str(out_md),
            "--output-json",
            str(out_json),
            "--charts-dir",
            str(charts_dir),
        ]
    )

    assert rc == 0
    assert out_md.exists()
    assert out_json.exists()
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["paired_transition"]["net_gain"] == 1
    assert (charts_dir / "scenario_comparison.png").exists()
    assert (charts_dir / "difficulty_curves.png").exists()
    assert (charts_dir / "failure_breakdown.png").exists()
    assert (charts_dir / "paired_transitions.png").exists()


def test_cli_three_runs_pairs_baseline_against_final_stage(tmp_path):
    p1 = tmp_path / "r1.jsonl"
    p2 = tmp_path / "r2.jsonl"
    p3 = tmp_path / "r3.jsonl"
    p1.write_text(json.dumps(_make_record(task_id="t1", status="failed", passed_checks=0)) + "\n", encoding="utf-8")
    p2.write_text(json.dumps(_make_record(task_id="t1", status="failed", passed_checks=1)) + "\n", encoding="utf-8")
    p3.write_text(json.dumps(_make_record(task_id="t1", status="passed", passed_checks=2)) + "\n", encoding="utf-8")
    out_json = tmp_path / "three.json"
    rc = analyzer_main(["--run", f"Base={p1}", "--run", f"Mid={p2}", "--run", f"Final={p3}", "--output-json", str(out_json)])
    assert rc == 0
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["paired_transition"]["base_label"] == "Base"
    assert data["paired_transition"]["cand_label"] == "Final"
    assert data["paired_transition"]["net_gain"] == 1
