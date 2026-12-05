"""Strict OpenAI function schemas and local argument validation."""

import json
from functools import cache

from src.agent.config import OBSERVATION_MODES
from src.browser.tools import TOOL_ARGUMENTS

DESCRIPTIONS = {
    "observe": "Refresh full visible page structure; images are added automatically when needed.",
    "list_tabs": "List current tabs and observe the active page.",
    "navigate": "Navigate the active tab to an absolute http, https, or file URL, or about:blank.",
    "back": "Navigate back in the current tab's history.",
    "click": "Click a visible enabled element from the latest observation.",
    "type_text": "Replace the text of an editable element with the supplied text.",
    "select_option": "Select an enabled option by its value in a native select element.",
    "press_key": "Press a key or chord, e.g. Enter, Tab, or ControlOrMeta+A, in the active tab.",
    "scroll": "Scroll up, down, left, or right; optionally hover a visible element to scroll its area.",
    "click_at": "Click viewport CSS coordinates, for visual targets without usable element IDs.",
    "drag": "Drag a visible source element to a visible target element.",
    "new_tab": "Open a new tab, optionally at a URL, and activate it.",
    "switch_tab": "Activate a tab by its ID from the tabs list.",
    "close_tab": "Close the active tab; the last tab cannot be closed this way.",
    "type_keys": "Type text at the current keyboard focus; click the field first. Appends to existing text.",
    "drag_at": "Drag from one viewport CSS coordinate to another.",
}
READ_ONLY = {"observe", "list_tabs"}

# Tools offered in each observation mode. Element tools need element IDs; coordinate tools need
# a screenshot; detail tools only make sense when the layer can vary what it sends.
_COMMON = {"observe", "list_tabs", "navigate", "back", "press_key", "scroll", "new_tab", "switch_tab", "close_tab"}
_COMMON |= {"ask_user", "finish"}
_ELEMENT = {"click", "type_text", "select_option", "drag", "fill_form"}
_DETAIL = {"request_observation", "inspect_region"}
# Pointer actions on pixels, for visual targets with no element IDs; modes that send a screenshot get them.
_COORDINATE = {"click_at", "drag_at"}
MODE_TOOLS = {
    "adaptive": _COMMON | _ELEMENT | _DETAIL | _COORDINATE,
    "full": _COMMON | _ELEMENT | _DETAIL | _COORDINATE,
    "combined": _COMMON | _ELEMENT | _COORDINATE,
    "ax_tree": _COMMON | _ELEMENT,
    "dom": _COMMON | _ELEMENT,
    "screenshot": _COMMON | {"click_at", "type_keys", "drag_at"},
}
assert set(MODE_TOOLS) == set(OBSERVATION_MODES)


def function_schema(name, description, properties):
    return {
        "type": "function",
        "name": name,
        "description": description,
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


def build_schemas(mode: str = "adaptive") -> list[dict]:
    schemas = []
    for name, (required, optional) in TOOL_ARGUMENTS.items():
        properties = {}
        for key, kind in (required | optional).items():
            json_type = "string" if kind is str else "number"
            properties[key] = {"type": [json_type, "null"] if key in optional else json_type}
        if name == "scroll":
            properties["direction"]["enum"] = ["up", "down", "left", "right"]
            if "click" not in MODE_TOOLS[mode]:
                del properties["element_id"]
        if name not in READ_ONLY:
            properties["observation_version"] = {
                "type": "integer",
                "description": "Version of the latest supplied browser observation.",
            }
        schemas.append(function_schema(name, DESCRIPTIONS[name], properties))
    schemas.append(
        function_schema(
            "request_observation",
            "Request full structure, visual crops, or a full viewport screenshot when more context is needed.",
            {"detail": {"type": "string", "enum": ["full", "crops", "screenshot"]}},
        )
    )
    schemas.append(
        function_schema(
            "inspect_region",
            "Inspect a fresh viewport region at 1–4x zoom; coordinates and dimensions are CSS pixels.",
            {
                **{key: {"type": "number"} for key in ("x", "y", "width", "height")},
                "zoom": {"type": "integer", "enum": [1, 2, 3, 4]},
            },
        )
    )
    schemas.append(
        function_schema(
            "ask_user",
            "Pause execution and ask the user for missing information.",
            {
                "question": {"type": "string"},
            },
        )
    )
    schemas.append(
        function_schema(
            "finish",
            "Report verified task completion or inability to proceed.",
            {
                "status": {"type": "string", "enum": ["completed", "blocked"]},
                "message": {"type": "string"},
            },
        )
    )
    schemas.append(
        function_schema(
            "fill_form",
            "Fill 1–5 independent visible text/select fields, stopping on changes or failures.",
            {
                "observation_version": {"type": "integer"},
                "actions": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 5,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["action", "element_id", "value"],
                        "properties": {
                            "action": {"type": "string", "enum": ["type_text", "select_option"]},
                            "element_id": {"type": "string"},
                            "value": {"type": "string"},
                        },
                    },
                },
            },
        )
    )
    return [schema for schema in schemas if schema["name"] in MODE_TOOLS[mode]]


@cache
def schemas_for(mode: str) -> tuple[dict, ...]:
    return tuple(build_schemas(mode))


TOOL_SCHEMAS = list(schemas_for("adaptive"))


def parse_arguments(name: str, arguments: str, mode: str = "adaptive") -> dict:
    schemas = {schema["name"]: schema["parameters"] for schema in schemas_for(mode)}
    if name not in schemas:
        raise ValueError(f"Unknown tool: {name}")
    values = json.loads(arguments)
    schema = schemas[name]
    if not isinstance(values, dict) or set(values) != set(schema["properties"]):
        raise ValueError("Arguments must match the tool schema, including nullable optional fields.")
    for key, value in values.items():
        prop = schema["properties"][key]
        kinds = prop["type"] if isinstance(prop["type"], list) else [prop["type"]]
        matches = (
            (value is None and "null" in kinds)
            or (isinstance(value, str) and "string" in kinds)
            or (type(value) is int and "integer" in kinds)
            or (type(value) in {int, float} and "number" in kinds)
            or (isinstance(value, list) and "array" in kinds)
        )
        if not matches or ("enum" in prop and value not in prop["enum"]):
            raise ValueError(f"Invalid {key}.")
    if name == "fill_form":
        actions = values["actions"]
        if not 1 <= len(actions) <= 5:
            raise ValueError("A batch requires one to five fields.")
        ids = set()
        for action in actions:
            if not isinstance(action, dict) or set(action) != {"action", "element_id", "value"}:
                raise ValueError("Invalid form action fields.")
            if (
                not all(isinstance(v, str) for v in action.values())
                or action["action"] not in {"type_text", "select_option"}
                or action["element_id"] in ids
            ):
                raise ValueError("Invalid or repeated form target.")
            ids.add(action["element_id"])
    if name == "ask_user" and not values["question"].strip():
        raise ValueError("Question must not be empty.")
    if name == "finish" and not values["message"].strip():
        raise ValueError("Completion message must not be empty.")
    return {key: value for key, value in values.items() if value is not None}
