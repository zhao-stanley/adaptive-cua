"""OSWorld 2.0 task classes run through our stand-in helpers against a fake stateful site, offline."""

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from src.browser.session import BrowserSession
from src.eval import osworld_v2
from src.eval.grading import grade
from src.eval.runner import active_page
from src.eval.setup import task_environment
from src.eval.tasks import TASKS_ROOT, Budget, load_benchmark, osworld_v2_task

BUDGET = Budget(max_steps=5, max_seconds=60, max_cost_usd=1.0)

# Shaped like a downloaded OSWorld 2.0 task: seeds a site, opens it, and passes once "done" is set.
FAKE_TASK = """
import os
from desktop_env.task_base import BaseTask
from desktop_env.controllers.website import prepare_stateful_website_urls
from desktop_env.evaluators.getters import get_state_with_cookie


class Task900(BaseTask):
    instruction = "Mark the job done."

    def setup(self, setup_controller, use_proxy=False):
        setup_controller.launch(["google-chrome"])
        urls = prepare_stateful_website_urls(
            app=os.environ["FAKE_SITE"], state={"data": {"done": False}}, cache_dir=setup_controller.cache_dir
        )
        setup_controller._chrome_open_tabs_setup(urls)

    def evaluate(self, env):
        state = get_state_with_cookie(env, {"url": os.environ["FAKE_SITE"], "return_type": "json"})
        return 1.0 if state["data"]["done"] else 0.0


TASK_CLASS = Task900
"""


class StateSite(BaseHTTPRequestHandler):
    """Fake OSWorld-web site: /api/state keyed by a user_id cookie, and a plain page elsewhere."""

    states: dict[str, dict] = {}

    def do_GET(self):
        if self.path != "/api/state":
            self._send(200, b"<html><body><h1>Jobs</h1></body></html>", "text/html")
            return
        user_id = self._user_id()
        if user_id is None:
            user_id = str(uuid.uuid4())
            self._send(200, b"{}", "application/json", cookie=user_id)
            return
        body = json.dumps({"user_id": user_id, "state": self.states.get(user_id)}).encode()
        self._send(200, body, "application/json")

    def do_PUT(self):
        length = int(self.headers["Content-Length"])
        self.states[self._user_id()] = json.loads(self.rfile.read(length))
        self._send(200, b"{}", "application/json")

    def _user_id(self) -> str | None:
        cookie = self.headers.get("Cookie", "")
        if cookie.startswith("user_id="):
            return cookie.split("=", 1)[1]
        return None

    def _send(self, status: int, body: bytes, content_type: str, cookie: str | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if cookie:
            self.send_header("Set-Cookie", f"user_id={cookie}; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def site(monkeypatch, tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), StateSite)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setenv("FAKE_SITE", url)
    monkeypatch.setattr(osworld_v2, "TASKS_DIR", tmp_path)
    (tmp_path / "task_900.py").write_text(FAKE_TASK)
    yield url
    server.shutdown()
    server.server_close()


@pytest.fixture
def session():
    browser_session = BrowserSession(headless=True)
    browser_session.start()
    yield browser_session
    browser_session.close()


def test_task_class_seeds_opens_and_grades_site_state(site, session):
    task = osworld_v2_task("900", "test", BUDGET, "UTC")
    assert task.instruction == "Mark the job done."
    with task_environment(session, task) as workdir:
        assert session.page.url.startswith(site)
        assert "cookie=" in session.page.url
        untouched = grade(active_page(session), task, workdir=workdir)
        (entry,) = json.loads((workdir / "state_cookie.json").read_text())["entries"]
        StateSite.states[entry["user_id_cookie"]] = {"data": {"done": True}}
        finished = grade(active_page(session), task, workdir=workdir)
    assert untouched.score == 0.0
    assert finished.score == 1.0


def test_unavailable_site_raises_instead_of_scoring_zero(site, session, monkeypatch):
    monkeypatch.setenv("FAKE_SITE", "http://127.0.0.1:9")
    task = osworld_v2_task("900", "test", BUDGET, "UTC")
    with pytest.raises(osworld_v2.StateError):
        with task_environment(session, task):
            pass


def test_task_needing_other_osworld_helpers_fails_at_load(site):
    (osworld_v2.TASKS_DIR / "task_901.py").write_text("from desktop_env.controllers.setup import SetupController\n")
    with pytest.raises(ModuleNotFoundError):
        osworld_v2.load_task_class("901")


def test_osworld_v2_manifest_pins_its_tasks():
    manifest = json.loads((TASKS_ROOT / "osworld_v2" / "manifest.json").read_text())
    assert manifest["tasks"] == ["038", "073", "070", "021"]
    assert manifest["budget"] == {"max_steps": 300, "max_seconds": 7200, "max_cost_usd": 150.0}


@pytest.mark.skipif(not (osworld_v2.TASKS_DIR / "task_038.py").exists(), reason="gated tasks not fetched")
def test_fetched_tasks_load_with_their_instructions():
    tasks = load_benchmark("osworld_v2")
    assert [task.id for task in tasks] == ["038", "073", "070", "021"]
    assert all(task.instruction for task in tasks)
