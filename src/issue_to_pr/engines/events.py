"""The two CLIs' JSON-lines output, turned into the few events the engine runner acts on."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Event:
    # init | message | tool_use | retry | result | usage | error
    kind: str
    name: str = ""  # tool_use: the tool's name as the CLI calls it
    text: str = ""
    data: dict[str, Any] = field(default_factory=dict)


def parse_line(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        value = json.loads(line)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None
