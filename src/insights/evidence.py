"""Checks the LLM's evidence chain against the metrics it was given.

Each evidence item names a path into the metrics document and the value it read there. The server
resolves the path itself and compares: a claim whose numbers do not match the data is not shown
as supported, whatever the model's stated confidence.

Path syntax: dotted keys with list indexes or a login selector, e.g.
    summary.median_hours_to_first_review
    reviewers[0].reviews
    reviewers[login=alice].first_responses
    weekly[3].prs_opened
"""

import math
import re

_SEGMENT = re.compile(r"^(?P<key>[a-z_][a-z0-9_]*)(?:\[(?:(?P<index>\d{1,4})|login=(?P<login>[A-Za-z0-9-]{1,39}))\])?$")
_MISSING = object()


def resolve(document: dict, path: str):
    """The value at `path`, or None when the path is malformed or points nowhere."""
    node = document
    for segment in path.split("."):
        match = _SEGMENT.match(segment)
        if not match or not isinstance(node, dict):
            return None
        node = node.get(match["key"], _MISSING)
        if match["index"] is not None:
            index = int(match["index"])
            node = node[index] if isinstance(node, list) and index < len(node) else _MISSING
        elif match["login"] is not None:
            rows = node if isinstance(node, list) else []
            node = next((row for row in rows if isinstance(row, dict) and row.get("login") == match["login"]), _MISSING)
        if node is _MISSING:
            return None
    return node


def matches(actual, claimed: float) -> bool:
    """Numeric agreement within rounding (1% relative or 0.051 absolute, whichever is looser)."""
    if isinstance(actual, bool) or not isinstance(actual, (int, float)) or not math.isfinite(claimed):
        return False
    return math.isclose(actual, claimed, rel_tol=0.01, abs_tol=0.051)


def verify(document: dict, path: str, claimed: float) -> tuple[bool, float | None]:
    actual = resolve(document, path)
    numeric = actual if isinstance(actual, (int, float)) and not isinstance(actual, bool) else None
    return matches(actual, claimed), numeric
