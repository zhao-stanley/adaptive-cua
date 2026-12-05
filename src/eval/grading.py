"""Grade a finished run by reading the live browser, independent of the agent's own claim.

Readers re-implement OSWorld's getters against our Playwright page instead of Chrome inside a VM.
The page is read where it is: unlike some OSWorld getters, no reader reloads the active tab, so the
agent's final state cannot change during grading. Scores are combined the way OSWorld does: with
"and", any failed check scores 0 and otherwise the mean is used; with "or", any passed check scores
1 and otherwise the best score is used.
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from zoneinfo import ZoneInfo

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from src.eval import osworld_metrics, osworld_v2
from src.eval.tasks import Check, Task

PAGE_LOAD_TIMEOUT_MS = 30_000
MAX_RECORDED_TEXT = 300

METRICS = {
    "check_direct_json_object": osworld_metrics.check_direct_json_object,
    "check_url_and_content_include": osworld_metrics.check_url_and_content_include,
    "is_added_to_steam_cart": osworld_metrics.is_added_to_steam_cart,
    "is_expected_active_tab": osworld_metrics.is_expected_active_tab,
    "is_expected_url_pattern_match": osworld_metrics.is_expected_url_pattern_match,
}


@dataclass(frozen=True)
class GradeResult:
    score: float
    checks: tuple[dict, ...]


def grade(page: Page, task: Task, *, workdir: Path | None = None, now: datetime | None = None) -> GradeResult:
    """
    Score the browser's current state against every check of a task.

    Params:
        page: The active tab when the agent stopped.
        task: The task being graded.
        workdir: The run's scratch folder from task_environment; OSWorld 2.0 checks read site cookies there.
        now: Timezone-aware current time for relative dates; defaults to the real clock.

    Returns:
        The combined score from 0 to 1 and a record of each check.
    """
    now = now or datetime.now(ZoneInfo(task.timezone))
    records = []
    for check in task.checks:
        records.append(_run_check(page, check, task.timezone, now, workdir))
    scores = [record["score"] for record in records]
    return GradeResult(combine_scores(scores, task.conjunction), tuple(records))


def combine_scores(scores: list[float], conjunction: str) -> float:
    """
    Combine per-check scores the way OSWorld does.

    Params:
        scores: One score per check, each from 0 to 1.
        conjunction: "and" or "or".

    Returns:
        For "and", 0 if any check scored 0, else the mean. For "or", 1 if any check scored 1,
        else the maximum.
    """
    if conjunction == "and":
        if any(score == 0 for score in scores):
            return 0.0
        return sum(scores) / len(scores)
    if any(score == 1 for score in scores):
        return 1.0
    return max(scores)


def _run_check(page: Page, check: Check, default_timezone: str, now: datetime, workdir: Path | None) -> dict:
    """
    Read page state for one check and score it, recording any failure as a score of 0.

    Params:
        page: The active tab.
        check: The check to run.
        default_timezone: Timezone for relative dates when the rule names none.
        now: Timezone-aware current time.
        workdir: The run's scratch folder, used by OSWorld 2.0 checks.

    Returns:
        A record with the metric, reader type, score, a short form of the value read, and any error.
    """
    record = {"metric": check.metric, "reader": check.reader["type"], "score": 0.0, "value": None, "error": None}
    # An OSWorld 2.0 task's own evaluate() reads site state and returns the score itself. Its
    # StateError (a site is down) is not caught, so the run counts as crashed and is retried.
    if check.reader["type"] == "osworld_v2_task":
        value = osworld_v2.evaluate_task(check.reader["task"], workdir)
        record["value"] = value
        record["score"] = float(value)
        return record
    try:
        value = READERS[check.reader["type"]](page, check.reader)
    except PlaywrightError as exc:
        record["error"] = f"reader failed: {exc}"
        return record
    record["value"] = _short(value)
    metric = METRICS[check.metric]
    try:
        if check.expected is None:
            score = metric(value)
        else:
            score = metric(value, _expected_rules(check.expected, default_timezone, now))
    except Exception as exc:
        # OSWorld scores a crashing metric as a failed check; keep the reason for review.
        record["error"] = f"metric failed: {type(exc).__name__}: {exc}"
        return record
    record["score"] = float(score)
    return record


def _expected_rules(expected: dict, default_timezone: str, now: datetime) -> dict:
    """
    Turn an expected spec into concrete rules, resolving relative dates in the rule's timezone.

    Params:
        expected: {"type": "rule" or "rule_relativeTime", "rules": {...}}.
        default_timezone: Timezone used when the rules name none.
        now: Timezone-aware current time.

    Returns:
        The rules dict to pass to the metric.
    """
    rules = expected["rules"]
    if expected["type"] == "rule":
        return rules
    timezone = ZoneInfo(rules.get("timezone") or default_timezone)
    return osworld_metrics.resolve_relative_time(rules, now.astimezone(timezone))


def _short(value):
    """
    Shorten long page text in a reader value so result rows stay small.

    Params:
        value: A reader's return value.

    Returns:
        The value with long strings, including dict values, cut to MAX_RECORDED_TEXT characters.
    """
    if isinstance(value, str):
        return value[:MAX_RECORDED_TEXT]
    if isinstance(value, dict):
        return {key: _short(item) for key, item in value.items()}
    return value


# Readers


def read_url(page: Page, config: dict) -> str:
    """
    Read the active tab's URL (OSWorld: active_url_from_accessTree).

    Params:
        page: The active tab.
        config: Reader config; unused.

    Returns:
        The full URL.
    """
    return page.url


def read_tab_info(page: Page, config: dict) -> dict:
    """
    Read the active tab's title, URL and HTML (OSWorld: active_tab_info).

    Params:
        page: The active tab.
        config: Reader config; unused.

    Returns:
        {"title", "url", "content"}.
    """
    return {"title": page.title(), "url": page.url, "content": page.content()}


def read_url_and_body_text(page: Page, config: dict) -> dict:
    """
    Read the active tab's URL and visible text (OSWorld: active_tab_url_and_body_text).

    Params:
        page: The active tab.
        config: Reader config; unused.

    Returns:
        {"url", "body"} where body is document.body.innerText.
    """
    body = page.evaluate("document.body ? document.body.innerText : ''") or ""
    return {"url": page.url, "body": body}


def read_url_query(page: Page, config: dict) -> dict:
    """
    Read chosen query parameters of the active URL (OSWorld: active_tab_url_parse).

    Params:
        page: The active tab.
        config: parse_keys, plus optional replace {old: new} key renames and split_list.

    Returns:
        Each parse key mapped to its first value, or "" when absent; lists when split_list is set.
    """
    query = parse_qs(urlparse(page.url).query)
    values = {key: query.get(key, [""])[0] for key in config["parse_keys"]}
    for old_key, new_key in config.get("replace", {}).items():
        values[new_key] = values.pop(old_key)
    if config.get("split_list", False):
        values = {key: value.split(",") for key, value in values.items()}
    return values


def read_url_dash_part(page: Page, config: dict) -> dict | str | None:
    """
    Read one "/"-separated segment of the active URL (OSWorld: url_dashPart).

    Params:
        page: The active tab.
        config: partIndex (may be negative), returnType "string" or "json", key for json,
            and optional needDeleteId to drop a query string from the segment.

    Returns:
        The segment, or {key: segment} for json; None if the index is out of range.
    """
    parts = page.url.split("/")
    index = int(config["partIndex"])
    if index >= len(parts):
        return None
    segment = parts[index]
    if config.get("needDeleteId", False):
        segment = segment.split("?")[0]
    if config["returnType"] == "json":
        return {config["key"]: segment}
    return segment


def read_macys_path(page: Page, config: dict) -> dict:
    """
    Read Macy's category and facet filters from the URL path (OSWorld: url_path_parse).

    Params:
        page: The active tab.
        config: parse_keys naming the facet keys to report.

    Returns:
        mens_clothing, shirts and short_sleeve flags (True or None) plus each requested facet.
        Price_discount_range reports whether exactly the 50%-or-more discount is selected.
    """
    path = unquote(urlparse(page.url).path)
    parts = path.strip("/").split("/")
    lower_parts = [part.lower() for part in parts]
    lower_path = "/".join(lower_parts)
    is_mens = (
        "mens-clothing" in lower_path
        or "men's" in lower_path
        or "men-" in lower_path
        or ("mens" in lower_parts and "clothing" in lower_parts)
        or "men" in lower_parts
    )
    shirts = "shirts" in lower_parts or "shirts" in lower_path
    short_sleeve = "short-sleeve" in lower_path or "short sleeve" in lower_path
    facets = {}
    # Facets appear as a "key1,key2" segment followed by a "value1,value2" segment.
    for keys_part, values_part in zip(parts, parts[1:], strict=False):
        if "," not in keys_part or "," not in values_part:
            continue
        keys = [key.strip() for key in keys_part.split(",")]
        values = [value.strip() for value in values_part.split(",")]
        for key, value in zip(keys, values, strict=False):
            if key == "Price_discount_range":
                facets[key] = [item.strip() for item in value.split("|")] if value else None
            else:
                facets[key] = value or None
            if key == "Product_department" and value in {"shirts", "Shirts", "Shirt"}:
                shirts = True
            if key == "Sleeve_length" and value in {"short-sleeve", "Short Sleeve"}:
                short_sleeve = True
        break
    facets.setdefault("Men_regular_size_t", None)
    facets.setdefault("Price_discount_range", None)
    result = {
        "mens_clothing": True if is_mens else None,
        "shirts": True if shirts else None,
        "short_sleeve": True if short_sleeve else None,
    }
    for key in config["parse_keys"]:
        if key not in facets:
            continue
        if key != "Price_discount_range":
            result[key] = facets[key]
            continue
        discounts = facets[key] or []
        only_fifty = (
            "50_PERCENT_ off & more" in discounts
            and "30_PERCENT_ off & more" not in discounts
            and "20_PERCENT_ off & more" not in discounts
        )
        result[key] = "50_PERCENT_ off & more" if only_fifty else "not_50_PERCENT_ off & more"
    return result


def read_xpath_text(page: Page, config: dict) -> dict:
    """
    Read the trimmed text of the first element matching each XPath (OSWorld: active_tab_html_parse).

    Params:
        page: The active tab.
        config: xpathObject mapping each XPath to the result key it fills.

    Returns:
        Each key mapped to the element's text, or "" when nothing matches.
    """
    values = {}
    for xpath, key in config["xpathObject"].items():
        elements = page.locator(f"xpath={xpath}")
        if elements.count() == 0:
            values[key] = ""
            continue
        text = elements.first.text_content() or ""
        values[key] = text.strip()
    return values


def read_other_page(page: Page, config: dict) -> dict:
    """
    Load a fixed URL in a new tab of the same browser and read it (OSWorld: page_info).

    Params:
        page: The active tab; its browser context supplies cookies and the new tab.
        config: url to load.

    Returns:
        {"title", "url", "content"} of the loaded page.
    """
    other = page.context.new_page()
    try:
        other.goto(config["url"], wait_until="load", timeout=PAGE_LOAD_TIMEOUT_MS)
        return {"title": other.title(), "url": other.url, "content": other.content()}
    finally:
        other.close()


READERS = {
    "active_tab_html_parse": read_xpath_text,
    "active_tab_info": read_tab_info,
    "active_tab_url_and_body_text": read_url_and_body_text,
    "active_tab_url_parse": read_url_query,
    "active_url_from_accessTree": read_url,
    "page_info": read_other_page,
    "url_dashPart": read_url_dash_part,
    "url_path_parse": read_macys_path,
}
