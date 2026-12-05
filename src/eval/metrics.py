"""Per-run and per-condition metrics for a sweep (report section 4.2).

Covers the report's metrics: success and progress rate (score above 0, for partial-credit tasks),
input tokens, screenshots and crops sent, full-structure sends (DOM/accessibility expansions) and
changes-only sends, the size of the representation sent, actions, cost per successful task, and
time to complete. Also counts the agent's own requests for more detail (report section 4.5).

Joins each scored row of results.jsonl with the run's trace events in the sweep's SQLite log.
Token counts come from the model's own usage reports, including compaction calls, and cost uses
src/agent/pricing.py. Aborted runs (spending cap hit) are left out of the metrics and counted
separately. Writes metrics.csv (one row per run) and summary.csv (one row per condition)
into the sweep folder, and prints the summary plus a per-task comparison.
"""

import csv
import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from src.agent.pricing import token_cost
from src.ops.database import RunDatabase
from src.policy.adaptive import READ_ONLY_ACTIONS

ADAPTIVE_LEVELS = ("changes", "structure", "crops", "screenshot")
NON_ACTION_TOOLS = READ_ONLY_ACTIONS | {"ask_user", "finish"}
# Tools the agent calls to get more detail than the layer chose to send (report section 4.5).
DETAIL_REQUEST_TOOLS = {"observe", "request_observation", "inspect_region"}
# Baseline levels whose every observation is a complete structure dump.
FULL_STRUCTURE_LEVELS = {"ax_tree", "dom", "combined"}


@dataclass(frozen=True)
class RunMetrics:
    task_id: str
    condition: str
    trial: int
    run_id: str
    score: float
    success: bool
    agent_status: str
    model_calls: int
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cost_usd: float
    actions: int
    observations: int
    images_sent: int
    level_changes: int
    level_structure: int
    level_crops: int
    level_screenshot: int
    screenshots_sent: int
    crops_sent: int
    full_structure_observations: int
    changes_only_observations: int
    agent_detail_requests: int
    text_kb_sent: float
    image_kb_sent: float
    seconds: float
    model_latency_seconds: float


def run_metrics(row: dict, events: list[dict]) -> RunMetrics:
    """
    Compute one run's metrics from its result row and trace events.

    Params:
        row: A scored row from results.jsonl.
        events: The run's events in order, each with "kind", "time" and a decoded "payload".

    Returns:
        The run's metrics.
    """
    model_calls = 0
    input_tokens = 0
    cached_tokens = 0
    output_tokens = 0
    reasoning_tokens = 0
    actions = 0
    observations = 0
    images_sent = 0
    screenshots_sent = 0
    crops_sent = 0
    full_structure = 0
    changes_only = 0
    detail_requests = 0
    text_bytes = 0
    image_bytes = 0
    levels = defaultdict(int)
    model_latency = 0.0
    started = None
    finished = None
    for event in events:
        kind = event["kind"]
        payload = event["payload"]
        if kind in {"response", "compaction"}:
            usage = payload.get("usage") or {}
            input_tokens += usage.get("input_tokens", 0)
            cached_tokens += (usage.get("input_tokens_details") or {}).get("cached_tokens", 0)
            output_tokens += usage.get("output_tokens", 0)
            reasoning_tokens += (usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0)
            model_latency += payload.get("latency_seconds", 0.0)
        if kind == "response":
            model_calls += 1
        elif kind == "tool_result":
            name = payload.get("name")
            if name not in NON_ACTION_TOOLS:
                actions += 1
            if name in DETAIL_REQUEST_TOOLS:
                detail_requests += 1
        elif kind == "observation_sent":
            observations += 1
            images_sent += len(payload.get("image_files", []))
            levels[payload.get("level")] += 1
            screenshots, crops = _visual_counts(payload)
            screenshots_sent += screenshots
            crops_sent += crops
            structure = _structure_kind(payload)
            full_structure += structure == "full"
            changes_only += structure == "delta"
            text_bytes += payload.get("text_bytes", 0)
            image_bytes += payload.get("image_bytes", 0)
        elif kind == "user" and started is None:
            started = datetime.fromisoformat(event["time"])
        elif kind == "pause":
            finished = datetime.fromisoformat(event["time"])
    seconds = (finished - started).total_seconds() if started and finished else 0.0
    return RunMetrics(
        task_id=row["task_id"],
        condition=row["condition"],
        trial=row["trial"],
        run_id=row["run_id"],
        score=row["score"],
        success=row["score"] == 1,
        agent_status=row["agent_status"],
        model_calls=model_calls,
        input_tokens=input_tokens,
        cached_tokens=cached_tokens,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning_tokens,
        cost_usd=token_cost(input_tokens, cached_tokens, output_tokens),
        actions=actions,
        observations=observations,
        images_sent=images_sent,
        level_changes=levels["changes"],
        level_structure=levels["structure"],
        level_crops=levels["crops"],
        level_screenshot=levels["screenshot"],
        screenshots_sent=screenshots_sent,
        crops_sent=crops_sent,
        full_structure_observations=full_structure,
        changes_only_observations=changes_only,
        agent_detail_requests=detail_requests,
        text_kb_sent=text_bytes / 1024,
        image_kb_sent=image_bytes / 1024,
        seconds=seconds,
        model_latency_seconds=model_latency,
    )


def _visual_counts(payload: dict) -> tuple[int, int]:
    """
    Count the full screenshots and the crops in one sent observation.

    Params:
        payload: An observation_sent event payload.

    Returns:
        (screenshots, crops). Baselines list no visuals, so their images count as screenshots.
    """
    visuals = payload.get("visuals")
    if visuals is None:
        return len(payload.get("image_files", [])), 0
    screenshots = sum(1 for visual in visuals if visual.get("kind") == "screenshot")
    crops = sum(1 for visual in visuals if visual.get("kind") == "crop")
    return screenshots, crops


def _structure_kind(payload: dict) -> str | None:
    """
    Say how much page structure one sent observation carried.

    Params:
        payload: An observation_sent event payload.

    Returns:
        "full" for a complete structure, "delta" for changes only, None for no structure.
    """
    mode = payload.get("structure_mode")
    if mode in {"full", "delta"}:
        return mode
    if payload.get("level") in FULL_STRUCTURE_LEVELS:
        return "full"
    return None


def latest_scored_rows(results_path: Path) -> list[dict]:
    """
    Read results.jsonl, keeping the last scored row for each (task, condition, trial).

    Params:
        results_path: The sweep's results file.

    Returns:
        Scored rows in first-seen order.
    """
    latest = {}
    for line in results_path.read_text().splitlines():
        row = json.loads(line)
        if row["score"] is None:
            continue
        latest[(row["task_id"], row["condition"], row["trial"])] = row
    return list(latest.values())


def aborted_counts(results_path: Path) -> dict[str, int]:
    """
    Count the runs each condition lost to the spending cap.

    Params:
        results_path: The sweep's results file.

    Returns:
        {condition: number of distinct (task, trial) runs marked aborted}.
    """
    aborted = set()
    for line in results_path.read_text().splitlines():
        row = json.loads(line)
        if row.get("aborted"):
            aborted.add((row["task_id"], row["condition"], row["trial"]))
    counts = defaultdict(int)
    for _, condition, _ in aborted:
        counts[condition] += 1
    return dict(counts)


def load_events(database: RunDatabase, run_id: str) -> list[dict]:
    """
    Load a run's events with their JSON payloads decoded.

    Params:
        database: The sweep's run database.
        run_id: The run to load.

    Returns:
        Events in order, each with "kind", "time" and "payload".
    """
    events = []
    for record in database.events(run_id):
        payload = json.loads(record["payload_json"])
        events.append({"kind": record["kind"], "time": record["time"], "payload": payload})
    return events


def summarize(runs: list[RunMetrics], aborted: dict[str, int] | None = None) -> list[dict]:
    """
    Aggregate run metrics per condition.

    Params:
        runs: Metrics of every scored run in the sweep.
        aborted: Runs per condition stopped by the spending cap, shown alongside the scored ones.

    Returns:
        One dict per condition, in first-seen order, with means, totals and cost per success.
    """
    by_condition = defaultdict(list)
    for run in runs:
        by_condition[run.condition].append(run)
    summary = []
    for condition, group in by_condition.items():
        count = len(group)
        successes = sum(run.success for run in group)
        progressed = sum(run.score > 0 for run in group)
        total_cost = sum(run.cost_usd for run in group)
        cost_per_success = total_cost / successes if successes else None
        success_seconds = [run.seconds for run in group if run.success]
        mean_seconds_success = sum(success_seconds) / len(success_seconds) if success_seconds else None
        summary.append(
            {
                "condition": condition,
                "runs": count,
                "aborted": (aborted or {}).get(condition, 0),
                "success_rate": successes / count,
                "progress_rate": progressed / count,
                "mean_score": sum(run.score for run in group) / count,
                "mean_input_tokens": sum(run.input_tokens for run in group) / count,
                "mean_cached_tokens": sum(run.cached_tokens for run in group) / count,
                "mean_output_tokens": sum(run.output_tokens for run in group) / count,
                "mean_cost_usd": total_cost / count,
                "total_cost_usd": total_cost,
                "cost_per_success_usd": cost_per_success,
                "mean_actions": sum(run.actions for run in group) / count,
                "mean_images_sent": sum(run.images_sent for run in group) / count,
                "mean_screenshots_sent": sum(run.screenshots_sent for run in group) / count,
                "mean_crops_sent": sum(run.crops_sent for run in group) / count,
                "mean_full_structure": sum(run.full_structure_observations for run in group) / count,
                "mean_changes_only": sum(run.changes_only_observations for run in group) / count,
                "mean_detail_requests": sum(run.agent_detail_requests for run in group) / count,
                "mean_representation_kb": sum(run.text_kb_sent + run.image_kb_sent for run in group) / count,
                "mean_seconds": sum(run.seconds for run in group) / count,
                "mean_seconds_success": mean_seconds_success,
            }
        )
    return summary


def per_task(runs: list[RunMetrics]) -> dict[str, dict[str, dict]]:
    """
    Aggregate success rate and mean cost per task and condition, for paired comparisons.

    Params:
        runs: Metrics of every scored run in the sweep.

    Returns:
        {task_id: {condition: {"success_rate", "mean_cost_usd", "runs"}}}.
    """
    groups = defaultdict(list)
    for run in runs:
        groups[(run.task_id, run.condition)].append(run)
    table = defaultdict(dict)
    for (task_id, condition), group in groups.items():
        count = len(group)
        table[task_id][condition] = {
            "success_rate": sum(run.success for run in group) / count,
            "mean_cost_usd": sum(run.cost_usd for run in group) / count,
            "runs": count,
        }
    return dict(table)


def report(sweep_dir: Path) -> list[dict]:
    """
    Compute, save and print a sweep's metrics.

    Params:
        sweep_dir: Folder holding results.jsonl and runs/runs.sqlite3.

    Returns:
        The per-condition summary.
    """
    database = RunDatabase(sweep_dir / "runs" / "runs.sqlite3")
    results_path = sweep_dir / "results.jsonl"
    runs = []
    for row in latest_scored_rows(results_path):
        runs.append(run_metrics(row, load_events(database, row["run_id"])))
    if not runs:
        print("No scored runs yet.")
        return []
    _write_csv(sweep_dir / "metrics.csv", [asdict(run) for run in runs])
    summary = summarize(runs, aborted_counts(results_path))
    _write_csv(sweep_dir / "summary.csv", summary)
    print(_format_table(summary))
    print()
    print(_format_per_task(per_task(runs), [entry["condition"] for entry in summary]))
    return summary


def _write_csv(path: Path, rows: list[dict]) -> None:
    """
    Write dict rows to a CSV file with a header from the first row's keys.

    Params:
        path: Output file.
        rows: Rows that share the same keys; must not be empty.

    Returns:
        None.
    """
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _format_table(summary: list[dict]) -> str:
    """
    Format the per-condition summary as an aligned text table.

    Params:
        summary: Output of summarize.

    Returns:
        The table as text.
    """
    columns = list(summary[0])
    cells = [columns]
    for entry in summary:
        cells.append([_format_value(entry[column]) for column in columns])
    widths = [max(len(row[index]) for row in cells) for index in range(len(columns))]
    lines = []
    for row in cells:
        lines.append("  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)))
    return "\n".join(lines)


def _format_per_task(table: dict[str, dict[str, dict]], conditions: list[str]) -> str:
    """
    Format success rate and mean cost per task for each condition.

    Params:
        table: Output of per_task.
        conditions: Column order.

    Returns:
        One line per task, "success/cost" for each condition.
    """
    lines = ["task      " + "  ".join(condition.ljust(16) for condition in conditions)]
    for task_id, by_condition in table.items():
        cells = []
        for condition in conditions:
            entry = by_condition.get(condition)
            cell = "-" if entry is None else f"{entry['success_rate']:.2f}/${entry['mean_cost_usd']:.3f}"
            cells.append(cell.ljust(16))
        lines.append(task_id[:8].ljust(10) + "  ".join(cells))
    return "\n".join(lines)


def _format_value(value) -> str:
    """
    Format one summary value for display.

    Params:
        value: A number, string or None.

    Returns:
        Text with floats rounded to three decimals and None shown as "-".
    """
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)
