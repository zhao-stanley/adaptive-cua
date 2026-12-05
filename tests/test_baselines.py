"""Fixed-representation baselines: rendering, per-mode tools and prompts, and end-to-end agent runs."""

import json
import re

import pytest

from src.agent.config import OBSERVATION_MODES, AgentConfig, ConfigurationError
from src.agent.loop import Agent
from src.agent.model import INSTRUCTIONS, instructions_for
from src.agent.tools import TOOL_SCHEMAS, parse_arguments, schemas_for
from src.browser.session import BrowserSession
from src.representation.baselines import FixedObservations, create_observations, element_refs
from src.representation.observations import AdaptiveObservations

FORM = """
    <h1>Refill request</h1>
    <div style="display:none">Hidden internal note</div>
    <script>window.secretConfig = "do-not-render";</script>
    <style>h1 { color: navy }</style>
    <form onsubmit="event.preventDefault(); document.querySelector('#status').textContent = 'Request sent'">
      <label>Patient<input id="patient"></label>
      <label>PIN<input id="pin" type="password"></label>
      <label>Pharmacy<select id="pharmacy">
        <option value="p-north">North Street</option><option value="p-south">South Street</option>
      </select></label>
      <label><input id="urgent" type="checkbox">Urgent</label>
      <button>Send request</button>
    </form>
    <p id="status" role="status"></p>
    <div id="far" style="position:absolute; top:4000px">Far below</div>
"""


@pytest.fixture
def browser():
    session = BrowserSession(headless=True)
    session.start()
    yield session
    session.close()


def test_mode_list_and_config_validation():
    assert set(OBSERVATION_MODES) == {"adaptive", "full", "screenshot", "ax_tree", "dom", "combined"}
    for mode in OBSERVATION_MODES:
        AgentConfig(observation_mode=mode)
    with pytest.raises(ConfigurationError):
        AgentConfig(observation_mode="pixels")
    assert isinstance(create_observations("adaptive"), AdaptiveObservations)
    assert isinstance(create_observations("full"), AdaptiveObservations)
    assert isinstance(create_observations("dom"), FixedObservations)


def test_each_mode_offers_only_tools_its_observations_support():
    names = {mode: {schema["name"] for schema in schemas_for(mode)} for mode in OBSERVATION_MODES}
    # The adaptive tool set is unchanged by the new baselines.
    assert names["adaptive"] == {schema["name"] for schema in TOOL_SCHEMAS}
    # Coordinate drags reach visual targets with no element IDs, such as puzzle pieces.
    assert "drag_at" in names["adaptive"]
    assert "type_keys" not in names["adaptive"]
    assert names["full"] == names["adaptive"]
    assert {"click_at", "type_keys", "drag_at"} <= names["screenshot"]
    assert not {"click", "type_text", "select_option", "drag", "fill_form"} & names["screenshot"]
    for mode in ("ax_tree", "dom"):
        assert not {"click_at", "type_keys", "drag_at"} & names[mode]
    for mode in ("screenshot", "ax_tree", "dom", "combined"):
        assert not {"request_observation", "inspect_region"} & names[mode]
        assert {"finish", "ask_user", "navigate", "observe"} <= names[mode]
    scroll = next(s for s in schemas_for("screenshot") if s["name"] == "scroll")
    assert "element_id" not in scroll["parameters"]["properties"]
    with pytest.raises(ValueError, match="Unknown tool"):
        parse_arguments("click", json.dumps({"element_id": "e1", "observation_version": 1}), "screenshot")
    with pytest.raises(ValueError, match="Unknown tool"):
        parse_arguments("request_observation", json.dumps({"detail": "screenshot"}), "dom")


def test_prompts_keep_adaptive_unchanged_and_describe_each_baseline():
    assert instructions_for("adaptive") == instructions_for("full") == INSTRUCTIONS
    assert "data-ref" in instructions_for("dom")
    assert "[ref=ID]" in instructions_for("ax_tree")
    assert "type_keys" in instructions_for("screenshot") and "ref" not in instructions_for("screenshot")
    for mode in ("screenshot", "ax_tree", "dom", "combined"):
        assert "delta" not in instructions_for(mode)
        assert "finish" in instructions_for(mode)


def test_raw_renderings_on_a_real_page(browser):
    browser.page.set_content(FORM)
    browser.page.fill("#patient", "Alex Morgan")
    browser.page.fill("#pin", "8231-secret")
    browser.page.select_option("#pharmacy", "p-south")
    browser.page.check("#urgent")
    snapshot = browser.tools.observe()
    refs = element_refs(snapshot)
    by_name = {e.name: e for e in snapshot.elements}
    assert by_name["Send request"].id in refs.values()

    dom = create_observations("dom").prepare(snapshot)
    assert dom.images == [] and len(dom.texts) == 1
    html = dom.texts[0]
    assert 'value="Alex Morgan"' in html
    assert "8231-secret" not in html
    assert re.search(r'<option value="p-south" selected data-ref="[^"]+">South Street</option>', html)
    assert re.search(r'<option value="p-north" data-ref="[^"]+">North Street</option>', html)
    assert re.search(r'<input id="urgent" type="checkbox"[^>]* checked', html)
    assert "Hidden internal note" in html and "Far below" in html  # raw: no visibility filtering
    assert "do-not-render" not in html and "navy" not in html
    assert f'data-ref="{by_name["Send request"].id}">Send request</button>' in html

    ax = create_observations("ax_tree").prepare(snapshot)
    assert ax.images == [] and len(ax.texts) == 1
    tree = ax.texts[0]
    assert re.search(rf'button "Send request" \[.*ref={re.escape(by_name["Send request"].id)}\]', tree)
    assert re.search(r'textbox "Patient" value="Alex Morgan"', tree)
    assert "8231-secret" not in tree
    assert "InlineTextBox" not in tree and "Hidden internal note" not in tree  # display:none is not exposed

    shot = create_observations("screenshot").prepare(snapshot)
    assert shot.texts == [] and shot.images == [snapshot.screenshot]
    assert shot.data["level"] == "screenshot" and "elements" not in shot.data

    combined = create_observations("combined").prepare(snapshot)
    assert combined.texts == [dom.texts[0], ax.texts[0]] and combined.images == [snapshot.screenshot]
    # Content order: JSON header, DOM, tree, image.
    assert [part["type"] for part in combined.content()] == ["input_text"] * 3 + ["input_image"]
    # Fixed baselines are stateless: a repeat observation is complete, never a delta.
    assert create_observations("dom").prepare(snapshot).data == dom.data


def test_coordinate_tools_and_label_selection(browser):
    browser.page.set_content("""
        <input id="q" style="position:absolute; left:20px; top:20px; width:200px">
        <div id="drag" draggable="true" style="position:absolute;left:20px;top:100px;width:50px;height:50px;
             background:red" ondragstart="event.dataTransfer.setData('text','x')"></div>
        <div id="drop" style="position:absolute;left:300px;top:100px;width:80px;height:80px;background:#ccc"
             ondragover="event.preventDefault()" ondrop="this.textContent='dropped'"></div>
        <label>Pharmacy<select id="s"><option value="p-north">North Street</option>
        <option value="p-south">South Street</option></select></label>
    """)
    tools = browser.tools
    tools.observe()
    assert tools.execute("click_at", x=60, y=30).status == "ok"
    assert tools.execute("type_keys", text="hello").status == "ok"
    assert tools.execute("type_keys", text=" world").status == "ok"
    assert browser.page.input_value("#q") == "hello world"  # type_keys appends at the focus
    assert tools.execute("drag_at", x=45, y=125, target_x=340, target_y=140).status == "ok"
    assert browser.page.inner_text("#drop") == "dropped"
    assert tools.execute("drag_at", x=45, y=125, target_x=5000, target_y=140).status == "invalid_arguments"

    snapshot = tools.observe()
    select = next(e for e in snapshot.elements if e.tag == "select")
    result = tools.execute("select_option", element_id=select.id, value="South Street")
    assert result.status == "ok", result.error
    assert browser.page.input_value("#s") == "p-south"
    snapshot = result.observation
    select = next(e for e in snapshot.elements if e.tag == "select")
    batch = tools.fill_form(
        [{"action": "select_option", "element_id": select.id, "value": "North Street"}], snapshot.version
    )
    assert batch.status == "ok", batch.error  # verification compares against the resolved option value
    assert browser.page.input_value("#s") == "p-north"
    snapshot = batch.observation
    select = next(e for e in snapshot.elements if e.tag == "select")
    missing = tools.execute("select_option", element_id=select.id, value="East Street")
    assert missing.status == "invalid_target" and "value or label" in missing.error


def response(*outputs):
    return {"id": "r", "status": "completed", "output": list(outputs), "usage": {"total_tokens": 10}}


def call(name, arguments, call_id):
    return {"type": "function_call", "call_id": call_id, "name": name, "arguments": json.dumps(arguments)}


class ScriptedModel:
    def __init__(self, *steps):
        self.steps = iter(steps)
        self.requests = []

    def respond(self, history, **kwargs):
        self.requests.append(history)
        return next(self.steps)(history)

    def close(self):
        pass


def latest(history):
    """Return the JSON header and raw text blocks of the newest observation."""
    for item in reversed(history):
        content = item.get("content", item.get("output", []))
        if not isinstance(content, list):
            continue
        texts = [part["text"] for part in content if part.get("type") == "input_text"]
        for index, text in enumerate(texts):
            try:
                data = json.loads(text)
            except ValueError:
                continue
            if isinstance(data, dict) and "observation_version" in data:
                return data, texts[index + 1 :], [p for p in content if p.get("type") == "input_image"]
    raise AssertionError("No observation supplied")


def act(name, find_ref=None, **arguments):
    def step(history):
        data, texts, _ = latest(history)
        args = dict(arguments, observation_version=data["observation_version"])
        if find_ref:
            args["element_id"] = find_ref("\n".join(texts))
        return response(call(name, args, f"c{len(history)}"))

    return step


def finish(history):
    return response(call("finish", {"status": "completed", "message": "Request sent."}, "done"))


def run_agent(tmp_path, mode, page_html, *steps):
    page = tmp_path / "form.html"
    page.write_text(page_html)
    model = ScriptedModel(act("navigate", url=page.as_uri()), *steps, finish)
    session = BrowserSession(headless=True)
    session.start()
    agent = Agent(session, model, AgentConfig("test", trace_dir=tmp_path / "runs", observation_mode=mode))
    try:
        assert agent.run("Send a refill request for Alex Morgan.", emit=lambda _: None).status == "completed"
        status = session.page.inner_text("#status")
        events = [json.loads(line) for line in (agent.trace.path / "events.jsonl").read_text().splitlines()]
        return model, status, events
    finally:
        agent.close()
        session.close()


def dom_ref(pattern):
    return lambda text: re.search(pattern, text).group(1)


def test_agent_completes_a_form_from_the_dom_only(tmp_path):
    model, status, events = run_agent(
        tmp_path,
        "dom",
        FORM,
        act("type_text", dom_ref(r'<input id="patient" data-ref="([^"]+)"'), text="Alex Morgan"),
        act("select_option", dom_ref(r'<select id="pharmacy" data-ref="([^"]+)"'), value="p-south"),
        act("click", dom_ref(r'<button data-ref="([^"]+)">Send request')),
    )
    assert status == "Request sent"
    _, texts, images = latest(model.requests[-1])
    assert texts[0].startswith("DOM (HTML):") and images == []
    sent = [e for e in events if e["event"] == "observation_sent"]
    assert {e["level"] for e in sent} == {"dom"}
    assert sent[-1]["text_characters"] > len(texts[0])  # raw DOM is counted, not just the JSON header


def test_agent_completes_a_form_from_the_accessibility_tree_only(tmp_path):
    def tree_ref(pattern):
        return lambda text: re.search(pattern + r".*ref=([^\],]+)", text).group(1)

    model, status, _ = run_agent(
        tmp_path,
        "ax_tree",
        FORM,
        act("type_text", tree_ref(r'textbox "Patient"'), text="Alex Morgan"),
        act("select_option", tree_ref(r'combobox "Pharmacy"'), value="South Street"),  # label: tree has no values
        act("click", tree_ref(r'button "Send request"')),
    )
    assert status == "Request sent"
    _, texts, images = latest(model.requests[-1])
    assert texts[0].startswith("Accessibility tree:") and images == []


def test_agent_completes_a_form_from_screenshots_only(tmp_path):
    page = """
        <form onsubmit="event.preventDefault(); document.querySelector('#status').textContent = 'Request sent'">
          <input id="patient" style="position:absolute; left:20px; top:20px; width:200px; height:30px">
          <button style="position:absolute; left:20px; top:80px; width:120px; height:30px">Send request</button>
        </form><p id="status" style="position:absolute; top:150px"></p>"""
    model, status, events = run_agent(
        tmp_path,
        "screenshot",
        page,
        act("click_at", x=100, y=35),
        act("type_keys", text="Alex Morgan"),
        act("click_at", x=80, y=95),
    )
    assert status == "Request sent"
    data, texts, images = latest(model.requests[-1])
    assert texts == [] and len(images) == 1 and "elements" not in data
    assert {e["level"] for e in events if e["event"] == "observation_sent"} == {"screenshot"}


def test_agent_in_combined_mode_receives_all_three_and_rejects_detail_requests(tmp_path):
    model, status, events = run_agent(
        tmp_path,
        "combined",
        FORM,
        lambda history: response(call("request_observation", {"detail": "screenshot"}, "c-detail")),
        act("type_text", dom_ref(r'<input id="patient" data-ref="([^"]+)"'), text="Alex Morgan"),
        act("click", dom_ref(r'<button data-ref="([^"]+)">Send request')),
    )
    assert status == "Request sent"
    _, texts, images = latest(model.requests[-1])
    assert texts[0].startswith("DOM (HTML):") and texts[1].startswith("Accessibility tree:") and len(images) == 1
    rejected = next(e for e in events if e["event"] == "tool_result" and e["call_id"] == "c-detail")
    assert rejected["status"] == "invalid_arguments" and "Unknown tool" in rejected["error"]
