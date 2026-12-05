"""Prepare a fresh browser session for a task: serve local sites, seed site state and open the start tabs."""

import tempfile
import threading
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from src.browser.session import BrowserSession
from src.eval import osworld_v2
from src.eval.serve import make_server
from src.eval.tasks import Task

NAVIGATION_TIMEOUT_MS = 30_000


class SetupError(RuntimeError):
    """The task's start state could not be created, so the run must not count."""


@contextmanager
def task_environment(session: BrowserSession, task: Task) -> Iterator[Path]:
    """
    Apply a task's setup steps to a started session and keep local servers alive until exit.

    Params:
        session: A started BrowserSession with one blank tab.
        task: The task whose setup steps to apply, in order.

    Returns:
        A context manager yielding the run's scratch folder, which grading reads (for example,
        site cookies saved at setup). Local servers stop and the folder is deleted on exit.
    """
    with ExitStack() as stack:
        workdir = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="eval-run-")))
        local_url = None
        for step in task.setup:
            parameters = step["parameters"]
            if step["type"] == "serve_local":
                local_url = stack.enter_context(_serve(Path(parameters["path"])))
            elif step["type"] == "chrome_open_tabs":
                urls = [_fill_local_url(url, local_url) for url in parameters["urls_to_open"]]
                _open_tabs(session, urls)
            elif step["type"] == "osworld_v2_task":
                osworld_v2.setup_task(parameters["task"], workdir, lambda urls: _open_tabs(session, urls))
            else:
                raise SetupError(f"Unsupported setup step: {step['type']}")
        yield workdir


@contextmanager
def _serve(root: Path) -> Iterator[str]:
    """
    Serve a directory on a free loopback port in a background thread.

    Params:
        root: Directory to serve.

    Returns:
        A context manager yielding the server's base URL, without a trailing slash.
    """
    if not root.is_dir():
        raise SetupError(f"Local site directory does not exist: {root}")
    server = make_server(root, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _fill_local_url(url: str, local_url: str | None) -> str:
    """
    Replace the {local} placeholder with the base URL of the task's local server.

    Params:
        url: A start URL, possibly containing {local}.
        local_url: Base URL from an earlier serve_local step, or None.

    Returns:
        The URL with the placeholder filled in.
    """
    if "{local}" not in url:
        return url
    if local_url is None:
        raise SetupError("A start URL uses {local} but the task serves no local site.")
    return url.replace("{local}", local_url)


def _open_tabs(session: BrowserSession, urls: list[str]) -> None:
    """
    Load the first URL in the current tab and each later URL in a new tab; the last tab stays active.

    Params:
        session: A started BrowserSession.
        urls: Absolute URLs to open, in order.

    Returns:
        None.
    """
    try:
        for index, url in enumerate(urls):
            page = session.page if index == 0 else session.context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
            session.page = page
        session.page.bring_to_front()
    except PlaywrightError as exc:
        raise SetupError(f"Could not open start tabs: {exc}") from exc
