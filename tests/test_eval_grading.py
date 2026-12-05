"""Grade synthetic final pages for each chosen OSWorld task, with all network requests answered locally."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from src.browser.session import BrowserSession
from src.eval.grading import combine_scores, grade
from src.eval.tasks import load_benchmark

# Friday 2026-12-04, so "next Monday" is 2026-12-07 and "5th next month" is Tue, Jan 05, 2027.
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=ZoneInfo("America/New_York"))
TASKS = {task.id[:8]: task for task in load_benchmark("osworld_v1", include_backups=True)}

DELTA_RESULTS = """
<div data-testid="flight-context-info-airport-codes"><span>SEA</span><span>NYC</span></div>
<div data-testid="flight-context-info-date">{date}</div>
<div role="tab" aria-selected="true" id="show-price-in-tabs-miles">Miles</div>
"""
RENTALCARS = (
    "https://www.rentalcars.com/search-results?locationName=Z%C3%BCrich&dropLocationName=Z%C3%BCrich"
    "&filterCriteria_carCategory=large&filterCriteria_sortBy={sort}"
    "&puDay={pickup}&puMonth=12&puYear=2026&doDay={dropoff}&doMonth=12&doYear=2026"
)
RYANAIR = (
    "https://www.ryanair.com/gb/en/trip/flights/select?originIata=DUB&destinationIata=VIE"
    "&tpAdults={adults}&tpTeens=0&tpChildren=0&tpStartDate=2027-01-10&isReturn=false"
)
MACYS = "https://www.macys.com/shop/mens-clothing/mens-shirts/Men_regular_size_t,Price_discount_range,Sleeve_length/L,{discount},Short%20Sleeve?id=20626"
FIFTY = "50_PERCENT_%20off%20%26%20more"
APPLE = "https://www.apple.com/iphone/compare/?modelList={models}"
STEAM_CART = "https://store.steampowered.com/cart/"
QATAR = "https://www.qatarairways.com/app/booking/flight-selection?fromStation=BOM&toStation={to}&departing={date}"
CARS = "https://www.cars.com/shopping/results/?list_price_max={price}&maximum_distance=50&zip=10001&fuel_slugs%5B%5D=electric"

# (task prefix, final URL, page HTML, extra pages by URL, expected score)
CASES = [
    ("6c4c23a1", "https://www.delta.com/flight-search/results", DELTA_RESULTS.format(date="Tue, Jan 05, 2027"), {}, 1),
    ("6c4c23a1", "https://www.delta.com/flight-search/results", DELTA_RESULTS.format(date="Wed, Jan 06, 2027"), {}, 0),
    ("82bc8d6a", QATAR.format(to="ARN", date="2026-12-07"), "<p>flights</p>", {}, 1),
    ("82bc8d6a", QATAR.format(to="ARN", date="2026-12-08"), "<p>flights</p>", {}, 0),
    ("82279c77", CARS.format(price=50000), "<p>cars</p>", {}, 1),
    ("82279c77", CARS.format(price=60000), "<p>cars</p>", {}, 0),
    ("9f3f70fc", "https://store.nba.com/women/nike/jerseys/", "<p>Jerseys from $60</p>", {}, 1),
    ("9f3f70fc", "https://store.nba.com/men/jerseys/", "<p>Men's Jerseys $50</p>", {}, 0),
    ("f79439ad", RYANAIR.format(adults=2), "<p>results</p>", {}, 1),
    ("f79439ad", RYANAIR.format(adults=1), "<p>results</p>", {}, 0),
    ("1704f00f", RENTALCARS.format(sort="PRICE", pickup=7, dropoff=11), "<p>cars</p>", {}, 1),
    ("1704f00f", RENTALCARS.format(sort="PRICE", pickup=14, dropoff=18), "<p>cars</p>", {}, 1),
    ("1704f00f", RENTALCARS.format(sort="RECOMMENDED", pickup=7, dropoff=11), "<p>cars</p>", {}, 0),
    ("7f52cab9", "https://www.google.com/search?q=drip+coffee+maker&tbm=shop", "<p>Black On sale $25 – $60</p>", {}, 1),
    ("7f52cab9", "https://www.google.com/search?q=drip+coffee+maker&tbm=shop", "<p>Black $25 – $60</p>", {}, 0),
    ("2888b4e6", MACYS.format(discount=FIFTY), "<p>shirts</p>", {}, 1),
    ("2888b4e6", MACYS.format(discount=FIFTY + "%7C30_PERCENT_%20off%20%26%20more"), "<p>shirts</p>", {}, 0),
    ("a96b564e", "https://discussions.flightaware.com/t/the-banter-thread/4412", "<p>topic</p>", {}, 1),
    ("a96b564e", "https://discussions.flightaware.com/c/flightaware/general/", "<p>category</p>", {}, 0),
    ("f5d96daf", APPLE.format(models="iphone-13-pro-max,iphone-15-pro-max,iphone-14-pro-max"), "<p>compare</p>", {}, 1),
    ("f5d96daf", APPLE.format(models="iphone-15-pro-max,iphone-14-pro-max"), "<p>compare</p>", {}, 0),
    (
        "121ba48f",
        "https://store.steampowered.com/app/570/",
        "<p>Dota 2</p>",
        {STEAM_CART: "The Dota 2 Official Soundtrack"},
        1,
    ),
    ("121ba48f", "https://store.steampowered.com/app/570/", "<p>Dota 2</p>", {STEAM_CART: "Your cart is empty"}, 0),
    ("368d9ba4", "https://www.accuweather.com/en/gb/manchester/m15-6/december-weather/329260", "<p>month</p>", {}, 1),
    ("368d9ba4", "https://www.accuweather.com/en/gb/manchester/m15-6/november-weather/329260", "<p>month</p>", {}, 0),
    ("b070486d", "https://www.drugs.com/sfx/tamiflu-side-effects.html", "<p>side effects</p>", {}, 1),
    ("b070486d", "https://www.drugs.com/tamiflu.html", "<p>overview</p>", {}, 0),
    ("a728a36e", "https://www.dmv.virginia.gov/licenses-ids/license/applying/eligibility", "<p>rules</p>", {}, 1),
    ("a728a36e", "https://www.dmv.virginia.gov/licenses-ids/license/applying", "<p>applying</p>", {}, 0),
]


@pytest.fixture
def session():
    browser_session = BrowserSession(headless=True)
    browser_session.start()
    yield browser_session
    browser_session.close()


def show(session: BrowserSession, url: str, html: str, extra_pages: dict[str, str]):
    """
    Answer every request locally and open url in the session's tab.

    Params:
        session: A started session.
        url: URL to navigate to.
        html: Body served for every request not in extra_pages.
        extra_pages: Bodies for specific URLs, such as a cart page a reader loads.

    Returns:
        The session's active page.
    """

    def fulfill(route):
        body = extra_pages.get(route.request.url, html)
        route.fulfill(status=200, content_type="text/html", body=f"<html><body>{body}</body></html>")

    session.context.route("**/*", fulfill)
    session.page.goto(url)
    return session.page


@pytest.mark.parametrize(("prefix", "url", "html", "extra_pages", "expected"), CASES)
def test_task_grader_scores_final_page(session, prefix, url, html, extra_pages, expected):
    page = show(session, url, html, extra_pages)
    result = grade(page, TASKS[prefix], now=NOW)
    assert result.score == expected, result.checks


def test_every_main_task_has_a_passing_and_a_failing_case():
    main_prefixes = {task.id[:8] for task in load_benchmark("osworld_v1")}
    outcomes = {}
    for prefix, *_, expected in CASES:
        outcomes.setdefault(prefix, set()).add(expected)
    assert main_prefixes <= set(outcomes)
    assert all(outcomes[prefix] == {0, 1} for prefix in main_prefixes)


def test_reader_failure_scores_zero_and_keeps_the_error(session):
    page = show(session, "https://store.steampowered.com/app/570/", "<p>Dota 2</p>", {})
    page.context.unroute("**/*")
    page.context.route("**/cart/", lambda route: route.abort())
    result = grade(page, TASKS["121ba48f"], now=NOW)
    assert result.score == 0
    assert result.checks[0]["error"].startswith("reader failed")


def test_scores_combine_like_osworld():
    assert combine_scores([1.0, 0.5], "and") == 0.75
    assert combine_scores([1.0, 0.0], "and") == 0.0
    assert combine_scores([0.0, 1.0], "or") == 1.0
    assert combine_scores([0.0, 0.25], "or") == 0.25
