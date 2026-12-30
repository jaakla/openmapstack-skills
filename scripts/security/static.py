#!/usr/bin/env python3
"""Static security analysis of the maintained Python and the GitHub Actions definitions (#290).

Bandit reads the Python files and zizmor reads the workflows and composite actions that
security/static/scope.yaml selects from the tracked files. Neither tool executes what it reads.
The result is written as security-result.json; docs/maintainers/security-static.md explains it.

  scan       run the fixture self-test, then analyse the repository; exit 0 passed, 1 failed,
             2 not_run. The self-test outcome is recorded in the result, and a self-test that
             does not hold makes the verdict not_run.
  self-test  analyse tests/fixtures/security/static only: the clean fixture must pass and the
             flagged fixture must fail with the expected paths and rules; exit 0 when both hold

Exceptions (security/static/exceptions.yaml) name the fingerprint of each reviewed finding; on a
pull request they are read from the base commit. Reports carry path, line, rule, disposition and
fingerprint (a one-way hash), never source text.
"""
from __future__ import annotations

import argparse
import datetime as dt
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile

try:
    import yaml
except ImportError:  # only the pinned tools venv is expected to have PyYAML; main() reports it
    yaml = None

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "openmapstack-security-result/v1"
CHECK = "static"
REPOSITORY = "jaakla/openmapstack-skills"
SCOPE_FILE = "security/static/scope.yaml"
EXCEPTIONS_FILE = "security/static/exceptions.yaml"
REQUIREMENTS_FILE = "security/static/requirements.txt"
FIXTURES = "tests/fixtures/security/static"
MAX_EXCEPTION_DAYS = 186
# An exception this close to its expiry is a warning: from the day after, every run fails.
EXPIRY_WARNING_DAYS = 30
# On a pull request, problems of the change's own exceptions file start with this.
CHANGE_COPY = "in this change's copy: "
FINGERPRINT = re.compile(r"[0-9a-f]{64}")
# A zizmor span longer than this (a whole job or workflow, for excessive-permissions) is
# fingerprinted by its first line, so that an edit elsewhere in the job is not a new finding.
MAX_SPAN_LINES = 6

# Gate: only these findings can fail the check. Everything else is counted under below_gate.
BANDIT_GATE_SEVERITY = {"MEDIUM", "HIGH"}
BANDIT_GATE_CONFIDENCE = {"HIGH"}
# zizmor runs with the auditor persona, which reports everything; each finding carries the persona
# (Regular, Pedantic, Auditor) that would show it. The five workflow risks #290 names are gated at
# any persona, confidence and severity: the regular persona alone misses, for example, a workflow-
# level `permissions: write-all` in a single-job workflow, and rates a kept checkout credential
# (artipacked) at low confidence. Other audits are gated only as regular, high-confidence findings
# of medium or high severity.
ZIZMOR_NAMED = {"template-injection", "dangerous-triggers", "excessive-permissions", "unpinned-uses", "artipacked"}
ZIZMOR_GATE_PERSONA = {"Regular"}
ZIZMOR_GATE_SEVERITY = {"Medium", "High"}
ZIZMOR_GATE_CONFIDENCE = {"High"}
# zizmor exit codes: 0 no findings, 10-14 findings by highest severity; anything else is a failure.
ZIZMOR_OK_EXIT = {0, 10, 11, 12, 13, 14}
# Variables that could hand zizmor a token or a configuration that the check did not choose.
SCRUBBED_ENV = ("GH_TOKEN", "GITHUB_TOKEN", "ZIZMOR_GITHUB_TOKEN", "ZIZMOR_CONFIG", "GH_HOST")


class NotRun(Exception):
    """The analysis could not produce a complete result; the reason says which part."""


# ---------------------------------------------------------------- scope and file selection

def matches(path: str, patterns) -> bool:
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def parse_scope(text: str, source: str) -> dict:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise NotRun(f"{source} is not valid YAML ({error.__class__.__name__})") from None
    if not isinstance(data, dict):
        raise NotRun(f"{source} is not a mapping")
    scope = {}
    for key in ("python", "actions"):
        value = data.get(key)
        if not isinstance(value, list) or not value or not all(isinstance(p, str) and p for p in value):
            raise NotRun(f"{source}: '{key}' must be a non-empty list of patterns")
        scope[key] = value
    return scope


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, check=False)
    except OSError as error:
        raise NotRun(f"git could not run ({error.__class__.__name__})") from None


def tracked_files(root: Path) -> list[str]:
    done = git(root, "ls-files", "-z")
    if done.returncode != 0:
        raise NotRun("git ls-files failed; the scanned set cannot be computed")
    return sorted(p for p in done.stdout.decode("utf-8").split("\0") if p)


def base_text(root: Path, ref: str, path: str):
    """The file's text at the base ref, or None when the base does not have it."""
    if git(root, "cat-file", "-e", f"{ref}^{{commit}}").returncode != 0:
        raise NotRun(f"base ref {ref} is not a commit in this checkout; fetch it first")
    done = git(root, "show", f"{ref}:{path}")
    return done.stdout.decode("utf-8") if done.returncode == 0 else None


def select(files, head_scope: dict, base_scope: dict | None):
    """Python and Actions files under the union of the head and the base scope."""
    python = list(head_scope["python"]) + [p for p in (base_scope or {}).get("python", []) if p not in head_scope["python"]]
    actions = list(head_scope["actions"]) + [p for p in (base_scope or {}).get("actions", []) if p not in head_scope["actions"]]
    narrowed = sorted(set(python) - set(head_scope["python"])) + sorted(set(actions) - set(head_scope["actions"]))
    py_files = [f for f in files if f.endswith(".py") and matches(f, python)]
    action_files = [f for f in files if matches(f, actions)]
    return py_files, action_files, narrowed


def generated_copies(root: Path, py_files) -> dict:
    """Map each shipped copy that is byte-identical to its canonical source to that source.

    scripts/sync_skill_assets.py writes skills/<skill>/templates/* from templates/* and
    skills/<skill>/examples/<example>/* from examples/<example>/* for every skill with project
    assets in collection.json. A copy that differs from its source is analysed as itself.
    """
    try:
        collection = json.loads((root / "collection.json").read_text(encoding="utf-8"))
        skills = [s["path"].rstrip("/") for s in collection["skills"] if s.get("project_assets")]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    selected = set(py_files)
    copies = {}
    for path in py_files:
        for skill in skills:
            prefix = skill + "/"
            if not path.startswith(prefix):
                continue
            rest = path[len(prefix):]
            if rest.startswith("templates/") or rest.startswith("examples/"):
                source = rest
                if source in selected and source != path and \
                        (root / path).read_bytes() == (root / source).read_bytes():
                    copies[path] = source
    return copies


def manifest_digest(root: Path, paths) -> str:
    lines = []
    for path in sorted(paths):
        lines.append(f"{path}\0{hashlib.sha256((root / path).read_bytes()).hexdigest()}\n")
    return "sha256:" + hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- pinned tools

def pinned_tools(root: Path) -> dict:
    """Version and wheel sha256 of bandit and zizmor as security/static/requirements.txt pins them."""
    text = (root / REQUIREMENTS_FILE).read_text(encoding="utf-8")
    tools = {}
    for name in ("bandit", "zizmor"):
        found = re.search(rf"^{name}==([^\s\\]+)\s*\\\s*\n\s*--hash=sha256:([0-9a-f]{{64}})", text, re.M)
        if not found:
            raise NotRun(f"{REQUIREMENTS_FILE} does not pin {name} with a sha256")
        tools[name] = {"version": found.group(1), "sha256": found.group(2)}
    return tools


def tool_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in SCRUBBED_ENV}
    env["ZIZMOR_OFFLINE"] = "true"
    env["NO_COLOR"] = "1"
    return env


def check_tool(executable: Path, name: str, version: str):
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise NotRun(f"{name} is not installed at {executable.name} in the tools directory")
    try:
        done = subprocess.run([str(executable), "--version"], capture_output=True, text=True, env=tool_env(),
                              timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NotRun(f"{name} --version could not run ({error.__class__.__name__})") from None
    first = (done.stdout or done.stderr).strip().splitlines()[:1]
    if done.returncode != 0 or first != [f"{name} {version}"]:
        raise NotRun(f"{name} reports {first[0] if first else 'nothing'!r}, expected '{name} {version}'")


def normal(path: str) -> str:
    return PurePosixPath(os.path.normpath(path)).as_posix()


# ---------------------------------------------------------------- fingerprints

def fingerprint(rule: str, text: bytes | None, route: str = "", annotation: str = "", rating: str = "") -> str | None:
    """sha256 over what was reviewed: the rule, the flagged text, the tool's rating of it and, for
    zizmor, where and why.

    An exception lists these, so it covers the reviewed finding and nothing else: another
    `uses:` value, trigger, expression or Python line under the same rule gives another
    fingerprint and is new. The rating (severity, confidence and, for zizmor, persona) is part of
    it because an edit elsewhere can change what the same text does: a matrix value set to
    `github.event.pull_request.title` leaves `${{ matrix.x }}` in `run:` as it was, but zizmor
    then rates that expansion higher. A one-way hash, never the text; None when the text cannot
    be read (then no exception applies).
    """
    if text is None:
        return None
    text = b"\n".join(line.rstrip() for line in text.split(b"\n")).strip()
    if not text:
        return None
    return hashlib.sha256(b"openmapstack-static-finding/v2\0" + rule.encode() + b"\0" + route.encode() + b"\0"
                          + annotation.encode() + b"\0" + rating.encode() + b"\0" + text).hexdigest()


def rating(*values) -> str:
    return "/".join(str(value) for value in values)


def line_text(data: bytes, first: int, last: int) -> bytes | None:
    """Lines first..last (1-based) of the file, or None when they are not in it."""
    lines = data.split(b"\n")
    if first < 1 or last < first or last > len(lines):
        return None
    return b"\n".join(line.rstrip(b"\r") for line in lines[first - 1:last])


def span_text(data: bytes, location: dict) -> bytes | None:
    """The text zizmor points at: its byte span, else its rows; the first line of a long span."""
    span = location.get("offset_span") or {}
    start, end = span.get("start"), span.get("end")
    if isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(data):
        text = data[start:end]
    else:
        first = int(location["start_point"]["row"]) + 1
        last = int((location.get("end_point") or location["start_point"])["row"]) + 1
        text = line_text(data, first, last)
        if text is None:
            return None
    lines = text.split(b"\n")
    return lines[0] if len(lines) > MAX_SPAN_LINES else text


class Sources:
    """File bytes read once per scan, relative to the scanned root."""

    def __init__(self, root: Path):
        self.root, self.cache = root, {}

    def __call__(self, path: str) -> bytes:
        if path not in self.cache:
            try:
                self.cache[path] = (self.root / path).read_bytes()
            except OSError:
                self.cache[path] = b""
        return self.cache[path]


def run_bandit(executable: Path, root: Path, files) -> list[dict]:
    """All Bandit findings in the files; NotRun unless every file was parsed and analysed.

    Files are passed one by one (never a directory), so Bandit does not pick up a .bandit file
    from the tree, and --ignore-nosec makes an inline `# nosec` comment ineffective.
    """
    if not files:
        raise NotRun("bandit had 0 Python files to analyse")
    with tempfile.TemporaryDirectory(prefix="static-bandit-") as scratch:
        report = Path(scratch) / "bandit.json"
        command = [str(executable), "--format", "json", "--output", str(report), "--ignore-nosec", "--quiet", *files]
        try:
            done = subprocess.run(command, cwd=root, capture_output=True, text=True, env=tool_env(), timeout=1800,
                                  check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise NotRun(f"bandit could not run ({error.__class__.__name__})") from None
        if done.returncode not in (0, 1):
            raise NotRun(f"bandit exited with status {done.returncode}")
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
            results, errors, metrics = data["results"], data["errors"], data["metrics"]
        except (OSError, ValueError, KeyError, TypeError):
            raise NotRun("bandit wrote no readable JSON report") from None
    if errors:
        failed = sorted({normal(e.get("filename", "?")) for e in errors})
        raise NotRun(f"bandit could not analyse {len(failed)} file(s): {', '.join(failed)}")
    analysed = {normal(name) for name in metrics if name != "_totals"}
    missing = sorted(set(files) - analysed)
    if missing:
        raise NotRun(f"bandit did not report on {len(missing)} file(s): {', '.join(missing)}")
    findings, source = [], Sources(root)
    for item in results:
        path, line, rule = normal(item["filename"]), int(item["line_number"]), f"bandit:{item['test_id']}"
        lines = item.get("line_range") or [line]
        try:
            first, last = int(min(lines)), int(max(lines))
        except (TypeError, ValueError):
            first = last = line
        findings.append({
            "tool": "bandit",
            "path": path,
            "line": line,
            "rule": rule,
            "name": item["test_name"],
            "severity": item["issue_severity"],
            "confidence": item["issue_confidence"],
            "fingerprint": fingerprint(rule, line_text(source(path), first, last),
                                       rating=rating(item["issue_severity"], item["issue_confidence"])),
        })
    return findings


def run_zizmor(executable: Path, root: Path, files) -> list[dict]:
    """All zizmor findings, one file at a time, so that each file is known to have been audited.

    --offline: no network and no token; --no-config: a zizmor.yml in the tree cannot turn rules
    off; --no-ignores: an inline `# zizmor: ignore` comment is not honoured; --strict-collection:
    a file zizmor cannot read is an error, not a warning; --persona auditor: every audit reports,
    and gated() decides what counts.
    """
    if not files:
        raise NotRun("zizmor had 0 workflow or action files to audit")
    findings, source = [], Sources(root)
    for path in files:
        command = [str(executable), "--offline", "--no-config", "--no-ignores", "--no-progress",
                   "--strict-collection", "--persona", "auditor", "--format", "json", path]
        try:
            done = subprocess.run(command, cwd=root, capture_output=True, text=True, env=tool_env(), timeout=300,
                                  check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise NotRun(f"zizmor could not run on {path} ({error.__class__.__name__})") from None
        if done.returncode not in ZIZMOR_OK_EXIT:
            raise NotRun(f"zizmor could not audit {path} (exit status {done.returncode})")
        try:
            items = json.loads(done.stdout)
            if not isinstance(items, list):
                raise ValueError
        except ValueError:
            raise NotRun(f"zizmor wrote no readable JSON for {path}") from None
        if (done.returncode == 0) != (not items):
            raise NotRun(f"zizmor's exit status and its findings disagree for {path}")
        for item in items:
            try:
                primary = next(loc for loc in item["locations"] if loc["symbolic"]["kind"] == "Primary")
                found_in = normal(primary["symbolic"]["key"]["Local"]["verbatim_path"])
                location = primary["concrete"]["location"]
                line = int(location["start_point"]["row"]) + 1
                rule = f"zizmor:{item['ident']}"
                # The YAML keys down to the finding (list positions left out, so that adding a
                # step does not renumber the others) and zizmor's note on it, e.g. "issues: write
                # is overly broad at the workflow level".
                steps = (primary["symbolic"].get("route") or {}).get("route") or []
                route = "/".join(str(step["Key"]) for step in steps if isinstance(step, dict) and "Key" in step)
                annotation = str(primary["symbolic"].get("annotation") or "")
                rated = item["determinations"]
                findings.append({
                    "tool": "zizmor",
                    "path": found_in,
                    "line": line,
                    "rule": rule,
                    "name": item["ident"],
                    "severity": rated["severity"],
                    "confidence": rated["confidence"],
                    "persona": rated["persona"],
                    "fingerprint": fingerprint(rule, span_text(source(found_in), location), route, annotation,
                                               rating(rated["severity"], rated["confidence"], rated["persona"])),
                })
            except (StopIteration, KeyError, TypeError, ValueError):
                raise NotRun(f"zizmor reported a finding for {path} in a shape this check cannot read") from None
    return findings


def gated(finding: dict) -> bool:
    if finding["tool"] == "bandit":
        return finding["severity"] in BANDIT_GATE_SEVERITY and finding["confidence"] in BANDIT_GATE_CONFIDENCE
    if finding["name"] in ZIZMOR_NAMED:
        return True
    return (finding["persona"] in ZIZMOR_GATE_PERSONA and finding["severity"] in ZIZMOR_GATE_SEVERITY
            and finding["confidence"] in ZIZMOR_GATE_CONFIDENCE)


# ---------------------------------------------------------------- exceptions

EXCEPTION_KEYS = {"id", "path", "rule", "fingerprints", "kind", "reason", "expires"}


def expired_problem(label: str, expires: dt.date) -> str:
    return f"{label}: expired on {expires.isoformat()}"


def parse_exceptions(text, today: dt.date, keep_expired: bool = False):
    """(entries, problems): problems are malformed, expired or too-distant entries.

    An expired entry is a problem and covers nothing. keep_expired returns it among the entries
    instead, without a problem, and the caller tells it by its date (load_exceptions() does, so
    that it reads expired ids from the entries, never back from the problem text).
    """
    if text is None:
        return [], [f"{EXCEPTIONS_FILE} is missing"]
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as error:
        return [], [f"{EXCEPTIONS_FILE} is not valid YAML ({error.__class__.__name__})"]
    entries = data.get("exceptions") if isinstance(data, dict) else None
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        return [], [f"{EXCEPTIONS_FILE}: 'exceptions' must be a list"]
    problems, seen, valid = [], set(), []
    latest = today + dt.timedelta(days=MAX_EXCEPTION_DAYS)
    for number, entry in enumerate(entries, 1):
        name = entry.get("id") if isinstance(entry, dict) else None
        label = name or f"entry {number}"
        if not isinstance(entry, dict) or set(entry) != EXCEPTION_KEYS:
            problems.append(f"{label}: needs exactly the keys {', '.join(sorted(EXCEPTION_KEYS))}")
            continue
        if name in seen:
            problems.append(f"{label}: duplicate id")
            continue
        seen.add(name)
        expires = entry["expires"]
        if isinstance(expires, str):
            try:
                expires = dt.date.fromisoformat(expires)
            except ValueError:
                expires = None
        if not isinstance(expires, dt.date):
            problems.append(f"{label}: expires must be a date YYYY-MM-DD")
            continue
        prints = entry["fingerprints"]
        if not isinstance(prints, list) or not prints or not all(
                isinstance(p, str) and FINGERPRINT.fullmatch(p) for p in prints):
            problems.append(f"{label}: fingerprints must list one 64-hex fingerprint per reviewed finding "
                            "(the result and the job summary print them)")
            continue
        if entry["kind"] not in ("baseline", "exception"):
            problems.append(f"{label}: kind must be baseline or exception")
            continue
        if not str(entry["reason"]).strip():
            problems.append(f"{label}: reason is empty")
            continue
        if expires < today and not keep_expired:
            problems.append(expired_problem(label, expires))
            continue
        if expires > latest:
            problems.append(f"{label}: expires {expires.isoformat()}, more than {MAX_EXCEPTION_DAYS} days ahead")
        valid.append(dict(entry, expires=expires))
    return valid, problems


def expiring_soon(exceptions, today: dt.date) -> list[dict]:
    """Entries that expire within EXPIRY_WARNING_DAYS, soonest first: a warning, not a failure."""
    soon = [{"id": e["id"], "expires": e["expires"].isoformat()} for e in exceptions
            if 0 <= (e["expires"] - today).days <= EXPIRY_WARNING_DAYS]
    return sorted(soon, key=lambda item: (item["expires"], item["id"]))


def changed_exceptions(head_text, base_text_value) -> list[str]:
    """Ids of exceptions added or changed relative to the base."""
    def by_id(text):
        try:
            data = yaml.safe_load(text or "") or {}
            return {e.get("id"): e for e in data.get("exceptions") or [] if isinstance(e, dict)}
        except (yaml.YAMLError, AttributeError):
            return {}
    head, base = by_id(head_text), by_id(base_text_value)
    return sorted(str(k) for k, v in head.items() if base.get(k) != v)


def narrowed(base_entries, head_entries) -> list[dict]:
    """The base's entries as the change's copy narrows them.

    An entry applies only when both copies list its id, with the base's path and rule, and covers
    only the fingerprints that both list (each as often as both do), so the change can remove or
    narrow what was reviewed but not widen it. Kind, reason and expiry date are the change's: a
    renewal of reviewed fingerprints applies in the change that makes it, also after the base's
    date has passed, and an entry the change removes no longer warns or fails.
    """
    head = {e["id"]: e for e in head_entries}
    out = []
    for entry in base_entries:
        change = head.get(entry["id"])
        if change is None:
            continue
        left, prints = list(entry["fingerprints"]), []
        for mark in change["fingerprints"]:
            if mark in left:
                left.remove(mark)
                prints.append(mark)
        if prints:
            out.append(dict(change, path=entry["path"], rule=entry["rule"], fingerprints=prints))
    return out


def dispose(findings, copies: dict, exceptions, expired=()) -> list[dict]:
    """Give every gated finding a disposition: copy-of, baseline, excepted, expired:<id> or new.

    An entry covers a finding only when rule, path and fingerprint match, and each listed
    fingerprint covers one finding: a changed value is new, and so is one more of the same value.
    An expired entry covers nothing; a finding that only it would cover is `expired:<id>`, not
    `new`, so that it is told apart from a finding the change brings.
    """
    def cover(finding, entries, budget):
        mark = finding.get("fingerprint")
        match = next((e for e in entries if mark and e["rule"] == finding["rule"]
                      and fnmatchcase(finding["path"], e["path"]) and mark in budget[e["id"]]), None)
        if match:
            budget[match["id"]].remove(mark)
        return match

    budget = {e["id"]: list(e["fingerprints"]) for e in exceptions}
    lapsed = {e["id"]: list(e["fingerprints"]) for e in expired}
    out = []
    for finding in sorted(findings, key=lambda f: (f["path"], f["rule"], f["line"])):
        record = {k: finding[k] for k in ("path", "line", "rule", "severity", "confidence", "persona", "fingerprint")
                  if k in finding}
        if finding["path"] in copies:
            record["disposition"] = f"copy-of:{copies[finding['path']]}"
        elif match := cover(finding, exceptions, budget):
            record["disposition"] = "baseline" if match["kind"] == "baseline" else "excepted"
            record["exception_id"] = match["id"]
        elif match := cover(finding, expired, lapsed):
            record["disposition"] = f"expired:{match['id']}"
        else:
            record["disposition"] = "new"
        out.append(record)
    return out


# ---------------------------------------------------------------- the scan

def analyse(root: Path, tools_bin: Path, py_files, action_files):
    tools = pinned_tools(ROOT)
    bandit, zizmor = tools_bin / "bandit", tools_bin / "zizmor"
    check_tool(bandit, "bandit", tools["bandit"]["version"])
    check_tool(zizmor, "zizmor", tools["zizmor"]["version"])
    findings = run_bandit(bandit, root, py_files) + run_zizmor(zizmor, root, action_files)
    return tools, findings


def tool_record(tools: dict | None) -> dict:
    if not tools:
        return {"name": "bandit+zizmor", "version": "", "sha256": ""}
    return {
        "name": "bandit+zizmor",
        "version": f"bandit {tools['bandit']['version']}; zizmor {tools['zizmor']['version']}",
        "sha256": hashlib.sha256((ROOT / REQUIREMENTS_FILE).read_bytes()).hexdigest(),
        "requirements": REQUIREMENTS_FILE,
        "components": [{"name": n, "version": t["version"], "sha256": t["sha256"]} for n, t in sorted(tools.items())],
    }


def base_result(event: str, head_sha: str, scanned_commit: str) -> dict:
    return {
        "schema": SCHEMA, "check": CHECK, "repository": REPOSITORY, "head_sha": head_sha,
        "scanned_commit": scanned_commit, "event": event,
        "scanned": {"description": "", "paths": 0, "digest": ""},
        "tool": tool_record(None), "verdict": "not_run", "reason": "", "findings": [],
        "exceptions": {"file": EXCEPTIONS_FILE, "read_from": "", "expired": [], "expired_dated_by_this_change": [],
                       "expiring_soon": [], "problems": [], "unused": [], "unused_fingerprints": {},
                       "changed_in_this_change": False, "changed_ids": []},
        "warnings": [],
    }


def load_exceptions(root: Path, base_ref: str | None, today: dt.date) -> dict:
    """The exceptions that apply to this scan, as a dict.

    On a pull request (base_ref given) they are read from the base commit, as the secret scan
    (#287) reads its policy, so a change cannot except its own findings: an entry or fingerprint
    it adds takes effect once merged. The change's copy can only narrow the base's entries (see
    narrowed()). Only when the base has no exceptions file yet (the change that introduces this
    check) is the change's own copy used, and read_from says so. The problems are those of the
    change's copy, the file main will hold after the merge: a malformed, too-distant or expired
    entry in it fails here, and an entry of the base that the change removes does not.

    Keys: entries (those that apply), lapsed (those that would apply but have expired: they cover
    nothing), problems, read_from, changed (ids added or changed), expired (ids of the change's copy
    whose date has passed, one problem each, last) and dated_here (of those, the ids whose date the
    change wrote: the base lists no entry with that id, or another date; any other expired entry
    expired because the date passed, whatever else the change did to it).
    """
    path = root / EXCEPTIONS_FILE
    head = path.read_text(encoding="utf-8") if path.is_file() else None
    base = base_text(root, base_ref, EXCEPTIONS_FILE) if base_ref is not None else None
    head_entries, problems = parse_exceptions(head, today, keep_expired=True)
    applying, prefix, changed = head_entries, "", []
    if base_ref is None:
        read_from, dated_here = "working tree", set()
    elif base is None:
        read_from, changed = "working tree (the base has none)", changed_exceptions(head, None)
        dated_here = {e["id"] for e in head_entries}
    else:
        base_entries, _ = parse_exceptions(base, today, keep_expired=True)
        base_dates = {e["id"]: e["expires"] for e in base_entries}
        read_from, changed = f"base {base_ref}, narrowed by this change's copy", changed_exceptions(head, base)
        applying, prefix = narrowed(base_entries, head_entries), CHANGE_COPY
        dated_here = {e["id"] for e in head_entries if base_dates.get(e["id"]) != e["expires"]}
    expired = [e for e in head_entries if e["expires"] < today]
    problems = [f"{prefix}{p}" for p in problems] + [f"{prefix}{expired_problem(e['id'], e['expires'])}"
                                                      for e in expired]
    return {
        "entries": [e for e in applying if e["expires"] >= today],
        "lapsed": [e for e in applying if e["expires"] < today],
        "problems": problems, "read_from": read_from, "changed": changed,
        "expired": [e["id"] for e in expired],
        "dated_here": [e["id"] for e in expired if e["id"] in dated_here],
    }



def scan_repository(root: Path, tools_bin: Path, base_ref: str | None, today: dt.date, event: str,
                    head_sha: str | None) -> dict:
    scanned_commit = git(root, "rev-parse", "HEAD").stdout.decode().strip() or "unknown"
    result = base_result(event, head_sha or scanned_commit, scanned_commit)
    try:
        files = tracked_files(root)
        head_scope = parse_scope((root / SCOPE_FILE).read_text(encoding="utf-8"), SCOPE_FILE)
        base_scope = None
        if base_ref:
            text = base_text(root, base_ref, SCOPE_FILE)
            base_scope = parse_scope(text, f"{SCOPE_FILE} at the base") if text is not None else None
        py_files, action_files, narrowed = select(files, head_scope, base_scope)
        result["scope"] = {"file": SCOPE_FILE, "base_ref": base_ref,
                           "base_scope": "read" if base_scope else ("absent" if base_ref else "not compared"),
                           "patterns_kept_from_base": narrowed}
        copies = generated_copies(root, py_files)
        scanned = py_files + action_files
        result["scanned"] = {
            "description": f"{len(py_files)} Python files by Bandit ({len(copies)} of them byte-identical "
                           f"shipped copies) and {len(action_files)} workflow/action files by zizmor, "
                           f"selected by {SCOPE_FILE} from git ls-files",
            "paths": len(scanned), "python": len(py_files), "actions": len(action_files), "copies": len(copies),
            "digest": manifest_digest(root, scanned),
        }
        loaded = load_exceptions(root, base_ref, today)
        exceptions, problems = loaded["entries"], loaded["problems"]
        soon = expiring_soon(exceptions, today)
        result["exceptions"].update({
            "read_from": loaded["read_from"],
            "expired": loaded["expired"],
            "expired_dated_by_this_change": loaded["dated_here"],
            "expiring_soon": soon,
            "problems": problems,
            "changed_in_this_change": bool(loaded["changed"]),
            "changed_ids": loaded["changed"],
        })
        result["warnings"] = [f"exception {item['id']} expires on {item['expires']}: from the day after, every "
                              f"run fails until it is reviewed and its date moved, or it is removed"
                              for item in soon]
        tools, raw = analyse(root, tools_bin, py_files, action_files)
        result["tool"] = tool_record(tools)
    except NotRun as reason:
        result["verdict"], result["reason"] = "not_run", str(reason)
        return result
    except OSError as error:
        result["verdict"], result["reason"] = "not_run", f"could not read {error.filename or 'a file'}"
        return result
    return finish(result, raw, copies, exceptions, problems, loaded["lapsed"])


def expiry_guidance(expired, dated_here, other_failures: bool) -> str:
    """Who acts on a failure that an expired exception causes, and how.

    An entry whose date the change did not write expired because the date passed, not because of
    the change: the contributor is told so, of that entry alone. That updating from main then
    passes is said only when nothing else fails (other_failures: a new finding, another
    exception problem, or a past date the change wrote). An entry the change itself gave a past
    date is the change's.
    """
    inherited = [i for i in expired if i not in dated_here]
    edited = [i for i in expired if i in dated_here]
    out = []
    if inherited:
        text = (f"exception(s) {', '.join(inherited)} expired because the date passed, not because of the change "
                f"under test. A maintainer reviews each again and renews it (moves its date) or removes it, in a "
                f"pull request of its own, or the finding is fixed; ")
        out.append(text + ("that does not clear the other failures reported here, which are this change's own"
                           if other_failures else
                           "once that is merged, a pull request branch updated from main passes this again"))
    if edited:
        out.append(f"this change lists exception(s) {', '.join(edited)} with a date that has passed: give each a "
                   f"date at most {MAX_EXCEPTION_DAYS} days ahead after a new review, or remove it")
    return "; ".join(out)


def finish(result: dict, raw, copies, exceptions, problems, lapsed=()) -> dict:
    gate = [f for f in raw if gated(f)]
    below = {}
    for f in raw:
        if not gated(f):
            below[f["rule"]] = below.get(f["rule"], 0) + 1
    result["below_gate"] = dict(sorted(below.items()))
    result["findings"] = dispose(gate, copies, exceptions, lapsed)
    used = {}
    for f in result["findings"]:
        if f.get("exception_id"):
            used[f["exception_id"]] = used.get(f["exception_id"], 0) + 1
    result["exceptions"]["unused"] = sorted(e["id"] for e in exceptions if e["id"] not in used)
    # Fingerprints that matched no finding: a fixed or changed finding whose entry still lists it.
    result["exceptions"]["unused_fingerprints"] = {
        e["id"]: len(e["fingerprints"]) - used[e["id"]] for e in exceptions
        if e["id"] in used and len(e["fingerprints"]) > used[e["id"]]}
    new = [f for f in result["findings"] if f["disposition"] == "new"]
    uncovered = [f for f in result["findings"] if f["disposition"].startswith("expired:")]
    reasons = []
    if new:
        reasons.append(f"{len(new)} new finding(s) at or above the gate")
    if uncovered:
        reasons.append(f"{len(uncovered)} finding(s) at or above the gate whose exception expired")
    if problems:
        reasons.append(f"{len(problems)} exception problem(s): " + "; ".join(problems))
    ex = result["exceptions"]
    if ex["expired"]:
        # load_exceptions() gives each expired id exactly one problem, so any more are other problems.
        other = bool(new) or len(problems) > len(ex["expired"]) or bool(ex["expired_dated_by_this_change"])
        reasons.append(expiry_guidance(ex["expired"], ex["expired_dated_by_this_change"], other))
    result["verdict"] = "failed" if reasons else "passed"
    result["reason"] = "; ".join(reasons) if reasons else (
        f"no new finding at or above the gate in {result['scanned']['paths']} files")
    return result


# ---------------------------------------------------------------- fixtures

def scan_fixture(tools_bin: Path, name: str) -> dict:
    base = ROOT / FIXTURES
    files = sorted(p.relative_to(base).as_posix() for p in (base / name).rglob("*") if p.is_file())
    py_files = [f for f in files if f.endswith(".py")]
    action_files = [f for f in files if f.endswith((".yml", ".yaml"))]
    result = base_result("local", "fixture", "fixture")
    result["fixture"] = name
    try:
        result["scanned"] = {"description": f"fixture {FIXTURES}/{name}", "paths": len(py_files + action_files),
                             "python": len(py_files), "actions": len(action_files),
                             "digest": manifest_digest(base, py_files + action_files)}
        tools, raw = analyse(base, tools_bin, py_files, action_files)
        result["tool"] = tool_record(tools)
    except NotRun as reason:
        result["verdict"], result["reason"] = "not_run", str(reason)
        return result
    return finish(result, raw, {}, [], [])


def fixture_check(tools_bin: Path) -> tuple[dict, list[str]]:
    """(record, lines): whether the clean fixture passes and the flagged one fails with every rule.

    The record goes into the repository result as `self_test`, so that a gate reading only the
    result sees when the tools stopped detecting what they should.
    """
    expected = yaml.safe_load((ROOT / FIXTURES / "expected.yaml").read_text(encoding="utf-8"))
    lines, problems = [], []
    clean = scan_fixture(tools_bin, "clean")
    lines.append(f"clean: {clean['verdict']} ({clean['reason']})")
    for f in clean["findings"]:
        lines.append(f"  {f['path']}:{f['line']} {f['rule']} {f['disposition']}")
    if clean["verdict"] != "passed" or not clean["scanned"].get("python") or not clean["scanned"].get("actions"):
        problems.append("the clean fixture must pass with at least one Python and one workflow file")
    flagged = scan_fixture(tools_bin, "flagged")
    lines.append(f"flagged: {flagged['verdict']} ({flagged['reason']})")
    found = {(f["path"], f["rule"]) for f in flagged["findings"] if f["disposition"] == "new"}
    for f in flagged["findings"]:
        lines.append(f"  {f['path']}:{f['line']} {f['rule']} {f['disposition']}")
    want = {(e["path"], e["rule"]) for e in expected["flagged"]}
    if flagged["verdict"] != "failed":
        problems.append("the flagged fixture must fail")
    missing = sorted(want - found)
    for path, rule in missing:
        problems.append(f"expected {rule} in {path} was not reported")
    lines += [f"FAIL: {p}" for p in problems]
    # A fixture that could not be analysed (a tool missing, of another version, crashing) is
    # reported by that reason alone, the tool first, not by the list of rules it then missed.
    not_run = next((r["reason"] for r in (clean, flagged) if r["verdict"] == "not_run"), "")
    record = {
        "fixtures": FIXTURES,
        "verdict": "failed" if problems else "passed",
        "clean": clean["verdict"],
        "flagged": flagged["verdict"],
        "missing": [{"path": path, "rule": rule} for path, rule in missing],
        "reason": (f"the fixtures were not analysed: {not_run}" if not_run else "; ".join(problems)) if problems
        else f"the clean fixture passed and the flagged fixture failed with all {len(want)} expected rules",
    }
    if not_run:
        record["not_run_reason"] = not_run
    return record, lines


def self_test(tools_bin: Path) -> tuple[int, list[str]]:
    record, lines = fixture_check(tools_bin)
    return (0 if record["verdict"] == "passed" else 1), lines


def apply_self_test(result: dict, record: dict) -> dict:
    """Record the fixture self-test in the result; when it did not hold, the result is not_run."""
    result["self_test"] = record
    if record["verdict"] != "passed" and result["verdict"] == "not_run":
        # The repository scan names what is missing (the tool first); the fixtures add nothing new
        # when they stopped for the same reason.
        if record.get("not_run_reason") == result["reason"]:
            result["reason"] += "; the fixture self-test could not run either"
        else:
            result["reason"] += f"; the fixture self-test did not hold either ({record['reason']})"
    elif record["verdict"] != "passed":
        result["reason"] = (f"the fixture self-test did not hold ({record['reason']}), so this result cannot show "
                            f"that the tools still detect what they should; the repository scan alone was "
                            f"{result['verdict']}: {result['reason']}")
        result["verdict"] = "not_run"
    return result


# ---------------------------------------------------------------- output

def summary(result: dict) -> str:
    out = [f"## Static security analysis: {result['verdict']}", "", result["reason"], "",
           f"Scanned: {result['scanned'].get('description', '')} ({result['scanned'].get('digest', '')})", ""]
    if "self_test" in result:
        out += [f"Fixture self-test: {result['self_test']['verdict']} ({result['self_test']['reason']})", ""]
    out += [f"Warning: {w}" for w in result.get("warnings", [])] + ([""] if result.get("warnings") else [])
    if result["findings"]:
        # The fingerprint of a new finding is what an exception for it would list.
        out += ["| path | line | rule | disposition | fingerprint |", "| --- | --- | --- | --- | --- |"]
        out += [f"| {f['path']} | {f['line']} | {f['rule']} | {f['disposition']} | "
                f"{(f.get('fingerprint') or '') if f['disposition'] == 'new' else ''} |" for f in result["findings"]]
    ex = result["exceptions"]
    if ex.get("read_from"):
        out += ["", f"Exceptions read from: {ex['read_from']}"]
    if ex.get("changed_ids"):
        out += ["", f"Exceptions added or changed in this change (an added entry or fingerprint applies once "
                    f"merged; a removal, a narrowing or a new date applies now): {', '.join(ex['changed_ids'])}"]
    if ex.get("unused"):
        out += ["", f"Exceptions that matched nothing: {', '.join(ex['unused'])}"]
    if ex.get("unused_fingerprints"):
        out += ["", "Exceptions with fingerprints that matched nothing: "
                + ", ".join(f"{k} ({v})" for k, v in sorted(ex["unused_fingerprints"].items()))]
    return "\n".join(out) + "\n"


def real_today() -> dt.date:
    """The only read of the real date: main() uses it when no --today is given."""
    return dt.datetime.now(dt.timezone.utc).date()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("scan", "self-test"))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--tools-bin", type=Path, default=Path(sys.executable).parent,
                        help="directory holding the pinned bandit and zizmor (default: this Python's bin)")
    parser.add_argument("--base-ref",
                        help="on a pull request: the base commit whose scope is kept and whose exceptions apply")
    parser.add_argument("--head-sha", help="the commit the result is about (default: HEAD)")
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", "local"))
    parser.add_argument("--output", type=Path, default=Path("security-result.json"))
    parser.add_argument("--today", type=dt.date.fromisoformat,
                        help="the date exceptions expire against (default: today in UTC; tests pass a fixed one)")
    args = parser.parse_args(argv)
    if args.today is None:
        args.today = real_today()
    args.tools_bin = args.tools_bin.absolute()
    if yaml is None:
        result = base_result(args.event, args.head_sha or "unknown", "unknown")
        result["reason"] = "PyYAML is missing: run this with the Python of the pinned tools venv"
        if args.mode == "scan":
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(summary(result))
        return 2
    if args.mode == "self-test":
        code, lines = self_test(args.tools_bin)
        print("\n".join(lines))
        print("self-test: " + ("passed" if code == 0 else "FAILED"))
        return code
    # The fixtures run first and their outcome is part of the result: a scan whose tools no longer
    # flag the flagged fixture is not a pass, whatever the repository scan found.
    record, lines = fixture_check(args.tools_bin)
    print("Fixture self-test:\n" + "\n".join(lines) + "\n")
    result = scan_repository(args.root.resolve(), args.tools_bin, args.base_ref, args.today, args.event,
                             args.head_sha)
    apply_self_test(result, record)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    text = summary(result)
    print(text)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for warning in result["warnings"]:
            # Escaped as GitHub's workflow commands require, so an id cannot start a command of its own.
            message = warning.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::warning title=Static check exception expires soon::{message}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(text)
    return {"passed": 0, "failed": 1}.get(result["verdict"], 2)


if __name__ == "__main__":
    sys.exit(main())
