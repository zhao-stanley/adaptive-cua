"""Lossless per-step browser snapshots for offline replay.

Each observation is saved as gzip-compressed JSON next to its screenshot PNG. A
loaded snapshot equals the captured one, so any representation (adaptive, raw DOM,
accessibility tree, screenshot) can be rebuilt for that step without a live browser.
Password input values are blanked in the raw DOM before saving. Hidden elements and
the full DOM are kept, so run folders may hold page content the model never saw.
"""

import copy
import gzip
import json
from dataclasses import asdict, fields
from pathlib import Path

from src.browser.models import BrowserSnapshot, Element

FORMAT = 1
_SNAPSHOT_FIELDS = {f.name for f in fields(BrowserSnapshot)} - {"screenshot", "elements"}


def redact_dom_snapshot(dom: dict) -> dict:
    """Return a copy of a CDP DOMSnapshot without values of password inputs."""
    dom = copy.deepcopy(dom)
    strings = dom.get("strings", [])
    for document in dom.get("documents", []):
        nodes = document.get("nodes", {})
        values = nodes.get("inputValue")
        if not values:
            continue
        password_nodes = set()
        for index, attributes in enumerate(nodes.get("attributes", [])):
            pairs = zip(attributes[::2], attributes[1::2], strict=False)
            if any(
                strings[name].lower() == "type" and strings[value].strip().lower() == "password"
                for name, value in pairs
            ):
                password_nodes.add(index)
        # CDP interns every string once in a shared table, so blank the string itself.
        # Any other node that shares that exact text is blanked too, which is the safe choice.
        for node, string in zip(values["index"], values["value"], strict=True):
            if node in password_nodes and string >= 0:
                strings[string] = ""
    return dom


def save_snapshot(path: Path, snapshot: BrowserSnapshot, screenshot_file: str) -> None:
    record = {key: getattr(snapshot, key) for key in _SNAPSHOT_FIELDS}
    record["dom_snapshot"] = redact_dom_snapshot(snapshot.dom_snapshot)
    record["elements"] = [asdict(element) for element in snapshot.elements]
    record["format"] = FORMAT
    record["screenshot_file"] = screenshot_file
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        json.dump(record, stream, ensure_ascii=False, separators=(",", ":"))


def load_snapshot(path: Path) -> BrowserSnapshot:
    """Load one saved snapshot; its screenshot is read from the same directory."""
    path = Path(path)
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        record = json.load(stream)
    if record.get("format") != FORMAT:
        raise ValueError(f"Unsupported snapshot format in {path}: {record.get('format')!r}")
    return BrowserSnapshot(
        **{key: record[key] for key in _SNAPSHOT_FIELDS},
        elements=[Element(**element) for element in record["elements"]],
        screenshot=(path.parent / record["screenshot_file"]).read_bytes(),
    )


def load_run(run_dir: Path) -> list[BrowserSnapshot]:
    """Load every saved snapshot of a run, in capture order."""
    return [load_snapshot(path) for path in sorted(Path(run_dir).glob("snapshot-*.json.gz"))]
