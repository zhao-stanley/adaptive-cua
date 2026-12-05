# Adaptive State Representations for Computer-Use Agents

We build a representation layer that sits between a browser and a computer-use agent. At each step, the CUA decides how much page state to send to the model in a few different forms: only the changes, the full element structure (DOM, accessibility tree), cropped images, or a full screenshot.

## Setup

```bash
uv sync
uv run playwright install chromium
uv run pytest
```

## Quickstart

Start the demo site (a fictional medication prior-authorization form) in one terminal:

```bash
uv run serve src/eval/demo/index.html
```

Start the agent in another:

```bash
uv run adaptive-cua              # add --headless to hide the browser window, --mode to pick a baseline
```

Example task prompt: 

> Go to http://127.0.0.1:8000. Submit the demo medication prior authorization for Alex Morgan using the fictional chart. Review the details, submit, and report the confirmation ID and status.

## How it works

### Agent loop

Each task runs in an isolated 1280×720 browser context. The agent uses the OpenAI Responses API and repeats the following until it stops:

1. Send the model the latest observation.
2. The model calls exactly one tool.
3. Run the tool and capture a new observation.

The loop ends when the model calls `finish` (`completed` or `blocked`), calls `ask_user`, or replies with text only. Completion is the model's own judgment, not an independent check.

### Tools

Browser tools: `observe`, `list_tabs`, `navigate`, `back`, `click`, `type_text`, `select_option`, `press_key`, `scroll`, `click_at`, `drag`, `new_tab`, `switch_tab`, `close_tab`. The screenshot baseline also has `type_keys` (type at the keyboard focus) and `drag_at` (drag between coordinates). `select_option` matches an option's value, then its visible label.

Agent tools:

- `fill_form`: up to five `type_text`/`select_option` operations in one call. Each field is verified, and the batch stops on any uncertainty.
- `request_observation`: ask for more detail (`full`, `crops`, or `screenshot`).
- `inspect_region`: zoomed crop of a viewport region (`x`, `y`, `width`, `height`, `zoom` 1–4).
- `ask_user`, `finish`: hand control back to the user.

Actions must reference the latest observation version. Element IDs are stable within a document and expire on navigation. Actions are rejected if the target is hidden, covered, disabled, offscreen, or moved. Failed or uncertain actions are never retried automatically; they return a fresh observation instead.

Element actions cover the main document and open shadow DOM. Iframe contents require coordinate actions (`click_at`).

### Representation

Each step starts from one browser snapshot: URL, title, tabs, visible elements (role, name, value, state, text, bounds), and a screenshot. `src/representation/` turns it into the observation the model sees:

- **Structure** (`structure.py`): visible elements keyed by ID, with empty wrappers and default fields removed. Each later step sends a delta of `added`, `updated`, and `removed` elements against a `base_version`.
- **Visuals** (`visual.py`): pixels the DOM does not explain (canvas, iframe, video, unlabeled icons, drawn regions) are sent as cropped images. Crops carry bounds so the model can map them to click coordinates. Unchanged crops are not resent. If there are more than four crops or they cover over half the viewport, a full screenshot is sent instead.
- **Assembly** (`observations.py`): combines structure and visuals into one JSON text block plus 0–4 images. The `level` field says what was sent (`structure`, `changes`, `crops`, or `screenshot`), and `reasons` says why.

### Observation modes

`--mode` (or `AgentConfig.observation_mode`) sets what the model observes. The four fixed baselines from the report's §4.1 are built in `src/representation/baselines.py` from the same browser snapshot as the adaptive layer. They send their full representation every step, with no deltas, filtering, or escalation.

| Mode         | Each observation                                                                 | Targeting               |
| ------------ | -------------------------------------------------------------------------------- | ----------------------- |
| `adaptive`   | The representation layer (default)                                               | Element IDs, coordinates |
| `full`       | Compact visible structure plus a screenshot every step                           | Element IDs, coordinates |
| `screenshot` | Viewport screenshot only                                                         | Coordinates only        |
| `ax_tree`    | Accessibility tree as an indented outline, `[ref=ID]` on targetable nodes        | Element IDs only        |
| `dom`        | DOM serialized as HTML, `data-ref` on targetable elements                        | Element IDs only        |
| `combined`   | DOM, accessibility tree, and screenshot                                          | Element IDs, coordinates |

All modes share a JSON header with the URL, title, tabs, viewport, and warnings. Each mode gets only the tools its observations support. `request_observation` and `inspect_region` are offered only in `adaptive` and `full`. Baselines have their own system prompt describing their observations; `adaptive` and `full` keep the original prompt.

Light cleanup in the raw forms:

- DOM: removes scripts, styles, comments, and pseudo-elements; truncates attribute values over 200 characters; shows live `value`, `checked`, and `selected`; never includes password values. Hidden and offscreen content stays.
- Accessibility tree: flattens ignored nodes and unnamed `generic` wrappers; drops `InlineTextBox` and `StaticText` that repeats its parent's name.

Snapshots from any run can be re-rendered in every mode offline with `create_observations(mode).prepare(snapshot)`.

### Policy

`src/policy/adaptive.py` chooses the detail level with deterministic rules and no extra model calls. It starts with the cheapest option and escalates on these signals:

| Situation                                                 | Observation                   |
| --------------------------------------------------------- | ----------------------------- |
| First step, follow-up, navigation, tab or viewport change | Full structure                |
| Every `full_refresh_interval` deltas                      | Full structure                |
| Routine action on the same page                           | Delta                         |
| Action error, or an action with no visible effect         | Full structure                |
| Two errors, or the same action twice with no effect       | Full structure and screenshot |
| Model requests more detail                                | The requested level           |

Focusing a field, typing a value it already holds, and key presses are not counted as no-effect failures. These are heuristics, not a semantic check: backgrounds and animations can trigger unneeded crops, and subtle visual content can be missed.

### Memory

History keeps tool calls, results, and reasoning. When the last reported context size reaches `compact_after_tokens`, the agent compacts it with   between tool calls. It then supplies a fresh full structure and only the images currently needed, and resets delta and image references. Compaction calls count toward the task's spending cap (`max_cost_usd`, priced in `src/agent/pricing.py`).

Memory lasts only for the current session and does not persist across different task runs.

## Logs and metrics

Each task writes a folder `runs/<timestamp>-<id>/` and logs to `runs/runs.sqlite3`.

| Artifact            | Contents                                                                   |
| ------------------- | -------------------------------------------------------------------------- |
| `events.jsonl`      | Every event: messages, tool calls and results, usage, timing, observations |
| `observation-N.png` | Full screenshot captured at step N                                         |
| `sent-N-K.png`      | Crops or screenshots actually sent to the model                            |
| `snapshot-N.json.gz` | Complete browser state at step N, for offline replay (see below)          |
| `runs` table        | Run ID, timestamps, model, observation mode, status, total tokens          |
| `events` table      | Ordered events with kind, call ID, observation version, JSON payload       |

Key events:

- `response`: token usage and latency per model call.
- `observation_sent`: what the model received.
- `tool_result`, `batch_action`: action outcomes.

Each snapshot holds every captured element, including hidden ones and geometry, plus the raw accessibility tree and raw DOM snapshot. Password input values are blanked. Load saved states to rebuild any representation without a browser:

```python
from src.ops.snapshots import load_run
from src.representation.observations import AdaptiveObservations

layer = AdaptiveObservations()
for snapshot in load_run("runs/<run-folder>"):
    print(layer.prepare(snapshot).data["level"])
```

Inspect runs with:

```bash
uv run python -m src.ops                  # list runs
uv run python -m src.ops --run RUN_ID     # events for one run
```

## Evaluation

`src/eval/` runs benchmark tasks under each observation condition and grades the final browser state independently of the agent's own `finish` claim.

- **Tasks:** `src/eval/tasks/osworld_v1/` holds 8 OSWorld 1.0 Chrome tasks plus 7 backups; the backups are mostly sites that blocked automation in the pilots (see `pilot_notes` in the manifest), copied unmodified from OSWorld commit `98c0c70` (Apache-2.0). All of them use live websites. `src/eval/tasks/local/` holds the demo as a smoke test.
- **Grading:** OSWorld's metric functions, copied in `osworld_metrics.py`, applied to our own readers of the live page. Declaring a task blocked scores 0, as with OSWorld's `FAIL` action. Eval runs have no user, so `ask_user` gets a fixed answer telling the agent to proceed with its best judgment, and the task continues within the same budget.
- **Budgets:** set per benchmark in each `manifest.json`. OSWorld 1.0 runs get 30 steps and 15 minutes. A $15 spending cap per run only guards against runaway runs: a run that hits it ends with status `over_budget`, is marked `aborted`, and is left out of the scores (the report counts these per condition) and not retried.

```bash
uv run eval run --sweep smoke --benchmark local --conditions adaptive
uv run eval run --sweep pilot --conditions ax_tree --tasks 6c4c23a1 f79439ad
uv run eval run --sweep main --trials 3      # 8 tasks x adaptive, full, ax_tree, screenshot
uv run eval report --sweep main
```

### OSWorld 2.0

`src/eval/tasks/osworld_v2/manifest.json` pins four browser-only OSWorld 2.0 tasks (release `osworld-v2.1`): `038` CloudCRM lead triage from TeamChat and MailHub rules, `073` reviewer assignment across TeamChat, MailHub and ReviewSphere, `070` AWS billing anomaly (its chat summary is graded by an LLM judge), and `021` Eventix ticket booking (the card image opens as a browser tab). The manifest's `adaptations` and `dropped` notes record every deviation from OSWorld. The task files and assets are gated on Hugging Face, so they are downloaded into `.cache/osworld_v2/` (git-ignored) and never committed. Each task's own `setup()` and `evaluate()` run unchanged; `src/eval/osworld_v2.py` supplies stand-ins for the few OSWorld helpers they call, backed by our browser and the sites' `/api/state` endpoint. Graders give partial credit (038 and 073), and only a score of 1 counts as a success. Runs get 300 steps, 2 hours and a $150 spending cap.

```bash
uv run hf auth login                       # token with access to the gated OSWorld 2.0 datasets
uv run eval fetch --benchmark osworld_v2   # task files, assets and the five OSWorld-web sites
docker compose -p osworld-web -f .cache/osworld_v2/osworld-web/docker-compose.eval.yml up -d --build
uv run eval run --sweep v2 --benchmark osworld_v2
```

The sites are served at `http://<site>.localhost`. Set `WEBSITE_HOST_SUFFIX` if they run elsewhere. If a site is down, setup or grading raises, and the run is recorded as crashed and retried rather than scored 0.

Results go to `runs/eval/<sweep>/results.jsonl`, with traces under `runs/eval/<sweep>/runs/`. Rerunning the same command resumes a sweep and retries crashed runs. `report` writes `metrics.csv` (one row per run) and `summary.csv` (one row per condition), and prints a per-task comparison.
