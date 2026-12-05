"""Saved snapshots must reload losslessly so representations can be replayed offline."""

import gzip
import json

import pytest

from src.browser.session import BrowserSession
from src.ops.snapshots import load_run, load_snapshot
from src.ops.trace import RunTrace
from src.representation.observations import AdaptiveObservations


@pytest.fixture
def browser():
    session = BrowserSession(headless=True)
    session.start()
    yield session
    session.close()


PAGE = """
    <h1>Sign in</h1><button style="position:absolute;top:3000px">Offscreen</button>
    <label>User<input id="user"></label>
    <label>Password<input id="pw" type="password"></label>
    <button aria-label="Settings"><svg width="20" height="20"><circle cx="10" cy="10" r="8"/></svg></button>
    <canvas id="c" width="200" height="100"></canvas>
    <script>
      const g = document.querySelector('#c').getContext('2d');
      for (let i = 0; i < 20; i++) {
        g.fillStyle = `hsl(${i * 18},80%,50%)`; g.fillRect(i * 10, 100 - i * 5, 8, i * 5);
      }
    </script>
"""


def test_trace_snapshots_reload_and_replay_identically(browser, tmp_path):
    browser.page.set_content(PAGE)
    browser.page.fill("#user", "alex")
    browser.page.fill("#pw", "hunter2-secret")
    tools = browser.tools
    first = tools.observe()
    browser.page.click("#user")
    second = tools.observe()

    trace = RunTrace(tmp_path)
    live = AdaptiveObservations()
    live_data = []
    for snapshot in (first, second):
        prepared = live.prepare(snapshot)
        live_data.append((prepared.data, prepared.images))
        trace.observation(snapshot, prepared)
    trace.close()

    loaded = load_run(trace.path)
    assert len(loaded) == 2
    for original, restored in zip((first, second), loaded, strict=True):
        assert restored.elements == original.elements  # includes hidden elements and geometry fields
        assert any(e.name == "Offscreen" and not e.visible for e in restored.elements)
        assert restored.accessibility_tree == original.accessibility_tree
        assert restored.screenshot == original.screenshot
        assert restored.dom_snapshot["documents"] and restored.dom_snapshot["strings"]

    # Replaying the saved states through a fresh layer reproduces what the model was sent.
    replay = AdaptiveObservations()
    for restored, (data, images) in zip(loaded, live_data, strict=True):
        prepared = replay.prepare(restored)
        assert prepared.data == data
        assert prepared.images == images

    # Password values are absent from every saved file; other input values are kept.
    for path in trace.path.glob("snapshot-*.json.gz"):
        text = gzip.open(path, "rt").read()
        assert "hunter2-secret" not in text
        assert "alex" in text
    events = [json.loads(line) for line in (trace.path / "events.jsonl").read_text().splitlines()]
    observed = [event for event in events if event["event"] == "observation"]
    assert [event["snapshot"] for event in observed] == ["snapshot-0001.json.gz", "snapshot-0002.json.gz"]
    assert load_snapshot(trace.path / observed[0]["snapshot"]) == loaded[0]


def test_unknown_snapshot_format_is_rejected(tmp_path):
    path = tmp_path / "snapshot-0001.json.gz"
    with gzip.open(path, "wt") as stream:
        json.dump({"format": 99}, stream)
    with pytest.raises(ValueError, match="Unsupported snapshot format"):
        load_snapshot(path)
