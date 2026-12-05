# Evaluation results

Adaptive State Representations for Computer-Use Agents, 6.1850. Runs finished 2026-12-05.

## 1. Setup

**Model.** `gpt-6-astra`, reasoning effort medium, standard pricing ($10 per 1M input tokens, $1 per 1M cached input tokens, $50 per 1M output tokens). One model, prompt and harness for every condition; only the observation changes.

**Conditions.**

| Condition | What the agent receives each step | Tools for acting |
|---|---|---|
| `adaptive` | Our layer: full structure on the first view of a page, then only changed elements; crops of visual regions the structure does not describe; escalates to a full screenshot when needed | Element IDs, plus pixel coordinates |
| `full` | Full structure and a full screenshot every step | Element IDs, plus pixel coordinates |
| `ax_tree` | Full accessibility-tree structure every step, no images | Element IDs only |
| `screenshot` | A full screenshot every step, no structure | Pixel coordinates only |

The proposal's `dom` and combined conditions were not run, to save cost.

**Budgets per run.**

| Benchmark | Steps | Time | Spending cap |
|---|---|---|---|
| OSWorld 1.0 | 30 | 15 min | $15 |
| OSWorld 2.0 | 300 | 2 h | $150 |

A run that hits the spending cap is marked aborted and excluded from the metrics. No run hit it.

**Trials.** OSWorld 1.0: 3 trials of every task in every condition (96 runs). OSWorld 2.0: 1 trial (16 runs).

**Grading.** Each task's own OSWorld checker reads the final browser or site state right after the agent stops. The agent's claim of success is not used.
- A run where the agent declares the task blocked scores 0, even if the checker would give partial credit.
- OSWorld 2.0 tasks give partial credit between 0 and 1. **Success** means a score of 1. **Progress** means a score above 0.

**Other harness details.**
- If the agent calls `ask_user`, it gets an automatic reply telling it to proceed with its best judgment, and the run continues.
- Past 200k tokens, the history is compacted.
- The browser runs in Chromium through Playwright, in locale `en-US` and time zone `America/New_York`.

## 2. Tasks

### OSWorld 1.0 (live public websites)

All eight tasks are from the Chrome domain of OSWorld (Xie et al., 2024) at commit `98c0c70`. They run against the real, live sites.

| ID | Site | Instruction | What it exercises | How it is graded |
|---|---|---|---|---|
| `f79439ad` | Ryanair | Search for a one way flight from Dublin to Vienna on 10th next month for 2 adults. | Filling a multi-field search form: date picker, passenger counter, airport autocomplete | Values in the result URL's query: origin, destination, date, adults, one-way |
| `9f3f70fc` | NBA Store | Browse the list of women's Nike jerseys over $60. | Combining category, brand and price filters | URL and page content include the expected filters |
| `a96b564e` | FlightAware | In the FlightAware Discussions forum, open the topic with the most posts or replies in FlightAware > General. | Navigating a forum, comparing reply counts in a list | The active tab is the expected topic |
| `f5d96daf` | Apple | Compare iPhone 15 Pro Max with iPhone 14 Pro Max and iPhone 13 Pro Max. | Using a product comparison widget with three dropdowns | The comparison URL's model parameters |
| `121ba48f` | Steam | Find Dota 2 game and add all DLC to cart. | Search, product pages, adding several items to a cart | Steam cart contents |
| `368d9ba4` | AccuWeather | Find the Monthly forecast for Manchester, GB for this month. | Location search, the month view | The URL path for Manchester's monthly page and the current month |
| `b070486d` | Drugs.com | Show side effects of Tamiflu. | Search, then the right sub-page | The URL pattern of the side-effects page |
| `a728a36e` | Virginia DMV | Find the Driver License Eligibility Requirements. | Navigating a government site's menus | The URL pattern of the eligibility page |

**Not used: sites that block automation.** In pilots, six OSWorld 1.0 tasks failed because the site blocked automated browsers, so they were replaced with backups from the same domain:
- **Delta, Google Shopping, Macy's and Qatar Airways** returned 403 on their results pages.
- **cars.com and rentalcars** returned no results from location autocomplete.

### OSWorld 2.0 (local copies of realistic web apps)

These tasks come from OSWorld 2.0 (Yuan et al., 2026; `xlangai/osworld_v2_tasks` at `0a1aadad`). Each task's own setup and grading code runs unchanged. The web apps run locally in Docker, from `Task-Web/OSWorld-web` release `osworld-v2.1`.
- **Setup** seeds each app's state through its `/api/state` endpoint.
- **Grading** reads that state back after the run.

These are long tasks that combine information from several apps.

| ID | Apps | What the agent must do | What it exercises | How it is graded |
|---|---|---|---|---|
| `038` | TeamChat, MailHub, CloudCRM | As a sales operations agent, read the qualification rules pinned in TeamChat, then review every lead in the CRM. Update each lead's status according to the rules and evidence in MailHub emails, and convert the approved leads into accounts, contacts and opportunities. | Implicit rules spread across sources, very long horizon (hundreds of actions), reading email bodies | Partial credit: 70% for correct lead statuses, 30% for correct conversions |
| `073` | TeamChat, MailHub, ReviewSphere | As a workshop Area Chair, assign 3 reviewers to each of 6 papers. Follow the constraints in chat and in email confirmations: professor coverage, conflicts of interest, reviewer capacity. | Constraint satisfaction from several sources, reading email bodies | Partial credit for the assignment's validity under all constraints |
| `070` | TeamChat, AWS Console | A professor reports an AWS billing spike. Find the anomalous resources, fix them (terminate instances, delete volumes, revoke access keys) and post a summary in TeamChat. | Investigating a dense console UI, destructive actions with precision, a written report | Partial credit for the resources fixed, plus an LLM judge (gpt-4o) scoring the chat summary |
| `021` | TeamChat, Eventix | From a group chat, gather everyone's ticket needs, then book 6 tickets in 3 adjacent pairs, each within its budget. Pay with the card shown in an image. | Cross-source reasoning, reading a seat map, reading a card from an image | Partial credit per correct seat, weighted by how correctly the payment form was filled. Booking the wrong concert counts as a penalty. |

**Changes from the original benchmark** (also recorded in `src/eval/tasks/osworld_v2/manifest.json`):
- **`021`:** the original setup puts the card image on the desktop. Our agent has no file access, so the image opens as the first browser tab instead.
- **Desktop-only steps:** OSWorld's VM-only setup steps (launching Chrome, focusing windows) are no-ops, because our harness already does the equivalent.

**Not used.**
- **Most of OSWorld 2.0's 108 tasks** need desktop apps or OS file handling, so they were out of scope for a browser-only layer.
- **`100` (slide puzzle) and `052` (TravelHub hotel booking)** were dropped. Both sites run `disable-devtool`, which detects open developer tools. Playwright controls Chrome through the developer-tools protocol, so the detector fires on every run:
  - The puzzle marks the run as cheating, which scores 0. Our agent did solve it, in 28 drags for $0.83.
  - TravelHub redirects the browser to google.com, so the task can't be attempted.

  OSWorld's own harness drives a VM with mouse and keyboard input, so it doesn't trigger these detectors.

## 3. Results: OSWorld 1.0

Per condition, over 8 tasks × 3 trials, with every number a mean per run:

| Metric | adaptive | full | ax_tree | screenshot |
|---|---|---|---|---|
| Success rate | **24/24** | 23/24 | **24/24** | **24/24** |
| Progress rate | 100% | 96% | 100% | 100% |
| Cost | $0.86 | $1.10 | $3.26 | **$0.24** |
| Cost per successful task | $0.86 | $1.15 | $3.26 | **$0.24** |
| Input tokens | 340k | 470k | 823k | **98k** |
| Cached input tokens | 284k | 402k | 556k | 84k |
| Output tokens | 349 | 345 | 826 | 325 |
| Model calls | 9.4 | 9.2 | 9.4 | 10.2 |
| Actions taken | 6.8 | 6.4 | **6.0** | 8.1 |
| Screenshots sent | 7.3 | 9.3 | 0 | 10.2 |
| Crops sent | 4.0 | 0 | 0 | 0 |
| Full-structure sends | 6.2 | 9.3 | 9.8 | 0 |
| Changes-only sends | 3.2 | 0 | 0 | 0 |
| Agent's own requests for more detail | 1.6 | 1.9 | 2.4 | 1.1 |
| Size of representation sent | 2.5 MB | 2.9 MB | **0.5 MB** | 2.8 MB |
| Time to complete | **74 s** | 114 s (75 s on successes) | 78 s | 89 s |
| Model latency | 26 s | 27 s | 29 s | 23 s |
| Total cost (24 runs) | $20.69 | $26.44 | $78.20 | $5.67 |

Per task, as successes out of 3 and mean cost per run:

| Task | adaptive | full | ax_tree | screenshot |
|---|---|---|---|---|
| Ryanair flight search | 3/3, $1.67 | 3/3, $3.37 | 3/3, $6.54 | 3/3, $0.48 |
| NBA Store jerseys | 3/3, $1.85 | 2/3, $1.47 | 3/3, $7.05 | 3/3, $0.36 |
| FlightAware forum | 3/3, $1.17 | 3/3, $1.53 | 3/3, $1.52 | 3/3, $0.19 |
| Apple iPhone compare | 3/3, $0.66 | 3/3, $0.56 | 3/3, $6.65 | 3/3, $0.31 |
| Steam Dota 2 DLC | 3/3, $0.36 | 3/3, $0.42 | 3/3, $1.49 | 3/3, $0.15 |
| AccuWeather Manchester | 3/3, $0.51 | 3/3, $0.61 | 3/3, $1.58 | 3/3, $0.22 |
| Drugs.com Tamiflu | 3/3, $0.44 | 3/3, $0.58 | 3/3, $0.82 | 3/3, $0.11 |
| Virginia DMV | 3/3, $0.24 | 3/3, $0.28 | 3/3, $0.41 | 3/3, $0.08 |

The only failure was `full` on the NBA Store task in trial 3, which hit the 15-minute time limit.

Mean cost per run in each trial:

| Trial | adaptive | full | ax_tree | screenshot |
|---|---|---|---|---|
| 1 | $0.77 | $1.16 | $3.10 | $0.23 |
| 2 | $1.02 | $1.30 | $3.09 | $0.25 |
| 3 | $0.80 | $0.85 | $3.59 | $0.23 |

The ranking of conditions is the same in every trial. Adaptive is cheaper than `full` in all three, by 34%, 22% and 6%.

## 4. Results: OSWorld 2.0

Per task, from 1 trial:

| Task | Condition | Score | Ended as | Cost | Model calls | Time | Screenshots / crops | Full / changes-only structure |
|---|---|---|---|---|---|---|---|---|
| `038` CRM triage | adaptive | **0.88** | step limit | $70.03 | 300 | 26 min | 309 / 0 | 108 / 201 |
| | full | 0.86 | step limit | $72.89 | 300 | 29 min | 310 / 0 | 310 / 0 |
| | ax_tree | 0 (checker: 0.69) | blocked | $32.09 | 186 | 16 min | 0 / 0 | 188 / 0 |
| | screenshot | 0.78 | step limit | $38.71 | 300 | 27 min | 303 / 0 | 0 / 0 |
| `073` Reviewers | adaptive | **1.00** | completed | $11.42 | 64 | 6 min | 31 / 117 | 18 / 47 |
| | full | **1.00** | completed | $12.07 | 64 | 6 min | 65 / 0 | 65 / 0 |
| | ax_tree | 0 (checker: 0.03) | blocked | $0.97 | 19 | 1 min | 0 / 0 | 18 / 0 |
| | screenshot | **1.00** | completed | $5.56 | 80 | 5 min | 80 / 0 | 0 / 0 |
| `070` AWS billing | adaptive | 0.85 | completed | $9.73 | 59 | 5 min | 55 / 8 | 21 / 39 |
| | full | 0.85 | completed | $10.95 | 55 | 5 min | 56 / 0 | 56 / 0 |
| | ax_tree | **1.00** | completed | $9.14 | 53 | 4 min | 0 / 0 | 54 / 0 |
| | screenshot | 0.85 | completed | $5.63 | 81 | 6 min | 81 / 0 | 0 / 0 |
| `021` Tickets | adaptive | 0 | completed | $12.83 | 83 | 9 min | 80 / 16 | 18 / 66 |
| | full | 0 | completed | $10.32 | 59 | 7 min | 60 / 0 | 60 / 0 |
| | ax_tree | 0 | blocked | $0.61 | 14 | 1 min | 0 / 0 | 13 / 0 |
| | screenshot | 0 | blocked | $1.12 | 30 | 3 min | 30 / 0 | 0 / 0 |

Per condition, as means over the 4 tasks:

| Metric | adaptive | full | ax_tree | screenshot |
|---|---|---|---|---|
| Success rate (score = 1) | 1/4 | 1/4 | 1/4 | 1/4 |
| Progress rate (score > 0) | 3/4 | 3/4 | 1/4 | 3/4 |
| Mean score | **0.68** | 0.68 | 0.25 | 0.66 |
| Mean score, excluding `021` | **0.91** | 0.90 | 0.33 | 0.88 |
| Cost per run | $26.00 | $26.56 | $10.70 | $12.75 |
| Cost per successful task | $104 | $106 | $43 | $51 |
| Input tokens | 14.5M | 14.1M | 6.4M | 10.1M |
| Actions taken | 120 | 115 | 60 | 120 |
| Screenshots sent | 119 | 123 | 0 | 124 |
| Crops sent | 35 | 0 | 0 | 0 |
| Full-structure sends | 41 | 123 | 68 | 0 |
| Changes-only sends | 88 | 0 | 0 | 0 |
| Agent's own requests for more detail | 5.5 | 4.3 | 6.8 | 2.0 |
| Size of representation sent | 13.6 MB | 14.0 MB | 0.7 MB | 12.9 MB |
| Time per run | 11.6 min | 11.7 min | 5.4 min | 10.4 min |
| Total cost (4 runs) | $104.00 | $106.23 | $42.80 | $51.01 |

"Cost per successful task" counts the single success in each condition, so read it with care. Mean score is the more useful comparison here.

**Why runs failed.**
- **`038`:** every condition with images ran out of its 300 steps while still making progress, after about 290 actions. The `ax_tree` agent stopped early. It finished every lead it could judge, but declared itself blocked because MailHub's full email bodies weren't reachable through its element tools. The checker would have given it 0.69.
- **`073`:** `ax_tree` gave up after 1 minute, for the same reason: it couldn't open the email confirmations that list conflicts of interest. All three conditions with images solved it.
- **`070`:** only `ax_tree` earned full marks. The other three fixed the same resources, but their TeamChat summaries lost 0.15 with the gpt-4o judge.
- **`021`:** no condition scored. The grader requires concert `bruno-mars-dec30`.
  - **Wrong concert:** setup shifts every date to the current week. On the site, the show matching the chat's shifted date ("Sat Dec 12, 2026") is `bruno-mars-dec31`. Both agents that completed a booking (adaptive and `full`) followed the chat correctly, booked that show and scored 0. The pilot did the same. This is a flaw in the original task's date shifting, not an agent error.
  - **Card number:** adaptive also misread one digit of the card number from the image. `full` read it correctly.
  - **Stopped early:** `ax_tree` stopped because it can't read the card image. `screenshot` stopped because Eventix's seat panel extended past the right edge of the 1280 px viewport.

## 5. Findings

1. **Adaptive is cheaper than `full` with no loss of accuracy.**
   - On OSWorld 1.0 it cost 22% less ($0.86 vs $1.10), used 28% fewer input tokens and sent 21% fewer screenshots and 34% fewer full-structure observations. It succeeded every time, while `full` had one timeout.
   - On OSWorld 2.0 its mean score matched `full` (0.68 vs 0.68) at 2% less cost.
   - It replaced about two-thirds of full-structure sends with changes-only updates: 88 of 129 per OSWorld 2.0 run.

2. **Screenshot-only is the cheapest condition, and adaptive doesn't beat it.**
   - Screenshots cost 3.6× less than adaptive on OSWorld 1.0 and 2× less on OSWorld 2.0, with similar accuracy (0.66 vs 0.68 mean score on OSWorld 2.0).
   - On this model a 1280×720 screenshot costs fewer tokens than the structured text of a typical live page. So adding structure to every observation, as `full` and adaptive do, raises cost, and the savings from sending only changes don't offset it.

3. **The adaptive layer almost always sends a full screenshot anyway.**
   - 168 of 225 adaptive observations on OSWorld 1.0 and 470 of 518 on OSWorld 2.0 included a full screenshot.
   - In every one of those cases the logged reason includes `crop_budget_exceeded`. The layer found visual content the structure didn't describe, but there were more than 4 regions or they covered more than 50% of the screen, so it fell back to a full screenshot (`max_crops=4`, `max_crop_fraction=0.5` in `src/representation/observations.py`). Real pages are image-heavy enough that this happens almost every step.
   - Crops alone were sent on only 47 and 39 observations respectively. The ReviewSphere task (`073`) used them most: 117 crops against 31 screenshots, and it scored 1.00.
   - Tuning this budget is the most direct lever for cutting adaptive's cost.

4. **Structure alone isn't enough for long tasks.**
   - `ax_tree` matched the others on OSWorld 1.0, but at 3.8× adaptive's cost, because live pages produce very large trees.
   - On OSWorld 2.0 it declared three of four tasks blocked:
     - two because email bodies weren't exposed as readable or clickable elements
     - one because the payment card was only an image

     Its one success (`070`) was the best score of any condition there.
   - This supports the proposal's premise: structure is cheap and precise when it covers the content, but some content is only visual.

5. **Byte size and token cost diverge.** `ax_tree` sends the fewest bytes (0.5 MB per run) but costs the most on OSWorld 1.0. Text costs more tokens per byte than images do. The report should state representation size in tokens, or explain the difference.

6. **Reasoning tokens are close to zero** (96–2,077 in total per condition per sweep) despite medium reasoning effort, so the model is barely using hidden reasoning in this agent loop.

## 6. Caveats

- **Small samples.** There are 8 OSWorld 1.0 tasks with 3 trials each, and 4 OSWorld 2.0 tasks with 1 trial each. The proposal planned about 30 and about 10. No significance tests were run. OSWorld 1.0 is at ceiling (every condition succeeds), so it measures cost, not accuracy.
- **Live sites change between runs.** OSWorld 1.0 runs hit the real websites, whose content and layout can differ between trials.
- **Tool set changed after trial 1.** `drag_at` was added to adaptive and `full` after OSWorld 1.0 trial 1. No OSWorld 1.0 task needs dragging.
- **`021` can't be won as configured,** for the date-shifting reason above. It is kept, as decided, but distorts mean OSWorld 2.0 scores, so section 4 also reports them without it.
- **`038` hit the step limit** in three conditions. A larger step budget would likely change its scores and costs.
- **Grading-judge cost isn't included.** The cost of the gpt-4o judge for `070` isn't in the totals.
- **Analyses not done yet:**
  - The step-level analysis of the cheapest sufficient representation (proposal §3.1, third contribution).
  - The usefulness of the agent's own detail requests (proposal §4.5).

## 7. Spend

| Sweep | Runs | Cost |
|---|---|---|
| OSWorld 1.0 main (3 trials) | 96 | $131.00 |
| OSWorld 2.0 main | 16 (+4 dropped `052`) | $304.04 (+$1.17) |
| Smoke test, pilots, OSWorld 2.0 pilots | | ≈ $93 |
| **Total** | | **≈ $529** |

## 8. Reproducing

```bash
uv run eval fetch --benchmark osworld_v2          # gated tasks and assets into .cache/osworld_v2
docker compose -p osworld-web -f .cache/osworld_v2/osworld-web/docker-compose.eval.yml up -d --build
uv run eval run --sweep main --trials 3           # OSWorld 1.0
uv run eval run --sweep v2-main --benchmark osworld_v2 --trials 1
uv run eval report --sweep main                   # metrics.csv and summary.csv in runs/eval/<sweep>/
```

Raw data is in `runs/eval/main/` and `runs/eval/v2-main/`:
- `results.jsonl`: one row per run
- `metrics.csv`: per-run metrics
- `summary.csv`: per-condition summary
- `runs/`: full traces, including every observation sent

The OSWorld 2.0 `summary.csv` still includes the four dropped `052` runs. The tables above exclude them.
