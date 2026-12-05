"""Fixed-representation baselines (report section 4.1), built from the same snapshot as the adaptive layer.

Every baseline sends its full representation at every step, with no deltas, filtering or escalation:

- screenshot: the viewport screenshot only.
- ax_tree: the accessibility tree as an indented outline.
- dom: the DOM serialized as HTML.
- combined: the DOM, the accessibility tree and the screenshot.

All modes share the same JSON page metadata header (URL, title, tabs, viewport, warnings), so the
conditions differ only in how the page itself is represented. Light cleanup keeps the raw forms
usable without changing what they contain; each renderer's docstring says what it removes.
"""

import html
import json
import re

from src.browser.models import BrowserSnapshot
from src.representation.observations import AdaptiveObservations, PreparedObservation
from src.representation.visual import screenshot_image

FIXED_MODES = ("screenshot", "ax_tree", "dom", "combined")

_SKIPPED_TAGS = {"script", "style", "noscript", "template"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_MAX_ATTRIBUTE = 200


def element_refs(snapshot: BrowserSnapshot) -> dict[int, str]:
    """Map DOM backend node IDs to the element IDs that browser actions accept."""
    prefix = f"{snapshot.document_id}-e"
    return {
        int(element.id[len(prefix) :]): element.id
        for element in snapshot.elements
        if snapshot.document_id and element.id.startswith(prefix)
    }


def _value(field) -> object:
    return (field or {}).get("value")


def render_ax_tree(nodes: list[dict], refs: dict[int, str]) -> str:
    """Render a CDP accessibility tree as an indented outline, similar to Playwright MCP snapshots.

    Removes ignored nodes and unnamed generic/none wrappers (their children move up a level),
    InlineTextBox nodes, and StaticText that repeats its parent's name. Everything else is kept,
    including offscreen nodes and every property that has a value.
    """
    by_id = {node["nodeId"]: node for node in nodes}
    roots = [node for node in nodes if node.get("parentId") not in by_id]
    lines = []
    # Iterative depth-first walk: deep pages exceed Python's recursion limit.
    stack = [(node, 0, "") for node in reversed(roots)]
    while stack:
        node, depth, parent_name = stack.pop()
        role = str(_value(node.get("role")) or "")
        name = str(_value(node.get("name")) or "")
        children = [by_id[child] for child in node.get("childIds", []) if child in by_id]
        if role == "InlineTextBox" or (role == "StaticText" and name.strip() == parent_name.strip()):
            continue
        if node.get("ignored") or (role in {"generic", "none"} and not name):
            stack.extend((child, depth, parent_name) for child in reversed(children))
            continue
        parts = ["  " * depth + "- " + (role or "unknown")]
        if name:
            parts.append(json.dumps(name, ensure_ascii=False))
        value = _value(node.get("value"))
        if value not in (None, ""):
            parts.append("value=" + json.dumps(str(value), ensure_ascii=False))
        properties = [
            f"{prop['name']}={json.dumps(_value(prop.get('value')), ensure_ascii=False)}"
            for prop in node.get("properties", [])
            if _value(prop.get("value")) is not None
        ]
        if node.get("backendDOMNodeId") in refs:
            properties.append(f"ref={refs[node['backendDOMNodeId']]}")
        if properties:
            parts.append("[" + ", ".join(properties) + "]")
        lines.append(" ".join(parts))
        stack.extend((child, depth + 1, name) for child in reversed(children))
    return "\n".join(lines)


def _rare(nodes: dict, key: str) -> dict[int, int]:
    data = nodes.get(key) or {}
    return dict(zip(data.get("index", []), data.get("value", []), strict=True))


def render_dom(dom: dict, refs: dict[int, str]) -> str:
    """Serialize the main document of a CDP DOMSnapshot as HTML.

    Removes script, style, noscript and template elements, comments, doctypes and pseudo-elements,
    collapses whitespace in text, and truncates attribute values over 200 characters. Hidden and
    offscreen content is kept. value, checked and selected reflect current form state; password
    values are never included. Shadow roots are inlined under their host. Iframe documents are not.
    """
    documents = dom.get("documents") or []
    if not documents:
        return ""
    strings = dom["strings"]
    nodes = documents[0]["nodes"]
    count = len(nodes["nodeType"])
    children = [[] for _ in range(count)]
    for index, parent in enumerate(nodes["parentIndex"]):
        if parent >= 0:
            children[parent].append(index)
    input_values = _rare(nodes, "inputValue")
    text_values = _rare(nodes, "textValue")
    checked = set((nodes.get("inputChecked") or {}).get("index", []))
    selected = set((nodes.get("optionSelected") or {}).get("index", []))

    def text(index):
        return strings[index] if index is not None and index >= 0 else ""

    out = []
    stack = [index for index in reversed(range(count)) if nodes["parentIndex"][index] < 0]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            out.append(item)
            continue
        kind = nodes["nodeType"][item]
        if kind == 3:
            value = re.sub(r"\s+", " ", text(nodes["nodeValue"][item]))
            if value.strip():
                out.append(html.escape(value, quote=False))
            continue
        if kind in {9, 11}:  # document, shadow root
            stack.extend(reversed(children[item]))
            continue
        if kind != 1:
            continue
        tag = text(nodes["nodeName"][item]).lower()
        if tag in _SKIPPED_TAGS or tag.startswith("::"):
            continue
        raw = nodes["attributes"][item]
        attributes = {text(name): text(value) for name, value in zip(raw[::2], raw[1::2], strict=True)}
        password = tag == "input" and attributes.get("type", "").strip().lower() == "password"
        # Replace markup defaults with live form state; other elements keep their attributes.
        if tag in {"input", "textarea"}:
            attributes.pop("value", None)
            current = input_values.get(item, text_values.get(item))
            if current is not None and not password and text(current):
                attributes["value"] = text(current)
        if tag == "input":
            attributes.pop("checked", None)
            if item in checked:
                attributes["checked"] = ""
        if tag == "option":
            attributes.pop("selected", None)
            if item in selected:
                attributes["selected"] = ""
        backend = nodes["backendNodeId"][item]
        if backend in refs:
            attributes["data-ref"] = refs[backend]
        rendered = "".join(
            f" {name}" if value == "" else f' {name}="{html.escape(_truncate(value))}"'
            for name, value in attributes.items()
        )
        out.append(f"<{tag}{rendered}>")
        if tag in _VOID_TAGS:
            continue
        stack.append(f"</{tag}>")
        stack.extend(reversed(children[item]))
    return "".join(out)


def _truncate(value: str) -> str:
    return value if len(value) <= _MAX_ATTRIBUTE else value[:_MAX_ATTRIBUTE] + "…"


class FixedObservations:
    """Same interface as AdaptiveObservations; every step sends the mode's full representation."""

    def __init__(self, mode: str):
        if mode not in FIXED_MODES:
            raise ValueError(f"Unknown fixed observation mode: {mode}")
        self.mode = mode

    def reset(self):
        """Stateless: every observation is complete on its own."""

    def prepare(self, snapshot: BrowserSnapshot, **_ignored) -> PreparedObservation:
        data = {
            "observation_version": snapshot.version,
            "document_id": snapshot.document_id,
            "tab_id": snapshot.tab_id,
            "url": snapshot.url,
            "title": snapshot.title,
            "viewport": snapshot.viewport,
            "tabs": snapshot.tabs,
            "warnings": snapshot.warnings,
            "level": self.mode,
            "reasons": ["fixed_representation"],
        }
        refs = element_refs(snapshot)
        texts, images = [], []
        if self.mode in {"dom", "combined"}:
            texts.append("DOM (HTML):\n" + render_dom(snapshot.dom_snapshot, refs))
        if self.mode in {"ax_tree", "combined"}:
            texts.append("Accessibility tree:\n" + render_ax_tree(snapshot.accessibility_tree, refs))
        if self.mode in {"screenshot", "combined"}:
            screenshot_image(snapshot)  # Rejects screenshots whose size does not match CSS coordinates.
            images.append(snapshot.screenshot)
        return PreparedObservation(data, images, texts)


def create_observations(mode: str, *, full_refresh_interval: int = 12):
    if mode in FIXED_MODES:
        return FixedObservations(mode)
    return AdaptiveObservations(mode=mode, full_refresh_interval=full_refresh_interval)
