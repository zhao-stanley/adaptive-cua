"""Benchmark task loading and validation.

A benchmark is a directory under src/eval/tasks holding a manifest.json and one OSWorld-format JSON
file per task. An OSWorld 2.0 manifest ("format": "osworld_v2") instead names downloaded task classes,
which run their own setup and grading through src/eval/osworld_v2.py. Loading fails fast if a task
needs a setup step, reader, metric or relative date that this pipeline does not implement, or an
OSWorld helper that osworld_v2.py does not provide, so unsupported tasks never reach a paid run.
"""

import copy
import json
from dataclasses import dataclass
from pathlib import Path

from src.eval import osworld_v2
from src.eval.osworld_metrics import is_supported_relative_time

TASKS_ROOT = Path(__file__).parent / "tasks"

# launch and activate_window start and focus Chrome inside OSWorld's VM; a fresh session covers both.
IGNORED_SETUP_STEPS = {"launch", "activate_window"}
SETUP_STEPS = {"chrome_open_tabs", "serve_local"}
READERS = {
    "active_tab_html_parse",
    "active_tab_info",
    "active_tab_url_and_body_text",
    "active_tab_url_parse",
    "active_url_from_accessTree",
    "page_info",
    "url_dashPart",
    "url_path_parse",
}
METRICS = {
    "check_direct_json_object",
    "check_url_and_content_include",
    "is_added_to_steam_cart",
    "is_expected_active_tab",
    "is_expected_url_pattern_match",
}
EXPECTED_TYPES = {"rule", "rule_relativeTime"}


class TaskError(ValueError):
    """A task file or manifest cannot be run by this pipeline."""


@dataclass(frozen=True)
class Budget:
    max_steps: int
    max_seconds: float
    max_cost_usd: float


@dataclass(frozen=True)
class Check:
    """One scoring step: read page state, then score it against an expected rule."""

    metric: str
    reader: dict
    expected: dict | None


@dataclass(frozen=True)
class Task:
    id: str
    benchmark: str
    instruction: str
    setup: tuple[dict, ...]
    checks: tuple[Check, ...]
    conjunction: str
    budget: Budget
    timezone: str


def load_benchmark(name: str, *, include_backups: bool = False, root: Path = TASKS_ROOT) -> list[Task]:
    """
    Load and validate every task of a benchmark, in manifest order.

    Params:
        name: Benchmark directory name under root, such as "osworld_v1".
        include_backups: Also load the manifest's backup tasks, after the main tasks.
        root: Directory that holds benchmark directories.

    Returns:
        The benchmark's tasks.
    """
    directory = root / name
    manifest = json.loads((directory / "manifest.json").read_text())
    budget = Budget(**manifest["budget"])
    task_ids = list(manifest["tasks"])
    if include_backups:
        task_ids += manifest.get("backups", [])
    tasks = []
    for task_id in task_ids:
        if manifest.get("format") == "osworld_v2":
            tasks.append(osworld_v2_task(task_id, name, budget, manifest["timezone"]))
            continue
        raw = json.loads((directory / f"{task_id}.json").read_text())
        tasks.append(parse_task(raw, name, budget, manifest["timezone"], directory))
    return tasks


def parse_task(raw: dict, benchmark: str, budget: Budget, timezone: str, directory: Path) -> Task:
    """
    Convert one OSWorld-format task dict into a validated Task.

    Params:
        raw: Parsed task JSON with id, instruction, config and evaluator.
        benchmark: Name of the benchmark the task belongs to.
        budget: Step, time and spending limits for each run of the task.
        timezone: IANA timezone used to resolve relative dates when a rule names none.
        directory: Folder the task file came from; serve_local paths are relative to it.

    Returns:
        A Task holding deep copies of the raw setup and evaluator data.
    """
    task_id = raw["id"]
    setup = []
    for step in raw.get("config", []):
        if step["type"] in IGNORED_SETUP_STEPS:
            continue
        if step["type"] not in SETUP_STEPS:
            raise TaskError(f"{task_id}: unsupported setup step {step['type']!r}")
        step = copy.deepcopy(step)
        if step["type"] == "serve_local":
            step["parameters"]["path"] = str((directory / step["parameters"]["path"]).resolve())
        setup.append(step)
    evaluator = raw["evaluator"]
    conjunction = evaluator.get("conj", "and")
    if conjunction not in {"and", "or"}:
        raise TaskError(f"{task_id}: unsupported conjunction {conjunction!r}")
    return Task(
        id=task_id,
        benchmark=benchmark,
        instruction=raw["instruction"],
        setup=tuple(setup),
        checks=_parse_checks(task_id, evaluator),
        conjunction=conjunction,
        budget=budget,
        timezone=timezone,
    )


def osworld_v2_task(task_id: str, benchmark: str, budget: Budget, timezone: str) -> Task:
    """
    Build a Task that runs a downloaded OSWorld 2.0 task class's own setup and grading.

    Params:
        task_id: Three-digit task number, such as "038".
        benchmark: Name of the benchmark the task belongs to.
        budget: Step, time and spending limits for each run of the task.
        timezone: IANA timezone recorded on the task.

    Returns:
        A Task with one osworld_v2_task setup step and one check that reports the class's score.
    """
    instruction = osworld_v2.task_instruction(task_id)
    reader = {"type": "osworld_v2_task", "task": task_id}
    return Task(
        id=task_id,
        benchmark=benchmark,
        instruction=instruction,
        setup=({"type": "osworld_v2_task", "parameters": {"task": task_id}},),
        checks=(Check("osworld_v2_score", reader, None),),
        conjunction="and",
        budget=budget,
        timezone=timezone,
    )


def _parse_checks(task_id: str, evaluator: dict) -> tuple[Check, ...]:
    """
    Pair each metric with its reader and expected rule, validating all three.

    Params:
        task_id: Task ID, used in error messages.
        evaluator: The task's raw OSWorld evaluator dict.

    Returns:
        One Check per metric, in evaluator order.
    """
    # OSWorld writes a single check as bare values and several checks as parallel lists.
    metrics = evaluator["func"]
    readers = evaluator["result"]
    expected = evaluator.get("expected")
    if not isinstance(metrics, list):
        metrics = [metrics]
        readers = [readers]
        expected = [expected]
    if expected is None:
        expected = [None] * len(metrics)
    if not len(metrics) == len(readers) == len(expected):
        raise TaskError(f"{task_id}: metric, reader and expected lists differ in length")
    checks = []
    for metric, reader, rule in zip(metrics, readers, expected, strict=True):
        if metric not in METRICS:
            raise TaskError(f"{task_id}: unsupported metric {metric!r}")
        if reader["type"] not in READERS:
            raise TaskError(f"{task_id}: unsupported reader {reader['type']!r}")
        if reader["type"] == "active_tab_html_parse" and reader.get("category") != "xpath":
            raise TaskError(f"{task_id}: only xpath HTML queries are supported")
        if rule is not None:
            if rule["type"] not in EXPECTED_TYPES:
                raise TaskError(f"{task_id}: unsupported expected type {rule['type']!r}")
            relative_time = rule["rules"].get("relativeTime")
            if rule["type"] == "rule_relativeTime" and not is_supported_relative_time(relative_time):
                raise TaskError(f"{task_id}: unsupported relative time {relative_time}")
        checks.append(Check(metric, copy.deepcopy(reader), copy.deepcopy(rule)))
    return tuple(checks)
