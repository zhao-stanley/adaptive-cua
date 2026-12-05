"""End-to-end sweeps on a locally served task with a scripted model and a real headless browser."""

import json
from dataclasses import replace
from pathlib import Path

from src.agent.config import AgentConfig
from src.agent.loop import Agent
from src.eval.metrics import report, run_metrics, summarize
from src.eval.runner import run_sweep
from src.eval.tasks import load_benchmark

USAGE = {
    "input_tokens": 1000,
    "input_tokens_details": {"cached_tokens": 400},
    "output_tokens": 50,
    "output_tokens_details": {"reasoning_tokens": 20},
    "total_tokens": 1050,
}


def finish_response(status: str) -> dict:
    """
    Build a model response that immediately calls finish.

    Params:
        status: "completed" or "blocked".

    Returns:
        A Responses API style dict with fixed token usage.
    """
    arguments = json.dumps({"status": status, "message": "Done."})
    call = {"type": "function_call", "call_id": "c1", "name": "finish", "arguments": arguments}
    return {"id": "r1", "status": "completed", "output": [call], "usage": USAGE}


class FinishingModel:
    """Fake model that answers every request by finishing with a fixed status."""

    def __init__(self, status: str):
        self.status = status

    def respond(self, history, **kwargs):
        return finish_response(self.status)

    def close(self):
        pass


def write_benchmark(root: Path, page_text: str) -> None:
    """
    Create a one-task benchmark whose site shows page_text and whose grader looks for PASS-123.

    Params:
        root: Folder to hold the benchmark directory "site_check".
        page_text: Text of the served index.html.

    Returns:
        None.
    """
    directory = root / "site_check"
    (directory / "site").mkdir(parents=True)
    (directory / "site" / "index.html").write_text(f"<html><body><p>{page_text}</p></body></html>")
    manifest = {
        "timezone": "America/New_York",
        "budget": {"max_steps": 3, "max_seconds": 60, "max_cost_usd": 1.0},
        "tasks": ["site-check"],
    }
    task = {
        "id": "site-check",
        "instruction": "Check the page.",
        "config": [
            {"type": "serve_local", "parameters": {"path": "site"}},
            {"type": "chrome_open_tabs", "parameters": {"urls_to_open": ["{local}/"]}},
        ],
        "evaluator": {
            "func": "check_url_and_content_include",
            "result": {"type": "active_tab_url_and_body_text"},
            "expected": {
                "type": "rule",
                "rules": {"url_must_include": ["127.0.0.1"], "body_must_include": ["PASS-123"]},
            },
        },
    }
    (directory / "manifest.json").write_text(json.dumps(manifest))
    (directory / "site-check.json").write_text(json.dumps(task))


def factory(status: str):
    """
    Build an agent factory that uses a FinishingModel instead of the OpenAI client.

    Params:
        status: Finish status the model reports.

    Returns:
        A function from (session, config) to Agent.
    """

    def make(session, config: AgentConfig) -> Agent:
        return Agent(session, FinishingModel(status), replace(config, model="test"))

    return make


def test_sweep_grades_resumes_and_reports(tmp_path):
    write_benchmark(tmp_path / "tasks", "Confirmation PASS-123")
    tasks = load_benchmark("site_check", root=tmp_path / "tasks")
    sweep_dir = tmp_path / "sweep"
    conditions = ("adaptive", "ax_tree")

    rows = run_sweep(tasks, conditions, 1, sweep_dir, headless=True, agent_factory=factory("completed"), emit=print)

    assert [row["condition"] for row in rows] == list(conditions)
    assert all(row["score"] == 1.0 and row["error"] is None for row in rows)
    assert all((sweep_dir / "runs" / row["run_id"]).is_dir() for row in rows)
    again = run_sweep(tasks, conditions, 1, sweep_dir, headless=True, agent_factory=factory("completed"), emit=print)
    assert again == []

    summary = report(sweep_dir)
    assert [entry["condition"] for entry in summary] == list(conditions)
    assert summary[0]["success_rate"] == 1.0
    assert summary[0]["mean_input_tokens"] == 1000
    assert summary[0]["mean_cached_tokens"] == 400
    # 600 uncached at $10, 400 cached at $1, 50 output at $50, per 1M tokens.
    assert abs(summary[0]["mean_cost_usd"] - 0.0089) < 1e-9
    assert (sweep_dir / "metrics.csv").exists()


def test_failed_page_check_and_blocked_finish_both_score_zero(tmp_path):
    write_benchmark(tmp_path / "tasks", "Nothing here")
    tasks = load_benchmark("site_check", root=tmp_path / "tasks")
    (failed,) = run_sweep(tasks, ("adaptive",), 1, tmp_path / "a", headless=True, agent_factory=factory("completed"))
    assert failed["score"] == 0.0

    write_benchmark(tmp_path / "tasks2", "Confirmation PASS-123")
    tasks = load_benchmark("site_check", root=tmp_path / "tasks2")
    (blocked,) = run_sweep(tasks, ("adaptive",), 1, tmp_path / "b", headless=True, agent_factory=factory("blocked"))
    assert blocked["grade_score"] == 1.0
    assert blocked["score"] == 0.0


def test_run_over_spending_cap_is_aborted_not_scored_or_retried(tmp_path):
    write_benchmark(tmp_path / "tasks", "Confirmation PASS-123")
    tasks = load_benchmark("site_check", root=tmp_path / "tasks")
    sweep_dir = tmp_path / "sweep"

    def capped(session, config):
        return factory("completed")(session, replace(config, max_cost_usd=0.001))

    (aborted,) = run_sweep(tasks, ("adaptive",), 1, sweep_dir, headless=True, agent_factory=capped)
    assert aborted["agent_status"] == "over_budget"
    assert aborted["aborted"] is True
    assert aborted["score"] is None
    assert run_sweep(tasks, ("adaptive",), 1, sweep_dir, headless=True, agent_factory=capped) == []
    assert report(sweep_dir) == []


def test_crashed_run_has_no_score_and_is_retried(tmp_path):
    write_benchmark(tmp_path / "tasks", "Confirmation PASS-123")
    tasks = load_benchmark("site_check", root=tmp_path / "tasks")
    sweep_dir = tmp_path / "sweep"

    def broken(session, config):
        raise RuntimeError("model unavailable")

    (crashed,) = run_sweep(tasks, ("adaptive",), 1, sweep_dir, headless=True, agent_factory=broken)
    assert crashed["score"] is None
    assert "model unavailable" in crashed["error"]
    (retried,) = run_sweep(tasks, ("adaptive",), 1, sweep_dir, headless=True, agent_factory=factory("completed"))
    assert retried["score"] == 1.0


def test_demo_task_scores_zero_until_the_request_is_submitted(tmp_path):
    (demo,) = load_benchmark("local")
    (row,) = run_sweep([demo], ("adaptive",), 1, tmp_path, headless=True, agent_factory=factory("completed"))
    assert row["error"] is None
    assert row["score"] == 0.0
    assert "PA-DEMO-1042" not in row["checks"][0]["value"]["body"]


def test_run_metrics_counts_report_section_4_2_quantities():
    row = {
        "task_id": "t",
        "condition": "adaptive",
        "trial": 1,
        "run_id": "r",
        "score": 0.5,
        "agent_status": "completed",
    }
    screenshot = {"kind": "screenshot"}
    crop = {"kind": "crop"}
    events = [
        {"kind": "user", "time": "2026-12-05T00:00:00+00:00", "payload": {}},
        {
            "kind": "observation_sent",
            "time": "",
            "payload": {
                "level": "screenshot",
                "structure_mode": "full",
                "visuals": [screenshot],
                "image_files": ["a.png"],
                "text_bytes": 2048,
                "image_bytes": 1024,
            },
        },
        {"kind": "tool_result", "time": "", "payload": {"name": "click"}},
        {
            "kind": "observation_sent",
            "time": "",
            "payload": {
                "level": "crops",
                "structure_mode": "delta",
                "visuals": [crop, crop],
                "image_files": ["b.png", "c.png"],
                "text_bytes": 1024,
                "image_bytes": 1024,
            },
        },
        {"kind": "tool_result", "time": "", "payload": {"name": "observe"}},
        {"kind": "pause", "time": "2026-12-05T00:00:10+00:00", "payload": {}},
    ]
    metrics = run_metrics(row, events)
    assert (metrics.screenshots_sent, metrics.crops_sent) == (1, 2)
    assert (metrics.full_structure_observations, metrics.changes_only_observations) == (1, 1)
    assert metrics.agent_detail_requests == 1
    assert metrics.actions == 1
    assert (metrics.text_kb_sent, metrics.image_kb_sent) == (3.0, 2.0)
    assert metrics.seconds == 10.0
    (summary,) = summarize([metrics])
    assert summary["progress_rate"] == 1.0
    assert summary["success_rate"] == 0.0
    assert summary["mean_seconds_success"] is None


def test_baseline_observations_count_as_screenshots_or_full_structure():
    row = {"task_id": "t", "condition": "ax_tree", "trial": 1, "run_id": "r", "score": 1.0, "agent_status": "completed"}
    events = [
        {"kind": "observation_sent", "time": "", "payload": {"level": "ax_tree", "image_files": []}},
        {"kind": "observation_sent", "time": "", "payload": {"level": "screenshot", "image_files": ["a.png"]}},
    ]
    metrics = run_metrics(row, events)
    assert metrics.full_structure_observations == 1
    assert metrics.screenshots_sent == 1
