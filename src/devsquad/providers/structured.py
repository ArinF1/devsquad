"""Only allowlisted, validated fields can leave the CLI parsing boundary."""

import json
import re
from decimal import Decimal
from typing import Any

from devsquad.errors import WorkspaceError
from devsquad.tools.workspace import check_text


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON key")
    return result


def decode(raw: str) -> dict[str, Any]:
    data = json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise TypeError("Expected object")
    return data


def model_id(value: object, prefix: str) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(
        prefix + r"[a-zA-Z0-9._-]{1,80}", value
    ):
        return None
    try:
        check_text(value)
    except WorkspaceError:
        return None
    return value


def count(rows: list[dict[str, Any]], field: str) -> int | None:
    """A missing counter in any component makes its total unknown."""
    total = 0
    for row in rows:
        value = row.get(field)
        if type(value) is not int or value < 0:
            return None
        total += value
    return total if rows else None
