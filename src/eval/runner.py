"""Run benchmark tasks under each observation condition and record graded results.

Usage:
    eval run --sweep NAME [--benchmark osworld_v1] [--tasks ID_PREFIX ...] [--conditions ...] [--trials N]
    eval report --sweep NAME
    eval fetch --benchmark osworld_v2

Each run gets a fresh browser, the task's start tabs, one agent conversation, and an independent
grade of the final page. Rows are appended to runs/eval/<sweep>/results.jsonl as runs finish, so an
interrupted sweep resumes by skipping every (task, condition, trial) that already has a score.
Runs whose setup or execution crashed have no score and are retried on resume. Runs stopped by the
spending cap are marked aborted: they are neither scored nor retried.
"""

import argparse
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import Page

from src.agent.config import OBSERVATION_MODES, AgentConfig, ConfigurationError
from src.agent.loop import Agent, create_agent
from src.browser.session import BrowserSession
from src.eval import osworld_v2
from src.eval.grading import grade
from src.eval.setup import task_environment
from src.eval.tasks import TASKS_ROOT, Task, load_benchmark

DEFAULT_CONDITIONS = ("adaptive", "full", "ax_tree", "screenshot")
RUNS_ROOT = Path("runs/eval")
# Same default answer as OSWorld 2.0's simulated user gives to questions outside its script.
ASK_USER_REPLY = "No further information is available; proceed with your best judgment."

AgentFactory = Callable[[BrowserSession, AgentConfig], Agent]


def run_sweep(
    tasks: list[Task],
    conditions: tuple[str, ...],
    trials: int,
    sweep_dir: Path,
    *,
    headless: bool = False,
    agent_factory: AgentFactory = create_agent,
    emit: Callable[[str], None] = print,
) -> list[dict]:
    """
    Run every missing (task, condition, trial) combination and append its result row.

    Params:
        tasks: Tasks to run, in order.
        conditions: Observation modes to compare.
        trials: Number of repetitions of each task and condition, at least 1.
        sweep_dir: Folder for results.jsonl and the runs' traces.
        headless: Run Chromium without a window.
        agent_factory: Builds the agent for a session and config; tests pass a scripted model.
        emit: Receives one progress line per run.

    Returns:
        The rows written by this call, in run order.
    """
    if trials < 1:
        raise ValueError("trials must be at least 1.")
    unknown = set(conditions) - set(OBSERVATION_MODES)
    if unknown:
        raise ValueError(f"Unknown conditions: {sorted(unknown)}")
    sweep_dir.mkdir(parents=True, exist_ok=True)
    results_path = sweep_dir / "results.jsonl"
    done = completed_keys(results_path)
    rows = []
    # Conditions are interleaved per task so live-site changes during a sweep affect them evenly.
    for trial in range(1, trials + 1):
        for task in tasks:
            for condition in conditions:
                if (task.id, condition, trial) in done:
                    continue
                row = run_one(task, condition, trial, sweep_dir, headless=headless, agent_factory=agent_factory)
                with results_path.open("a") as stream:
                    stream.write(json.dumps(row) + "\n")
                rows.append(row)
                emit(f"[{task.id[:8]} {condition} trial {trial}] score={row['score']} status={row['agent_status']}")
    return rows


def run_one(
    task: Task,
    condition: str,
    trial: int,
    sweep_dir: Path,
    *,
    headless: bool,
    agent_factory: AgentFactory,
) -> dict:
    """
    Run one task once under one condition and grade the final browser state.

    Params:
        task: The task to run.
        condition: Observation mode for the agent.
        trial: Repetition number, starting at 1.
        sweep_dir: Folder whose runs/ subfolder receives the trace.
        headless: Run Chromium without a window.
        agent_factory: Builds the agent for the session and config.

    Returns:
        A result row. score is None when setup or execution crashed, so the run is retried later,
        and also when the run hit its spending cap, which sets aborted so the run is not retried.
    """
    row = {
        "task_id": task.id,
        "benchmark": task.benchmark,
        "condition": condition,
        "trial": trial,
        "run_id": None,
        "agent_status": None,
        "agent_message": None,
        "grade_score": None,
        "score": None,
        "checks": [],
        "error": None,
        "aborted": False,
        "started_at": datetime.now(UTC).isoformat(),
    }
    config = AgentConfig(
        observation_mode=condition,
        max_steps=task.budget.max_steps,
        max_seconds=task.budget.max_seconds,
        max_cost_usd=task.budget.max_cost_usd,
        ask_user_reply=ASK_USER_REPLY,
        trace_dir=sweep_dir / "runs",
    )
    session = BrowserSession(headless=headless)
    try:
        session.start()
        with task_environment(session, task) as workdir:
            agent = agent_factory(session, config)
            row["run_id"] = agent.trace.path.name
            try:
                outcome = agent.run(task.instruction, emit=lambda line: None)
            finally:
                agent.close()
            row["agent_status"] = outcome.status
            row["agent_message"] = outcome.message
            result = grade(active_page(session), task, workdir=workdir)
        row["grade_score"] = result.score
        row["checks"] = list(result.checks)
        if outcome.status == "over_budget":
            # The spending cap guards against runaway runs; they are reviewed by hand, not scored.
            row["aborted"] = True
        elif outcome.status == "blocked":
            # Like OSWorld's FAIL action, declaring the task blocked scores 0 whatever the page shows.
            row["score"] = 0.0
        else:
            row["score"] = result.score
    except ConfigurationError:
        # A missing API key or bad setting would fail every run the same way, so stop the sweep.
        raise
    except Exception as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        session.close()
        row["finished_at"] = datetime.now(UTC).isoformat()
    return row


def active_page(session: BrowserSession) -> Page:
    """
    Find the tab the agent was last using.

    Params:
        session: The run's browser session.

    Returns:
        The session's current page, or the newest open tab if that page was closed.
    """
    if session.page is not None and not session.page.is_closed():
        return session.page
    pages = session.context.pages
    if not pages:
        raise RuntimeError("No open tab to grade.")
    return pages[-1]


def completed_keys(results_path: Path) -> set[tuple[str, str, int]]:
    """
    Collect the (task, condition, trial) combinations that are finished: scored or aborted.

    Params:
        results_path: The sweep's results.jsonl; it may not exist yet.

    Returns:
        Keys of rows that must not be rerun.
    """
    if not results_path.exists():
        return set()
    keys = set()
    for line in results_path.read_text().splitlines():
        row = json.loads(line)
        if row["score"] is not None or row.get("aborted"):
            keys.add((row["task_id"], row["condition"], row["trial"]))
    return keys


def select_tasks(tasks: list[Task], prefixes: list[str] | None) -> list[Task]:
    """
    Keep the tasks whose IDs start with any of the given prefixes.

    Params:
        tasks: Candidate tasks.
        prefixes: ID prefixes, or None to keep every task.

    Returns:
        Matching tasks in their original order.
    """
    if not prefixes:
        return tasks
    selected = [task for task in tasks if any(task.id.startswith(prefix) for prefix in prefixes)]
    unmatched = [prefix for prefix in prefixes if not any(task.id.startswith(prefix) for task in tasks)]
    if unmatched:
        raise ValueError(f"No task matches: {unmatched}")
    return selected


def main() -> int:
    """
    Command-line entry point for running sweeps and reporting their metrics.

    Returns:
        Process exit code.
    """
    from src.eval.metrics import report

    load_dotenv(Path.cwd() / ".env", override=False)
    parser = argparse.ArgumentParser(description="Run and report observation-condition evaluations.")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="Run a sweep, resuming if it already exists.")
    run_parser.add_argument("--sweep", required=True, help="Sweep name; results go to runs/eval/<sweep>.")
    run_parser.add_argument("--benchmark", default="osworld_v1", help="Task folder under src/eval/tasks.")
    run_parser.add_argument("--tasks", nargs="+", help="Task ID prefixes to run (default: all main tasks).")
    run_parser.add_argument("--include-backups", action="store_true", help="Allow selecting backup tasks.")
    run_parser.add_argument("--conditions", nargs="+", choices=OBSERVATION_MODES, default=list(DEFAULT_CONDITIONS))
    run_parser.add_argument("--trials", type=int, default=1)
    run_parser.add_argument("--headless", action="store_true")
    report_parser = commands.add_parser("report", help="Summarize a sweep's metrics.")
    report_parser.add_argument("--sweep", required=True)
    fetch_parser = commands.add_parser("fetch", help="Download gated OSWorld 2.0 tasks and their sites.")
    fetch_parser.add_argument("--benchmark", default="osworld_v2")
    args = parser.parse_args()
    if args.command == "fetch":
        osworld_v2.fetch(json.loads((TASKS_ROOT / args.benchmark / "manifest.json").read_text()))
        return 0
    sweep_dir = RUNS_ROOT / args.sweep
    if args.command == "report":
        report(sweep_dir)
        return 0
    tasks = load_benchmark(args.benchmark, include_backups=args.include_backups)
    tasks = select_tasks(tasks, args.tasks)
    run_sweep(tasks, tuple(args.conditions), args.trials, sweep_dir, headless=args.headless)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
