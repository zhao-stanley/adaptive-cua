"""Run OSWorld 2.0 task classes in our browser against locally hosted OSWorld-web sites.

OSWorld 2.0 tasks are Python classes in a gated Hugging Face dataset, so they are downloaded into
.cache/osworld_v2 by `eval fetch` and never stored in the repo. Each class's own setup() and
evaluate() run unchanged. They import a few helpers from OSWorld's desktop_env package; this module
provides stand-ins for exactly those helpers, backed by our Playwright session and the sites' state
API, so a task that needs anything else (desktop files, shell commands, other apps) fails at load.

A few tasks need one documented change to run without a desktop; see DESKTOP_FILES_AS_TABS. The same notes are
recorded in the benchmark manifest.

Each site exposes /api/state: a GET issues a user_id cookie, a PUT with that cookie seeds the task's
start state, and opening the site with ?cookie=<user_id> ties the browser to that state. Grading
reads the state back with the same cookie.
"""

import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests

CACHE_ROOT = Path(__file__).resolve().parents[2] / ".cache" / "osworld_v2"
TASKS_DIR = CACHE_ROOT / "tasks"
ASSETS_DIR = CACHE_ROOT / "assets"
SITES_DIR = CACHE_ROOT / "osworld-web"
COMPOSE_FILE = "docker-compose.eval.yml"
REQUEST_TIMEOUT_SECONDS = 30
COOKIE_NAME = "user_id"
# Grading model for tasks with an LLM judge, matching OSWorld's default unless OSWORLD_EVAL_MODEL is set.
JUDGE_MODEL_ENV = "OSWORLD_EVAL_MODEL"

# Task-specific deviation from the original class, limited to setup the agent cannot see.
# "021": the credit card image that setup downloads to the desktop is opened as the first browser
#        tab instead, because the agent has no file access.
DESKTOP_FILES_AS_TABS = {"021"}


class StateError(RuntimeError):
    """A site's state API or a task asset was unavailable, so the run must not count."""


# Fetching


def fetch(manifest: dict) -> None:
    """
    Download the pinned task classes, their assets and the needed sites into CACHE_ROOT.

    Params:
        manifest: The osworld_v2 manifest, with tasks_repo, assets_repo, sites_repo, sites and tasks.

    Returns:
        None. Prints the command that starts the sites.
    """
    from huggingface_hub import snapshot_download

    task_ids = list(manifest["tasks"]) + list(manifest.get("backups", []))
    tasks_repo = manifest["tasks_repo"]
    snapshot_download(
        tasks_repo["id"],
        repo_type="dataset",
        revision=tasks_repo["commit"],
        allow_patterns=[f"task_{task_id}.py" for task_id in task_ids],
        local_dir=TASKS_DIR,
    )
    assets_repo = manifest["assets_repo"]
    snapshot_download(
        assets_repo["id"],
        repo_type="dataset",
        revision=assets_repo["commit"],
        allow_patterns=[f"task_{task_id}/*" for task_id in task_ids],
        local_dir=ASSETS_DIR,
    )
    _fetch_sites(manifest["sites_repo"], manifest["sites"])
    print(f"Fetched {len(task_ids)} OSWorld 2.0 tasks into {CACHE_ROOT}.")
    print(f"Start the sites with: docker compose -p osworld-web -f {SITES_DIR / COMPOSE_FILE} up -d --build")


def _fetch_sites(sites_repo: dict, sites: list[str]) -> None:
    """
    Clone OSWorld-web at its pinned tag with only the needed site submodules, and write a compose file.

    Params:
        sites_repo: {"url": git URL, "tag": release tag}.
        sites: Submodule folder names, such as "teamchat_web".

    Returns:
        None.
    """
    if not SITES_DIR.exists():
        clone = ["git", "clone", "--depth", "1", "--branch", sites_repo["tag"], sites_repo["url"], str(SITES_DIR)]
        subprocess.run(clone, check=True)
    # Submodules are listed with SSH URLs; HTTPS needs no GitHub key for these public repos.
    gitmodules = SITES_DIR / ".gitmodules"
    gitmodules.write_text(gitmodules.read_text().replace("git@github.com:", "https://github.com/"))
    subprocess.run(["git", "submodule", "sync", "--quiet"], cwd=SITES_DIR, check=True)
    update = ["git", "submodule", "update", "--init", "--depth", "1", *sites]
    subprocess.run(update, cwd=SITES_DIR, check=True)
    lines = ["include:", "  - ./docker-compose.main.yml"]
    for site in sites:
        lines.append(f"  - ./{site}/web-compose.yml")
    (SITES_DIR / COMPOSE_FILE).write_text("\n".join(lines) + "\n")


# Loading


def load_task_class(task_id: str) -> type:
    """
    Import a downloaded OSWorld 2.0 task file and return its task class.

    Params:
        task_id: Three-digit task number, such as "038".

    Returns:
        The module's TASK_CLASS.
    """
    path = TASKS_DIR / f"task_{task_id}.py"
    if not path.exists():
        raise FileNotFoundError(f"{path} is missing; run `uv run eval fetch --benchmark osworld_v2` first.")
    _install_desktop_env()
    spec = importlib.util.spec_from_file_location(f"osworld_v2_task_{task_id}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.TASK_CLASS


def task_instruction(task_id: str) -> str:
    """
    Read a task's instruction the way OSWorld's runner does.

    Params:
        task_id: Three-digit task number.

    Returns:
        The instruction, including any values the task fills in when it is created (such as site URLs).
    """
    task = load_task_class(task_id)()
    return task.get("instruction", type(task).instruction)


def setup_task(task_id: str, workdir: Path, open_tabs: Callable[[list[str]], None]) -> None:
    """
    Run a task's own setup(): seed each site's state and open the start tabs.

    Params:
        task_id: Three-digit task number.
        workdir: Empty folder for this run; cookie files saved here are read again at grading.
        open_tabs: Opens the given URLs in the run's browser, the last one active.

    Returns:
        None.
    """
    task = load_task_class(task_id)()
    task.setup(SetupController(workdir, open_tabs, task_id))


def evaluate_task(task_id: str, workdir: Path) -> float:
    """
    Run a task's own evaluate() against the sites' current state.

    Params:
        task_id: Three-digit task number.
        workdir: The folder given to setup_task for this run.

    Returns:
        The task's score from 0 to 1.
    """
    task = load_task_class(task_id)()
    result = task.evaluate(Environment(workdir))
    # Some graders return {"score": ..., plus partial-score details}.
    if isinstance(result, dict):
        return float(result["score"])
    return float(result)


# Stand-ins for the OSWorld objects passed to setup() and evaluate()


class SetupController:
    """The parts of OSWorld's SetupController that browser-only tasks call."""

    def __init__(self, cache_dir: Path, open_tabs: Callable[[list[str]], None], task_id: str = ""):
        self.cache_dir = str(cache_dir)
        self._open_tabs = open_tabs
        self._task_id = task_id
        self._file_tabs: list[str] = []

    def launch(self, command: list[str], **kwargs) -> None:
        # Tasks launch Chrome and a debugging-port relay inside the VM; our session is already running.
        pass

    def execute(self, command: list[str], **kwargs) -> None:
        raise StateError(f"Task {self._task_id} runs shell commands in setup: {command}")

    def download(self, files: list[dict]) -> None:
        if self._task_id not in DESKTOP_FILES_AS_TABS:
            raise StateError(f"Task {self._task_id} downloads files to the desktop: {files}")
        for file in files:
            self._file_tabs.append(Path(get_cloud_file(None, {"path": file["url"]})).as_uri())

    def _chrome_open_tabs_setup(self, urls: list[str]) -> None:
        self._open_tabs(self._file_tabs + list(urls))

    def _activate_window_setup(self, window_name: str) -> None:
        pass

    def setup(self, steps: list[dict], use_proxy: bool = False) -> None:
        unsupported = [step["type"] for step in steps if step["type"] not in {"activate_window", "sleep"}]
        if unsupported:
            raise StateError(f"Unsupported OSWorld setup steps during evaluation: {unsupported}")


class Environment:
    """The parts of OSWorld's DesktopEnv that browser-only task graders read."""

    def __init__(self, cache_dir: Path):
        self.cache_dir = str(cache_dir)
        self.setup_controller = SetupController(cache_dir, lambda urls: None)
        self.enable_proxy = False
        self.is_environment_used = False
        # Our runner scores a "blocked" finish as 0 itself, so graders never see an OSWorld FAIL action.
        self.action_history: list = []


class EvaluationInfrastructureError(RuntimeError):
    """Stand-in for OSWorld's error when grading infrastructure, such as an LLM judge, fails."""

    def __init__(self, message: str, subtype: str = "", details: dict | None = None):
        super().__init__(message)
        self.subtype = subtype
        self.details = details or {}


class BaseTask(dict):
    """Stand-in for desktop_env.task_base.BaseTask: a dict of field overrides, readable as attributes."""

    def __init__(self, **overrides):
        super().__init__(overrides)

    def __getattr__(self, key: str):
        try:
            return self[key]
        except KeyError as exc:
            raise AttributeError(key) from exc


# Stand-ins for desktop_env helpers


def build_website_url(app: str) -> str:
    """
    Turn a site name into its local URL.

    Params:
        app: Site name, such as "teamchat".

    Returns:
        http://<app>.<WEBSITE_HOST_SUFFIX>, with the suffix defaulting to localhost.
    """
    suffix = os.environ.get("WEBSITE_HOST_SUFFIX", "localhost")
    return f"http://{app}.{suffix}"


def prepare_stateful_website_urls(
    app: str | list[str],
    state: str | dict | list,
    additional_urls: list[str] | str | None = None,
    cache_dir: str | None = None,
    cookie_save_name: str = "state_cookie.json",
) -> list[str]:
    """
    Seed one or more sites with start state and return their URLs tied to that state.

    Params:
        app: Site name or full URL, or a list of them.
        state: State dict, JSON text or local file path, or a list matching app.
        additional_urls: Extra URLs to open after the seeded sites.
        cache_dir: Folder for the cookie file that grading reads.
        cookie_save_name: Name of that cookie file.

    Returns:
        One URL per site with ?cookie=<user_id>, then the additional URLs.
    """
    apps = app if isinstance(app, list) else [app]
    states = state if isinstance(state, list) else [state]
    if isinstance(app, list) != isinstance(state, list) or len(apps) != len(states):
        raise ValueError("app and state must both be single values or lists of the same length")
    entries = []
    urls = []
    for target, raw_state in zip(apps, states, strict=True):
        entry = _seed_state(_site_url(target), _load_state(raw_state))
        entries.append(entry)
        urls.append(entry["final_url"])
    if isinstance(additional_urls, str):
        additional_urls = [additional_urls]
    for extra in additional_urls or []:
        urls.append(_site_url(extra))
    if cache_dir:
        cookie_path = Path(cache_dir) / cookie_save_name
        cookie_path.write_text(json.dumps({"entries": entries}, indent=2))
    return urls


def get_state_with_cookie(env: Environment, config: dict):
    """
    Read a site's current state using the cookie saved at setup.

    Params:
        env: The run's Environment.
        config: url (site URL), cookie_save_name, state_save_name and return_type ("json" or "file").

    Returns:
        The state dict for return_type "json", otherwise the path of a file holding it.
    """
    cookie_path = Path(env.cache_dir) / config.get("cookie_save_name", "state_cookie.json")
    entries = json.loads(cookie_path.read_text())["entries"]
    host = urlparse(config["url"]).netloc
    matches = [entry for entry in entries if urlparse(entry["state_endpoint"]).netloc == host]
    if len(matches) != 1:
        raise StateError(f"Expected one saved cookie for {host}, found {len(matches)}.")
    entry = matches[0]
    try:
        response = requests.get(
            entry["state_endpoint"],
            headers={"Cookie": f"{COOKIE_NAME}={entry['user_id_cookie']}"},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        body = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise StateError(f"Could not read state from {entry['state_endpoint']}: {exc}") from exc
    state = body.get("state", body)
    if config.get("return_type", "file") == "json":
        return state
    state_path = Path(env.cache_dir) / config.get("state_save_name", "state_fetched.json")
    state_path.write_text(json.dumps(state, indent=2))
    return str(state_path)


def generate_text(
    prompt: str,
    image_paths=None,
    options: dict | None = None,
    *,
    system: str | None = None,
    default_model: str = "gpt-4o",
    default_max_tokens: int = 512,
    **kwargs,
) -> str:
    """
    Ask the grading model a text question, as OSWorld's LLM judge does.

    Params:
        prompt: The user message.
        image_paths: Images to attach; unsupported, must be empty.
        options: Overrides; temperature and max_tokens are honored.
        system: Optional system message.
        default_model: Model used unless OSWORLD_EVAL_MODEL is set.
        default_max_tokens: Output cap unless options sets max_tokens.
        kwargs: Other OSWorld backend settings, ignored.

    Returns:
        The model's reply text.
    """
    from openai import OpenAI

    if image_paths:
        raise EvaluationInfrastructureError("Image prompts for the grading model are not supported.")
    options = options or {}
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    response = OpenAI().chat.completions.create(
        model=os.environ.get(JUDGE_MODEL_ENV, default_model),
        messages=messages,
        temperature=options.get("temperature", 0.0),
        max_tokens=options.get("max_tokens", default_max_tokens),
    )
    return response.choices[0].message.content or ""


def get_cloud_file(env: Environment, config: dict) -> str:
    """
    Resolve a task asset that fetch already downloaded.

    Params:
        env: The run's Environment (unused; assets are shared).
        config: {"path": asset path from asset(), "dest": OSWorld's local name}.

    Returns:
        The asset's local path.
    """
    path = Path(config["path"])
    if not path.exists():
        raise StateError(f"Asset {path} is missing; run `uv run eval fetch --benchmark osworld_v2`.")
    return str(path)


def asset(path: str) -> str:
    """
    Locate a task asset in the local asset cache.

    Params:
        path: Asset path relative to the assets dataset, such as "task_038/state_1.json".

    Returns:
        Its path under ASSETS_DIR, as a string.
    """
    return str(ASSETS_DIR / path.lstrip("/"))


def resolve_local_source(source: str) -> str | None:
    """
    Return source if it names an existing local file.

    Params:
        source: A path or URL.

    Returns:
        The path, or None for URLs and missing files.
    """
    if "://" in source or not Path(source).exists():
        return None
    return source


def _site_url(target: str) -> str:
    """
    Expand a site name to a URL, leaving full URLs unchanged.

    Params:
        target: Site name or http(s) URL.

    Returns:
        An absolute URL.
    """
    parsed = urlparse(target)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return target
    return build_website_url(target)


def _load_state(raw_state: str | dict) -> dict:
    """
    Parse a state given as a dict, a local file path or JSON text.

    Params:
        raw_state: The state as a task passes it.

    Returns:
        The state dict.
    """
    if isinstance(raw_state, dict):
        return raw_state
    local = resolve_local_source(raw_state.strip())
    if local is not None:
        return json.loads(Path(local).read_text(encoding="utf-8"))
    if raw_state.strip().startswith(("http://", "https://")):
        raise StateError(f"Remote state {raw_state} is not supported; assets must be fetched first.")
    return json.loads(raw_state)


def _seed_state(site_url: str, state: dict) -> dict:
    """
    Get a fresh user_id cookie from a site and store the start state under it.

    Params:
        site_url: The site's URL, possibly with a path.
        state: Start state to PUT.

    Returns:
        The saved cookie entry, including final_url to open in the browser.
    """
    parsed = urlparse(site_url)
    endpoint = urljoin(f"{parsed.scheme}://{parsed.netloc}", "/api/state")
    try:
        first = requests.get(endpoint, timeout=REQUEST_TIMEOUT_SECONDS)
        first.raise_for_status()
        user_id = first.cookies.get(COOKIE_NAME)
        if not user_id:
            raise StateError(f"{endpoint} did not set a {COOKIE_NAME} cookie.")
        put = requests.put(
            endpoint,
            json=state,
            headers={"Cookie": f"{COOKIE_NAME}={user_id}"},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        put.raise_for_status()
    except requests.RequestException as exc:
        raise StateError(f"Could not seed state at {endpoint}; are the sites running? {exc}") from exc
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query["cookie"] = user_id
    final_url = urlunparse(parsed._replace(query=urlencode(query)))
    return {"source_url": site_url, "state_endpoint": endpoint, "user_id_cookie": user_id, "final_url": final_url}


def _install_desktop_env() -> None:
    """
    Register stand-in desktop_env modules so downloaded task files import our helpers.

    Returns:
        None. Any desktop_env name not provided here makes the task fail to import.
    """
    if "desktop_env" in sys.modules:
        return
    contents = {
        "desktop_env": {},
        "desktop_env.task_base": {"BaseTask": BaseTask},
        "desktop_env.controllers": {},
        "desktop_env.controllers.website": {
            "build_website_url": build_website_url,
            "prepare_stateful_website_urls": prepare_stateful_website_urls,
        },
        "desktop_env.evaluators": {},
        "desktop_env.evaluators.getters": {"get_state_with_cookie": get_state_with_cookie},
        "desktop_env.evaluators.getters.file": {"get_cloud_file": get_cloud_file},
        "desktop_env.evaluators.errors": {"EvaluationInfrastructureError": EvaluationInfrastructureError},
        "desktop_env.evaluators.model_client": {"generate_text": generate_text},
        "desktop_env.file_source": {"asset": asset, "resolve_local_source": resolve_local_source},
    }
    for name, attributes in contents.items():
        module = ModuleType(name)
        for attribute, value in attributes.items():
            setattr(module, attribute, value)
        sys.modules[name] = module
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(sys.modules[parent], child, module)
