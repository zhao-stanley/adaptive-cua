"""Task manifests load, copied OSWorld files stay intact, and unsupported tasks are rejected."""

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from src.eval import grading, tasks
from src.eval.osworld_metrics import resolve_relative_time
from src.eval.tasks import TASKS_ROOT, Budget, TaskError, load_benchmark, parse_task

BUDGET = Budget(max_steps=5, max_seconds=60, max_cost_usd=1.0)
MAIN_TASKS = [
    "f79439ad",
    "9f3f70fc",
    "a96b564e",
    "f5d96daf",
    "121ba48f",
    "368d9ba4",
    "b070486d",
    "a728a36e",
]


def minimal_task(**overrides) -> dict:
    """
    Build a small valid OSWorld-format task dict.

    Params:
        overrides: Top-level keys to replace.

    Returns:
        A task dict that parse_task accepts unless overrides break it.
    """
    task = {
        "id": "t1",
        "instruction": "Do it.",
        "config": [{"type": "chrome_open_tabs", "parameters": {"urls_to_open": ["https://example.com"]}}],
        "evaluator": {
            "func": "is_expected_url_pattern_match",
            "result": {"type": "active_url_from_accessTree"},
            "expected": {"type": "rule", "rules": {"expected": ["example"]}},
        },
    }
    task.update(overrides)
    return task


def test_osworld_v1_loads_the_chosen_tasks_in_order():
    loaded = load_benchmark("osworld_v1")
    assert [task.id[:8] for task in loaded] == MAIN_TASKS
    assert len(load_benchmark("osworld_v1", include_backups=True)) == 15
    assert all(task.budget.max_cost_usd == 15.0 for task in loaded)


def test_copied_task_files_match_their_file_names():
    for path in (TASKS_ROOT / "osworld_v1").glob("*-*.json"):
        assert json.loads(path.read_text())["id"] == path.stem


def test_local_demo_serves_the_demo_folder():
    (demo,) = load_benchmark("local")
    serve = demo.setup[0]
    assert serve["type"] == "serve_local"
    assert Path(serve["parameters"]["path"]) == (TASKS_ROOT.parent / "demo").resolve()


@pytest.mark.parametrize(
    "overrides",
    [
        {"config": [{"type": "download", "parameters": {}}]},
        {"evaluator": {"func": "compare_pdfs", "result": {"type": "vm_file"}, "expected": None}},
        {"evaluator": {"func": "check_direct_json_object", "result": {"type": "bookmarks"}}},
        {
            "evaluator": {
                "func": "check_direct_json_object",
                "result": {"type": "active_tab_html_parse", "category": "class"},
                "expected": {"type": "rule", "rules": {"expected": {}}},
            }
        },
        {
            "evaluator": {
                "func": "check_direct_json_object",
                "result": {"type": "active_tab_url_parse", "parse_keys": []},
                "expected": {"type": "rule_relativeTime", "rules": {"relativeTime": {"from": "next Tuesday"}}},
            }
        },
    ],
)
def test_unsupported_tasks_are_rejected_at_load_time(overrides):
    with pytest.raises(TaskError):
        parse_task(minimal_task(**overrides), "test", BUDGET, "UTC", Path("."))


def test_loader_and_grader_support_the_same_readers_and_metrics():
    assert tasks.READERS == set(grading.READERS)
    assert tasks.METRICS == set(grading.METRICS)


def test_relative_time_resolution_leaves_the_task_rule_unchanged():
    rules = {"relativeTime": {"from": "5th next month"}, "expected": {"time": "{DoW}, {Month} {Day0D}, {Year}"}}
    now = datetime(2026, 12, 4, tzinfo=ZoneInfo("America/New_York"))
    resolved = resolve_relative_time(rules, now)
    assert resolved["expected"]["time"] == "Tue, Jan 05, 2027"
    assert rules["expected"]["time"] == "{DoW}, {Month} {Day0D}, {Year}"
