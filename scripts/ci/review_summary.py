#!/usr/bin/env python3
"""Print what a Claude review run did, by name only: tools called, tools denied, models used.

Usage: review_summary.py EXECUTION_FILE

EXECUTION_FILE is the `execution_file` output of anthropics/claude-code-action: the
run's messages as JSON (an array, or one object per line). This prints the names of
the tools the model called and how often, the names of any denied tools, the models
in `modelUsage`, and the run's turns, duration and reported cost. It never prints a
tool input or any message text: those stay out of a public log, which is why the
action's `show_full_output` is off.
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path
from typing import Any


def messages(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(data, dict):
        data = [data]
    return [item for item in data if isinstance(item, dict)]


def summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    called: collections.Counter[str] = collections.Counter()
    for item in items:
        if item.get("type") != "assistant":
            continue
        for block in (item.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                called[str(block.get("name"))] += 1
    result = next((item for item in reversed(items) if item.get("type") == "result"), {})
    denied = collections.Counter(str(d.get("tool_name")) for d in result.get("permission_denials") or []
                                 if isinstance(d, dict))
    return {
        "tools_called": dict(sorted(called.items())),
        "tools_denied": dict(sorted(denied.items())),
        "models": sorted((result.get("modelUsage") or {}).keys()),
        "turns": result.get("num_turns"),
        "duration_ms": result.get("duration_ms"),
        "reported_cost_usd": result.get("total_cost_usd"),
        "subtype": result.get("subtype"),
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: review_summary.py EXECUTION_FILE", file=sys.stderr)
        return 2
    path = Path(args[0])
    if not path.is_file():
        # No review ran. The action also skips, and its step still passes, when the
        # workflow file differs from the default branch's (a pull request that changes
        # it), so this step is what keeps that from showing as a green review.
        print(f"No review ran: no execution file at {path}. Read the review step's log for why.")
        return 1
    try:
        report = summary(messages(path))
    except (OSError, ValueError) as error:
        print(f"cannot read the execution file: {error}", file=sys.stderr)
        return 2
    for key, value in report.items():
        print(f"{key}: {json.dumps(value)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
