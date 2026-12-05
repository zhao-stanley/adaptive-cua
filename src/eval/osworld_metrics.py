"""Scoring functions and relative-date rules copied from OSWorld for comparable grading.

Source: https://github.com/xlang-ai/OSWorld at commit 98c0c7082d428ab7c713446b7e740b9c502374d9,
files desktop_env/evaluators/metrics/{general,chrome,utils}.py and getters/misc.py (Apache-2.0).
The scoring logic is unchanged; logging was removed, and the relative-date resolver keeps only the
cases our tasks use and takes "now" as an argument instead of asking the VM for its clock.
Every metric returns a score from 0 to 1.
"""

import ast
import json
import re
from datetime import datetime, timedelta
from urllib.parse import ParseResult, parse_qs, urlparse, urlsplit, urlunparse

import tldextract

# Offline extractor: the bundled public-suffix snapshot, never a network fetch.
_EXTRACT = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)

# Scoring functions


def check_direct_json_object(result, rules: dict) -> float:
    """
    Compare a reader's dict against the expected values in a rule.

    Params:
        result: Dict produced by a reader, or JSON text of one.
        rules: Rule with "expected" values. With "expect_in_result", a list value passes if any
            item matches and a string value passes if it is a substring. With
            "ignore_list_order", list values are compared after sorting.

    Returns:
        1.0 if every expected key matches, otherwise 0.0.
    """
    if isinstance(result, str):
        try:
            try:
                result = json.loads(result.strip())
            except json.JSONDecodeError:
                result = ast.literal_eval(result.strip())
        except (ValueError, SyntaxError, RecursionError):
            return 0.0
    if not isinstance(result, dict):
        return 0.0
    expected = rules.get("expected", {})
    if any(value == "__EVALUATION_FAILED__" for value in expected.values()):
        return 0.0
    try:
        if not rules.get("expect_in_result", False):
            for key, expected_value in expected.items():
                if rules.get("ignore_list_order", False):
                    if sorted(expected_value) != sorted(result.get(key)):
                        return 0.0
                elif expected_value != result.get(key):
                    return 0.0
            return 1.0
        for key, expected_value in expected.items():
            actual = result.get(key)
            if isinstance(expected_value, list):
                found = False
                for candidate in expected_value:
                    if isinstance(actual, list) and candidate in actual:
                        found = True
                        break
                    if isinstance(actual, str) and candidate == actual:
                        found = True
                        break
                if not found:
                    return 0.0
            elif isinstance(expected_value, str):
                if expected_value not in actual:
                    return 0.0
            else:
                return 0.0
        return 1.0
    except Exception:
        # OSWorld treats any malformed comparison as a failed check.
        return 0.0


def check_url_and_content_include(result, rules: dict) -> float:
    """
    Check the active URL and page text for required and forbidden substrings.

    Params:
        result: Dict with "url" and "body" (the page's innerText).
        rules: url_must_include, body_must_include and body_must_exclude lists, plus optional
            url_hosts, url_query_equals and url_ignore_fragment structured URL rules.

    Returns:
        1.0 if every rule holds, otherwise 0.0.
    """
    if not isinstance(result, dict):
        return 0.0
    url = result.get("url", "") or ""
    body = result.get("body", "") or ""
    url_hosts = rules.get("url_hosts")
    url_query_equals = rules.get("url_query_equals", {})
    ignore_fragment = rules.get("url_ignore_fragment", False)
    if url_hosts is not None or url_query_equals or ignore_fragment:
        try:
            parts = urlsplit(url)
        except ValueError:
            return 0.0
        if url_hosts is not None and parts.hostname not in [host.lower() for host in url_hosts]:
            return 0.0
        query = parse_qs(parts.query, keep_blank_values=True)
        for param, values in url_query_equals.items():
            if query.get(param) != list(values):
                return 0.0
        if ignore_fragment:
            url = parts._replace(fragment="").geturl()
    if not all(part in url for part in rules.get("url_must_include", [])):
        return 0.0
    if not all(part in body for part in rules.get("body_must_include", [])):
        return 0.0
    if any(part in body for part in rules.get("body_must_exclude", [])):
        return 0.0
    return 1.0


def is_expected_active_tab(active_tab_info, rule: dict) -> float:
    """
    Check that the active tab shows the expected URL, ignoring "www." and the domain suffix.

    Params:
        active_tab_info: Dict with a "url" key, or the URL string itself.
        rule: {"type": "url", "url": expected URL}.

    Returns:
        1.0 if the normalized URLs are equal, otherwise 0.0.
    """
    if not active_tab_info:
        return 0.0
    if rule["type"] != "url":
        return 0.0
    if isinstance(active_tab_info, dict):
        actual_url = active_tab_info.get("url")
    else:
        actual_url = active_tab_info
    return 1.0 if compare_urls(rule["url"], actual_url) else 0.0


def is_expected_url_pattern_match(result, rules: dict) -> float:
    """
    Check that the active URL matches every expected regular expression.

    Params:
        result: The URL string, or a dict with a "url" key.
        rules: {"expected": [regex, ...]}.

    Returns:
        1.0 if every pattern is found in the URL, otherwise 0.0.
    """
    if not result:
        return 0.0
    if isinstance(result, str):
        url = result
    elif isinstance(result, dict) and "url" in result:
        url = result["url"]
    else:
        return 0.0
    for pattern in rules["expected"]:
        if not re.search(pattern, url):
            return 0.0
    return 1.0


def is_added_to_steam_cart(active_tab_info, rule: dict) -> float:
    """
    Check that the Steam cart page lists every expected item.

    Params:
        active_tab_info: Dict whose "content" is the cart page's HTML.
        rule: {"items": [item name, ...]}.

    Returns:
        1.0 if every item name appears in the page, otherwise 0.0.
    """
    content = active_tab_info["content"]
    for item in rule["items"]:
        if item not in content:
            return 0.0
    return 1.0


def compare_urls(url1: str | None, url2: str | None) -> bool:
    """
    Compare two URLs after normalizing scheme case, a lone "www." subdomain, the domain suffix and "/".

    Params:
        url1: First URL; a missing scheme is treated as http.
        url2: Second URL.

    Returns:
        True if the normalized URLs are equal (two None values are also equal).
    """
    if url1 is None or url2 is None:
        return url1 == url2
    return _normalize_url(url1) == _normalize_url(url2)


def _normalize_url(url: str) -> str:
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+\-.]*://", url):
        url = f"http://{url}"
    parsed = urlparse(url)
    extracted = _EXTRACT(parsed.netloc.lower())
    subdomain = "" if extracted.subdomain == "www" else extracted.subdomain
    netloc = f"{subdomain}.{extracted.domain}" if subdomain else extracted.domain
    path = parsed.path if parsed.path != "/" else ""
    normalized = ParseResult(parsed.scheme.lower(), netloc, path, parsed.params, parsed.query, parsed.fragment)
    return urlunparse(normalized)


# Relative dates

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MONTHS_FULL = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

SINGLE_DATES = {"tomorrow", "5th next month", "10th next month", "this month", "next Monday"}
DATE_RANGES = {
    ("next Monday split", "next Friday split"),
    ("week after next Monday split", "week after next Friday split"),
}


def format_date(template: str, day: datetime) -> str:
    """
    Fill OSWorld date placeholders such as {DoW}, {Month}, {Day0D} and {Year}.

    Params:
        template: Text containing placeholders; each placeholder is replaced once.
        day: The date to format.

    Returns:
        The template with placeholders filled in.
    """
    month_index = day.month - 1
    text = template.replace("{DoW}", _WEEKDAYS[day.weekday()], 1)
    text = text.replace("{Month}", _MONTHS[month_index], 1)
    text = text.replace("{DayD}", str(day.day), 1)
    text = text.replace("{Year}", str(day.year), 1)
    text = text.replace("{Month0D}", f"{day.month:02d}", 1)
    text = text.replace("{month}", _MONTHS_FULL[month_index].lower(), 1)
    text = text.replace("{MonthFull}", _MONTHS_FULL[month_index], 1)
    text = text.replace("{Day0D}", f"{day.day:02d}", 1)
    text = text.replace("{MonthD}", str(day.month), 1)
    return text


def is_supported_relative_time(relative_time: dict) -> bool:
    """
    Check whether resolve_relative_time can handle a rule's relativeTime spec.

    Params:
        relative_time: The rule's {"from": ..., "to": ...} dict.

    Returns:
        True for the single dates and date ranges our tasks use.
    """
    if "to" not in relative_time:
        return relative_time["from"] in SINGLE_DATES
    return (relative_time["from"], relative_time["to"]) in DATE_RANGES


def resolve_relative_time(rules: dict, now: datetime) -> dict:
    """
    Turn a rule_relativeTime rule into a plain rule with concrete dates.

    Params:
        rules: The rule's "rules" dict, with relativeTime, expected and optional timezone.
            It is not modified.
        now: Current time in the rule's timezone.

    Returns:
        A new rules dict whose expected date fields hold formatted dates.
    """
    relative_time = rules["relativeTime"]
    if not is_supported_relative_time(relative_time):
        raise ValueError(f"Unsupported relative time: {relative_time}")
    expected = dict(rules["expected"])
    if "to" not in relative_time:
        day = _single_date(relative_time["from"], now)
        if isinstance(expected["time"], list):
            expected["time"] = [format_date(template, day) for template in expected["time"]]
        else:
            expected["time"] = format_date(expected["time"], day)
    else:
        # Both supported ranges are a Monday-to-Friday week split into separate day, month and year fields.
        days_to_monday = 7 - now.weekday()
        if relative_time["from"].startswith("week after"):
            days_to_monday += 7
        pickup = now + timedelta(days=days_to_monday)
        dropoff = pickup + timedelta(days=4)
        for prefix, day in (("pu", pickup), ("do", dropoff)):
            for part in ("Day", "Month", "Year"):
                key = prefix + part
                expected[key] = format_date(expected[key], day)
    return {**rules, "expected": expected}


def _single_date(name: str, now: datetime) -> datetime:
    if name == "tomorrow":
        return now + timedelta(days=1)
    if name == "this month":
        return now
    if name == "next Monday":
        return now + timedelta(days=7 - now.weekday())
    day_of_month = 5 if name == "5th next month" else 10
    year = now.year + 1 if now.month == 12 else now.year
    month = 1 if now.month == 12 else now.month + 1
    return datetime(year, month, day_of_month, tzinfo=now.tzinfo)
