#!/usr/bin/env python3
"""Say what a Claude review run did, by name only, and fail unless it reviewed and posted.

Usage: review_summary.py EXECUTION_FILE

EXECUTION_FILE is the `execution_file` output of anthropics/claude-code-action: the
run's messages as JSON (an array, or one object per line). This prints the names of
the tools the session was offered (from its init message), the tools the model called
and how often, the names of any denied tools, the program name of each refused `Bash`
call, the models in `modelUsage`, and the run's turns, duration and reported cost. It never prints a
tool input or any message text: those stay out of a public log, which is why the
action's `show_full_output` is off. It reads two tool inputs, the command of a
`Bash` call and the `confirmed` flag of an inline comment, to tell whether that call
posted to the pull request. Of a refused `Bash` command it prints only the first word,
and only when that is a plain program name (see `program_name`).

It exits 1, naming each condition that failed, unless all of these hold:

- the run ended with a `result` of subtype `success` that is not an error;
- it called the subagent tool, so the command's agents could run;
- an Opus model is in `modelUsage`: the command's bug agents run on Opus, so a run
  without one did not run the command as written;
- the main agent posted: an inline comment with `confirmed: true`, or a
  `gh pr comment` command with a body, that was not denied and did not return an
  error. The action only buffers an inline comment without `confirmed: true`, and
  never posts one with `confirmed: false`; subagents inherit the tool and probe it,
  so their calls do not count. With `--comment` the command always posts when it
  finishes, so a run that posted nothing stopped before reviewing. Step 1 of the
  command already launches an agent, so this is the condition that catches a stop
  there.
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path
from typing import Any

SUBAGENT_TOOLS = {"Task", "Agent"}
INLINE_COMMENT_TOOL = "mcp__github_inline_comment__create_inline_comment"
BODY_FLAGS = {"--body", "-b", "--body-file", "-F"}
PLAIN_PROGRAM = re.compile(r"[A-Za-z0-9._-]{1,20}")


def program_name(command: Any) -> str:
    """The first word of a command if it is a plain program name, else "other"; never more."""
    words = command.split() if isinstance(command, str) else []
    if words and PLAIN_PROGRAM.fullmatch(words[0]):
        return words[0]
    return "other"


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


def _blocks(item: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    content = (item.get("message") or {}).get("content")
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict) and block.get("type") == kind]


def _posts(block: dict[str, Any]) -> bool:
    """Whether a tool call posts to the pull request. Reads the input; never returns it."""
    name = block.get("name")
    tool_input = block.get("input")
    if not isinstance(tool_input, dict):
        return False
    if name == INLINE_COMMENT_TOOL:
        return tool_input.get("confirmed") is True
    if name == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str) or not command.lstrip().startswith("gh pr comment "):
            return False
        words = command.split()
        return any(word in BODY_FLAGS or word.startswith(("--body=", "--body-file=")) for word in words)
    return False


def summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    init = next((item for item in items if item.get("type") == "system" and item.get("subtype") == "init"), {})
    offered = init.get("tools")
    offered = sorted(str(name) for name in offered) if isinstance(offered, list) else None
    called: collections.Counter[str] = collections.Counter()
    posting_ids: list[str] = []
    for item in items:
        if item.get("type") != "assistant":
            continue
        for block in _blocks(item, "tool_use"):
            called[str(block.get("name"))] += 1
            if item.get("parent_tool_use_id") is None and _posts(block):
                posting_ids.append(str(block.get("id")))
    failed_ids = {str(block.get("tool_use_id")) for item in items if item.get("type") == "user"
                  for block in _blocks(item, "tool_result") if block.get("is_error")}
    result = next((item for item in reversed(items) if item.get("type") == "result"), {})
    denials = [d for d in result.get("permission_denials") or [] if isinstance(d, dict)]
    denied = collections.Counter(str(d.get("tool_name")) for d in denials)
    refused_programs = collections.Counter(program_name((d.get("tool_input") or {}).get("command"))
                                           if isinstance(d.get("tool_input"), dict) else "other"
                                           for d in denials if d.get("tool_name") == "Bash")
    denied_ids = {str(d.get("tool_use_id")) for d in denials}
    posted = [i for i in posting_ids if i not in denied_ids and i not in failed_ids]
    usage = result.get("modelUsage")
    models = sorted(str(model) for model in usage) if isinstance(usage, dict) else []
    checks = {
        "run_succeeded": result.get("subtype") == "success" and not result.get("is_error"),
        "subagents_launched": any(called[name] for name in SUBAGENT_TOOLS),
        "opus_model_used": any("opus" in str(model).lower() for model in models),
        "posted_to_pull_request": bool(posted),
    }
    return {
        "tools_offered": offered,
        "subagent_tool_offered": None if offered is None else bool(SUBAGENT_TOOLS & set(offered)),
        "tools_called": dict(sorted(called.items())),
        "tools_denied": dict(sorted(denied.items())),
        "refused_bash_programs": dict(sorted(refused_programs.items())),
        "models": models,
        "turns": result.get("num_turns"),
        "duration_ms": result.get("duration_ms"),
        "reported_cost_usd": result.get("total_cost_usd"),
        "subtype": result.get("subtype"),
        "checks": checks,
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
    failed = [name for name, ok in report["checks"].items() if not ok]
    if not report["checks"]["opus_model_used"]:
        print("No Opus model was used, so the command's bug agents did not run.")
    if failed:
        print("No complete review: " + ", ".join(f"{name} failed" for name in failed)
              + ". A closed or draft pull request also stops the review command.")
        return 1
    print("The review ran, launched subagents, used Opus and posted to the pull request.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
