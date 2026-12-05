#!/usr/bin/env python3
"""Check the reviewed-tool registry against the shipped skill text.

`check` is time-independent and runs in the unit suite. `due` depends on
today's date and runs on a schedule, so the passage of time cannot turn a pull
request red. See registry/README.md for the entry format.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import sync_skill_assets  # noqa: E402

MAX_REVIEW_INTERVAL = dt.timedelta(days=366)
STALE_AFTER = dt.timedelta(days=366)
REVIEWED = {"recommended", "situational", "not_recommended", "superseded"}
FENCE = re.compile(r"^```(?:python|py)[^\n]*\n(.*?)^```", re.M | re.S)
IMPORT = re.compile(r"^[ \t]*(?:import|from)[ \t]+([A-Za-z_]\w*)", re.M)


def load_entries(root=ROOT):
    """Return ({id: entry}, [problem]) for every registry/tools/*.yaml."""
    schema = json.loads((root / "registry/tool.schema.json").read_text())
    validator = jsonschema.Draft202012Validator(schema)
    entries, problems = {}, []
    for path in sorted((root / "registry/tools").glob("*.yaml")):
        entry = yaml.safe_load(path.read_text())
        errors = sorted(validator.iter_errors(entry), key=lambda error: list(error.path))
        if errors:
            problems += [f"{path.name}: {'/'.join(map(str, e.path)) or '(entry)'}: {e.message}" for e in errors]
            continue
        if entry["id"] != path.stem:
            problems.append(f"{path.name}: id {entry['id']!r} must equal the file name")
            continue
        entries[entry["id"]] = entry
    return entries, problems


def shipped_files(root=ROOT):
    """Canonical shipped guidance: SKILL.md and references, minus synced copies."""
    copies = set(sync_skill_assets.expected_assets(root))
    found = [*root.glob("skills/*/SKILL.md"), *root.glob("skills/*/references/*.md")]
    return {str(path.relative_to(root)): path.read_text() for path in sorted(found) if path not in copies}


def mentions(alias, text):
    # A path, host or bucket segment such as labs.overturemaps.org is not a mention.
    return re.search(rf"(?<![\w./-]){re.escape(alias)}(?![\w-])", text, re.I) is not None


def imported_modules(text):
    return {module for block in FENCE.findall(text) for module in IMPORT.findall(block)}


def _date(value, label, problems):
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        problems.append(f"{label}: {value!r} is not a calendar date")


def check(root=ROOT, files=None):
    entries, problems = load_entries(root)
    files = shipped_files(root) if files is None else files
    for tool_id, entry in entries.items():
        for other in [*entry.get("overlaps", []), *filter(None, [entry.get("superseded_by")])]:
            if other not in entries or other == tool_id:
                problems.append(f"{tool_id}: refers to unknown tool {other!r}")
        if (entry["verdict"] == "superseded") != ("superseded_by" in entry):
            problems.append(f"{tool_id}: superseded_by is required for, and only for, verdict superseded")
        review = entry.get("review")
        if (entry["verdict"] in REVIEWED) != (review is not None):
            problems.append(f"{tool_id}: verdict {entry['verdict']} {'needs' if review is None else 'cannot carry'} a review")
        if review:
            done = _date(review["date"], f"{tool_id}: review.date", problems)
            again = _date(review["next_review"], f"{tool_id}: review.next_review", problems)
            if done and again and not done < again <= done + MAX_REVIEW_INTERVAL:
                problems.append(f"{tool_id}: next_review must fall within a year after the review date")
            for evidence in review["evidence"]:
                if not (root / evidence).exists():
                    problems.append(f"{tool_id}: evidence {evidence} does not exist")
        upstream = entry.get("upstream")
        if review and not upstream:
            problems.append(f"{tool_id}: a reviewed tool needs an upstream block")
        if upstream:
            checked = _date(upstream["checked"], f"{tool_id}: upstream.checked", problems)
            if ("latest_version" in upstream) != ("latest_release" in upstream):
                problems.append(f"{tool_id}: upstream.latest_version and latest_release go together")
            for key in ("latest_release", "last_commit"):
                seen = _date(upstream[key], f"{tool_id}: upstream.{key}", problems) if key in upstream else None
                if checked and seen and seen > checked:
                    problems.append(f"{tool_id}: upstream.{key} is later than upstream.checked")
        named_in = {name for name, text in files.items() if any(mentions(alias, text) for alias in entry["aliases"])}
        declared = set(entry["guidance"])
        for name in sorted(declared - set(files)):
            problems.append(f"{tool_id}: guidance {name} is not a canonical shipped file")
        for name in sorted(declared & set(files) - named_in):
            problems.append(f"{tool_id}: guidance {name} does not name the tool")
        for name in sorted(named_in - declared):
            problems.append(f"{tool_id}: {name} names the tool but is missing from guidance")

    # Ratchet: a module newly imported by a shipped example needs an entry.
    registered = {module for entry in entries.values() for module in entry.get("modules", [])}
    baseline_path = root / "registry/unregistered-modules.txt"
    baseline = {line.strip() for line in baseline_path.read_text().splitlines() if line.strip() and not line.startswith("#")}
    imported = {}
    for name, text in files.items():
        for module in imported_modules(text) - set(sys.stdlib_module_names):
            imported.setdefault(module, name)
    for module in sorted(set(imported) - registered - baseline):
        problems.append(f"{imported[module]} imports {module}, which has no registry entry")
    for module in sorted(baseline & registered):
        problems.append(f"unregistered-modules.txt lists {module}, which now has an entry")
    for module in sorted(baseline - set(imported)):
        problems.append(f"unregistered-modules.txt lists {module}, which no shipped example imports")
    return problems


def due(today, root=ROOT):
    """Return (overdue, unreviewed) tool ids as of `today`."""
    entries, _ = load_entries(root)
    overdue = sorted(i for i, e in entries.items() if "review" in e and dt.date.fromisoformat(e["review"]["next_review"]) <= today)
    unreviewed = sorted(i for i, e in entries.items() if e["verdict"] == "unreviewed")
    return overdue, unreviewed


def upstream_notes(root=ROOT):
    """Return notes on tools whose review lags upstream or whose upstream is quiet."""
    entries, _ = load_entries(root)
    notes = []
    for tool_id, entry in sorted(entries.items()):
        upstream, review = entry.get("upstream"), entry.get("review")
        if not upstream:
            continue
        checked = dt.date.fromisoformat(upstream["checked"])
        if upstream.get("archived"):
            notes.append(f"upstream archived: {tool_id}")
        elif checked - dt.date.fromisoformat(upstream["last_commit"]) > STALE_AFTER:
            notes.append(f"upstream quiet for over a year as of {checked}: {tool_id} (last commit {upstream['last_commit']})")
        latest = upstream.get("latest_version", "").lstrip("v")
        if review and latest and latest != review["version"].lstrip("v"):
            notes.append(f"reviewed version differs from latest release: {tool_id} reviewed at {review['version']}, latest {upstream['latest_version']} ({upstream['latest_release']})")
    return notes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="validate entries and their links to shipped guidance")
    due_parser = commands.add_parser("due", help="list tools whose re-review date has passed")
    due_parser.add_argument("--today", type=dt.date.fromisoformat, default=dt.date.today())
    args = parser.parse_args(argv)
    problems = check()
    for problem in problems:
        print(problem, file=sys.stderr)
    if args.command == "check" or problems:
        print("tool registry: " + (f"{len(problems)} problem(s)" if problems else "ok"))
        return 1 if problems else 0
    overdue, unreviewed = due(args.today)
    for tool_id in overdue:
        print(f"re-review due: {tool_id}")
    for tool_id in unreviewed:
        print(f"never reviewed: {tool_id}")
    for note in upstream_notes():
        print(note)
    return 1 if overdue else 0


if __name__ == "__main__":
    raise SystemExit(main())
