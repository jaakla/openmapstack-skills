#!/usr/bin/env python3
"""Scan pull-request commits and release payloads for secrets with a pinned gitleaks.

`scan` hands gitleaks the commits of a change (--commits BASE..HEAD, merge
commits included), a built payload (--payload LABEL=DIR, archives unpacked) or
the tracked files of a work tree (--tree LABEL=DIR), and writes
security-result.json (openmapstack-security-result/v1). `selftest` proves the
scanner still detects: a clean fixture passes and a generated synthetic
credential fails. `fingerprints` prints the line fingerprints a reviewed
exception needs; `vendor-config` rebuilds the scanner config from gitleaks'
default rules.

Nothing here prints or stores a value. gitleaks runs with --redact, its own
report stays in a private temporary directory, and only path, rule and
disposition reach the result and the log. The scanned files are read, never
executed. docs/maintainers/security-secrets.md describes the check.
"""
from __future__ import annotations

import os
import sys

# This file is named after its check. Run as a script, its folder comes first on
# sys.path, where it would shadow the standard library's `secrets` module.
if sys.path and os.path.realpath(sys.path[0] or ".") == os.path.dirname(os.path.realpath(__file__)):
    del sys.path[0]

import argparse
import contextlib
from dataclasses import dataclass, field
import datetime as dt
import fnmatch
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import random
import re
import shutil
import string
import subprocess
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "openmapstack-security-result/v1"
EXCEPTIONS_SCHEMA = "openmapstack-security-exceptions/v1"
CHECK = "secrets"
REPOSITORY = "jaakla/openmapstack-skills"
# Kept in step with scripts/ci/install-gitleaks.sh by tests/test_security_secrets.py.
GITLEAKS_VERSION = "8.30.1"
GITLEAKS_SHA256 = "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"
# The gitleaks binary inside that archive; checked before every run.
GITLEAKS_BINARY_SHA256 = "88f91962aa2f93ac6ab281d553b9e125f5197bbbce38f9f2437f7299c32e5509"
# gitleaks' default rules at that version (config/gitleaks.toml at tag v8.30.1),
# which security/secrets/scanner.toml vendors without the global path allowlist.
GITLEAKS_CONFIG_SHA256 = "e163e53b9e7e8a8511e77271e2b323ed057759542a6d988258afe3a1fa329caf"
CONFIG_OFF = "#OMS-OFF "
CONFIG_HEADER_END = "# ---- end of the OpenMapStack header; gitleaks' file follows ----\n"
CONFIG_PATH = "security/secrets/scanner.toml"
EXCEPTIONS_PATH = "security/secrets/exceptions.yaml"
CLEAN_FIXTURE = "tests/fixtures/security/secrets/clean"
FLAGGED_FIXTURE = "tests/fixtures/security/secrets/flagged"
SYNTHETIC_PLACEHOLDER = "@SYNTHETIC_GITHUB_TOKEN@"
# About six months; a longer exception is refused.
MAX_EXCEPTION_DAYS = 184
# An exception this close to its expiry is reported as a warning: on the day
# after it expires every scan fails, releases included.
EXPIRY_WARNING_DAYS = 30
# gitleaks exits 1 on its own errors too, so a leak gets a code of its own.
LEAK_EXIT = 3
# Our own rule: a file gitleaks would read as an ignore list, or skip by name.
SCANNER_FILE_RULE = "openmapstack-scanner-ignore-file"
# Unpacking limits: past these the payload is not scanned, and the result says so.
MAX_ARCHIVE_DEPTH = 3
MAX_UNPACKED_BYTES = 4 * 1024 ** 3
MAX_STAGED_FILES = 200_000
# Office and other formats that are zip files inside are unpacked too.
ZIP_SUFFIXES = (".zip", ".whl", ".qgz", ".jar", ".egg", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp",
                ".kmz", ".epub")
TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
GZIP_SUFFIXES = (".gz",)
# Generated copies (scripts/sync_skill_assets.py): the installed templates,
# examples and schemas of every skill, and shared references outside the
# generalist skill. A finding in one of them is reported at its source.
COPY_PATTERNS = (
    re.compile(r"^skills/[^/]+/(?:examples|templates|schemas)/"),
    re.compile(r"^skills/(?!open-map-stack/)[^/]+/references/"),
)
LABEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
EXCEPTION_ID = re.compile(r"[a-z0-9][a-z0-9-]*")
SHA = re.compile(r"[0-9a-f]{40}")
FINGERPRINT = re.compile(r"[0-9a-f]{64}")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
# Control characters (line breaks included), Unicode line separators and the
# surrogates that undecodable file-name bytes become.
UNPRINTABLE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")
SECURITY_STEPS = 'SECURITY.md, "When a credential has leaked"'
# Said wherever an expired exception fails a scan: the date passed, the scanned change did not cause it.
# Its subject is the expired exceptions alone, so it never covers a new finding reported beside it.
EXPIRED_STEPS = (f"The expired exception(s) are not caused by the change being scanned: their review date in "
                 f"{EXCEPTIONS_PATH} has passed. A maintainer renews each one (reviews it again and moves its "
                 "date) or removes it, in a pull request of its own, or fixes the excepted finding. That pull "
                 "request's own scan still fails, as it reads the base: a maintainer merges it on review. Then "
                 "main passes, and another pull request passes once it is updated from main (merge or rebase); "
                 "a re-run alone does not")
# Said when the change's own edit of the exceptions file is invalid on the day of the scan.
OWN_STEPS = ("This is the change's own edit: in this change, give each entry it adds or edits an expiry from "
             "today to at most six months ahead, or undo the edit")


class NotRun(Exception):
    """The scan could not give a result that can be trusted."""


@dataclass(frozen=True)
class Raw:
    """One finding, reduced to what may be kept: no value, no snippet."""

    display: str
    repo_path: str | None
    content: str
    in_archive: bool
    rule: str
    line: int
    column: int
    own: bool = False  # the scanned file is the repository file itself, not a copy of it
    fingerprint: str | None = None  # line_fingerprint() of the finding's lines; never printed
    commit: str | None = None  # the commit whose version of the file holds the finding, when known


@dataclass
class Policy:
    config: bytes
    exceptions: list[dict]
    problems: list[str]
    expired: list[str]
    changed: bool
    origin: str
    # The expired entries themselves: a finding they matched is reported as `expired`, not as new.
    lapsed: list[dict] = field(default_factory=list)
    # What the change's own edit of exceptions.yaml gets wrong on the day of the scan (_change_edits).
    own: list[str] = field(default_factory=list)


@dataclass
class Target:
    description: str
    paths: int
    manifest: list[tuple[str, str]]
    raws: list[Raw] = field(default_factory=list)


# -- small helpers -----------------------------------------------------------

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_digest(entries: list[tuple[str, str]]) -> str:
    """sha256 over sorted "name<TAB>sha256" lines; publish.yml recomputes it for dist/."""
    text = "".join(f"{name}\t{sha}\n" for name, sha in sorted(entries))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=check)


def is_generated_copy(path: str) -> bool:
    return any(pattern.match(path) for pattern in COPY_PATTERNS)


def printable(text: str) -> str:
    """Text safe for one log line: each control character, line break or stray surrogate as an escape.

    File names come from the change, so a name with a line break could
    otherwise print a forged log line or workflow command (`::error::`).
    """
    return UNPRINTABLE.sub(lambda match: f"\\x{ord(match.group()):02x}" if ord(match.group()) < 0x100
                           else f"\\u{ord(match.group()):04x}", text)


def masked(text: str) -> str:
    """Last lines of tool output, with every token-like run masked."""
    lines = [line for line in text.splitlines() if line.strip()][-4:]
    return " | ".join(re.sub(r"[A-Za-z0-9+/=_\-]{16,}", "<masked>", line)[:240] for line in lines)


def scanner_file(path: str) -> bool:
    """A file that would steer gitleaks where someone runs it plainly: .gitleaksignore, or a gitleaks.toml.

    This scan reads neither (its config is explicit and comes from the base),
    and its own config no longer skips paths that contain gitleaks.toml, but
    such a file in a payload or a change is reported so that a reviewer sees it.
    """
    name = path.rsplit("/", 1)[-1]
    return name == ".gitleaksignore" or "gitleaks.toml" in path


def line_fingerprint(content: bytes, rule: str, start: int, end: int) -> str | None:
    """sha256 over the rule and the finding's whole lines (start..end, 1-based), trimmed.

    An exception names these, so it covers one reviewed line and nothing else:
    a new value, or a changed value on that line, gives another fingerprint.
    It is a one-way hash of a line, never the line; it is computed here, never
    printed by `scan`, and None when the lines cannot be found (then no
    exception applies).
    """
    lines = content.split(b"\n")
    if start < 1 or end < start or end > len(lines):
        return None
    text = b"\n".join(line.rstrip(b"\r") for line in lines[start - 1:end]).strip()
    return hashlib.sha256(b"openmapstack-secrets-line/v1\0" + rule.encode() + b"\0" + text).hexdigest()


def vendor_config(upstream: bytes) -> bytes:
    """security/secrets/scanner.toml from gitleaks' config/gitleaks.toml at the pinned version.

    The one change: the global allowlist's `paths` (lock files, node_modules,
    images, office files, dist-info, ...) are commented out, so every file is
    read. unvendor_config() undoes it byte for byte; a test holds that.
    """
    if hashlib.sha256(upstream).hexdigest() != GITLEAKS_CONFIG_SHA256:
        raise SystemExit(f"that is not gitleaks {GITLEAKS_VERSION}'s config/gitleaks.toml (sha256 differs)")
    lines = upstream.decode("utf-8").splitlines(keepends=True)
    out, state = [], "before"
    for line in lines:
        if state == "before" and line.startswith("[allowlist]"):
            state = "global"
        elif state == "global" and line.startswith("paths = ["):
            state = "paths"
        elif state == "global" and line.startswith("["):
            raise SystemExit("the global allowlist has no paths list; review the vendoring")
        if state == "paths":
            out.append(CONFIG_OFF + line)
            if line.rstrip() == "]":
                state = "done"
            continue
        out.append(line)
    if state != "done":
        raise SystemExit("the global allowlist's paths list was not found; review the vendoring")
    header = (
        "# OpenMapStack secret scan: gitleaks' default rules for the pinned version\n"
        f"# (gitleaks {GITLEAKS_VERSION}, config/gitleaks.toml, sha256 {GITLEAKS_CONFIG_SHA256}).\n"
        "# Written by `python scripts/security/secrets.py vendor-config <that file>`; do not edit.\n"
        "#\n"
        "# The one change: the global allowlist's `paths` are commented out with\n"
        f"# '{CONFIG_OFF.strip()}', so lock files, node_modules, images, office files and\n"
        "# the rest are read like any file. tests/test_security_secrets.py checks that\n"
        "# removing this header and those markers gives gitleaks' file byte for byte.\n"
        "# A reviewed exception belongs in exceptions.yaml beside this file, never here.\n"
        "# On a pull request the scanner reads this file from the base branch. The name\n"
        "# avoids 'gitleaks.toml', which the upstream allowlist skips.\n"
    )
    return (header + CONFIG_HEADER_END + "".join(out)).encode("utf-8")


def unvendor_config(vendored: bytes) -> bytes:
    text = vendored.decode("utf-8")
    _, marker, body = text.partition(CONFIG_HEADER_END)
    if not marker:
        raise ValueError("scanner.toml has no OpenMapStack header")
    return "".join(line[len(CONFIG_OFF):] if line.startswith(CONFIG_OFF) else line
                   for line in body.splitlines(keepends=True)).encode("utf-8")


def synthetic_token() -> str:
    """A fresh value in GitHub's token format, built from parts and never stored."""
    alphabet = string.ascii_letters + string.digits
    return "gh" + "p_" + "".join(random.SystemRandom().choice(alphabet) for _ in range(36))


# -- policy: scanner config and exceptions -----------------------------------

def _policy_bytes(repo: Path, ref: str | None, relative: str) -> tuple[bytes | None, bytes | None]:
    """(bytes at ref, bytes in the working tree); None where absent."""
    local = repo / relative
    tree = local.read_bytes() if local.is_file() else None
    if ref is None:
        return None, tree
    shown = git(repo, "show", f"{ref}:{relative}", check=False)
    return (shown.stdout if shown.returncode == 0 else None), tree


def parse_exceptions(text: bytes, today: dt.date) -> tuple[list[dict], list[str], list[str]]:
    """(accepted entries, problems, ids of the expired entries) of exceptions.yaml on the day `today`."""
    accepted, problems, lapsed = _exception_entries(text, today)
    return accepted, problems, [entry["id"] for entry in lapsed]


def _exception_entries(text: bytes, today: dt.date) -> tuple[list[dict], list[str], list[dict]]:
    """(accepted entries, problems, expired entries): an expired entry is valid but no longer applies."""
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - CI installs security/secrets/requirements.txt
        raise NotRun("PyYAML is not installed; install security/secrets/requirements.txt") from exc
    try:
        data = yaml.safe_load(text.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError):
        return [], [f"{EXCEPTIONS_PATH} is not readable YAML"], []
    problems: list[str] = []
    if not isinstance(data, dict) or data.get("schema") != EXCEPTIONS_SCHEMA or data.get("check") != CHECK:
        return [], [f"{EXCEPTIONS_PATH} must have schema {EXCEPTIONS_SCHEMA} and check {CHECK}"], []
    entries = data.get("exceptions") or []
    if not isinstance(entries, list):
        return [], [f"{EXCEPTIONS_PATH}: exceptions must be a list"], []
    accepted: list[dict] = []
    expired: list[dict] = []
    seen: set[str] = set()
    allowed = {"id", "path", "rule", "fingerprints", "reason", "expires"}
    for index, entry in enumerate(entries):
        where = f"exception {index + 1}"
        if not isinstance(entry, dict):
            problems.append(f"{where} is not a mapping")
            continue
        ident = entry.get("id")
        if isinstance(ident, str) and EXCEPTION_ID.fullmatch(ident):
            where = f"exception {ident}"
        else:
            problems.append(f"{where}: id must be lower-case words joined by hyphens")
            continue
        if ident in seen:
            problems.append(f"{where}: duplicate id")
            continue
        seen.add(ident)
        unknown = set(entry) - allowed
        if unknown:
            problems.append(f"{where}: unknown keys {sorted(unknown)}")
            continue
        if not all(isinstance(entry.get(key), str) and entry[key].strip() for key in ("path", "rule", "reason")):
            problems.append(f"{where}: path, rule and reason are required")
            continue
        prints = entry.get("fingerprints")
        if not isinstance(prints, list) or not prints or not all(
                isinstance(item, str) and FINGERPRINT.fullmatch(item) for item in prints):
            problems.append(f"{where}: fingerprints must list the reviewed lines' fingerprints "
                            "(64 hex characters each; `secrets.py fingerprints FILE` prints them)")
            continue
        expires = entry.get("expires")
        if isinstance(expires, str):
            try:
                expires = dt.date.fromisoformat(expires)
            except ValueError:
                expires = None
        if not isinstance(expires, dt.date) or isinstance(expires, dt.datetime):
            problems.append(f"{where}: expires must be a date (YYYY-MM-DD)")
            continue
        reviewed = {"id": ident, "path": entry["path"], "rule": entry["rule"],
                    "fingerprints": sorted(set(prints)), "expires": expires.isoformat()}
        if expires < today:
            expired.append(reviewed)
            continue
        if (expires - today).days > MAX_EXCEPTION_DAYS:
            problems.append(f"{where}: expires more than six months ahead ({expires.isoformat()})")
            continue
        accepted.append(reviewed)
    return accepted, problems, expired


def _change_edits(repo: Path, since: str, today: dt.date) -> tuple[list[str], set[str]]:
    """(what is wrong, ids it dates in the past) in the working tree's exceptions.yaml that `since`'s copy lacks.

    The working tree is the change; `since` is what it changes (a pull request's
    base, or the first commit of a pushed range). Its copy is parsed on the real
    date, so a past or too distant expiry fails the change that wrote it. An
    entry the change left with the date `since` gave it is not the change's
    doing: if it has expired, the calendar caused that, and it is reported as
    expired. Nothing is attributed when `since` is not in the clone.
    """
    if git(repo, "cat-file", "-e", f"{since}^{{commit}}", check=False).returncode != 0:
        return [], set()
    before, tree = _policy_bytes(repo, since, EXCEPTIONS_PATH)
    if tree is None:
        return ([f"the change removes {EXCEPTIONS_PATH}, which every scan reads (an empty list is valid)"]
                if before is not None else []), set()
    if tree == before:
        return [], set()
    _, problems, lapsed = _exception_entries(tree, today)
    old_problems: list[str] = []
    old_dates: set[tuple[str, str]] = set()
    if before is not None:
        old_accepted, old_problems, old_lapsed = _exception_entries(before, today)
        old_dates = {(entry["id"], entry["expires"]) for entry in old_accepted + old_lapsed}
    past = [entry for entry in lapsed if (entry["id"], entry["expires"]) not in old_dates]
    own = [problem for problem in problems if problem not in old_problems]
    own += [f"exception {entry['id']}: expires {entry['expires']}, already past on {today.isoformat()}"
            for entry in past]
    return own, {entry["id"] for entry in past}


def load_policy(repo: Path, ref: str | None, today: dt.date, since: str | None = None) -> Policy:
    """Read the scanner config and exceptions from `ref` (a pull request's base) when given.

    A pull request cannot loosen the scan of itself: its own copies of the two
    files are only compared, to report that it changes them. Only when the base
    has no policy yet (the change that introduces this check) is the working
    tree's copy used, and the result says so.

    The change's own exceptions.yaml is also checked on `today`, against `ref`
    or, without one, against `since` (a pushed range's first commit): what it
    gets wrong is the change's (Policy.own), never reported as an expiry it did
    not cause.
    """
    if ref is not None and git(repo, "cat-file", "-e", f"{ref}^{{commit}}", check=False).returncode != 0:
        raise NotRun(f"policy commit {ref} is not in this clone; fetch it before scanning")
    contents: dict[str, bytes] = {}
    changed = False
    origins = []
    for relative in (CONFIG_PATH, EXCEPTIONS_PATH):
        at_ref, tree = _policy_bytes(repo, ref, relative)
        if at_ref is not None:
            contents[relative] = at_ref
            changed = changed or tree != at_ref
            origins.append("base")
        elif tree is not None:
            contents[relative] = tree
            changed = changed or ref is not None
            origins.append("working tree" if ref is None else "working tree (the base has none)")
        else:
            raise NotRun(f"{relative} is missing")
    origin = origins[0] if len(set(origins)) == 1 else ", ".join(origins)
    if ref is not None and origin == "base":
        origin = f"base {ref}"
    exceptions, problems, lapsed = _exception_entries(contents[EXCEPTIONS_PATH], today)
    policy = Policy(contents[CONFIG_PATH], exceptions, problems, [entry["id"] for entry in lapsed], changed, origin,
                    lapsed)
    since = ref if ref is not None else since
    if since is not None:
        policy.own, own_expired = _change_edits(repo, since, today)
        if origins[1] != "base":
            # The exceptions in force are the change's own copy: what it got wrong is said once, as its own.
            policy.problems = [problem for problem in policy.problems if problem not in policy.own]
            policy.expired = [ident for ident in policy.expired if ident not in own_expired]
    return policy


def scanner_config(repo: Path) -> bytes:
    """The working tree's scanner config, for the commands that need no exceptions (and so no date)."""
    path = repo / CONFIG_PATH
    if not path.is_file():
        raise NotRun(f"{CONFIG_PATH} is missing")
    return path.read_bytes()


# -- gitleaks ---------------------------------------------------------------

def find_gitleaks(explicit: str | None, work: Path, expected_sha256: str = GITLEAKS_BINARY_SHA256) -> tuple[str, str]:
    """Copy gitleaks into the private work directory, check its sha256 and version, and return (copy, sha256).

    The copy is what runs, so the binary that was measured is the binary that
    scans: another step of the job cannot swap it in between.
    """
    candidate = explicit or os.environ.get("OPENMAPSTACK_GITLEAKS") or shutil.which("gitleaks")
    if not candidate or not Path(candidate).is_file():
        raise NotRun(f"gitleaks is not installed (looked for {candidate or 'gitleaks on PATH'}); "
                     "run scripts/ci/install-gitleaks.sh")
    copy = work / "gitleaks-bin"
    copy.mkdir()
    binary = copy / "gitleaks"
    shutil.copyfile(candidate, binary)
    binary.chmod(0o500)
    measured = sha256_file(binary)
    if measured != expected_sha256:
        raise NotRun(f"gitleaks at {candidate} is not the pinned {GITLEAKS_VERSION} binary (its sha256 differs); "
                     "run scripts/ci/install-gitleaks.sh")
    try:
        version = subprocess.run([str(binary), "version"], capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NotRun(f"gitleaks at {candidate} does not start: {type(exc).__name__}") from exc
    if version != GITLEAKS_VERSION:
        raise NotRun(f"gitleaks {version or '(no version)'} found; {GITLEAKS_VERSION} is pinned")
    return str(binary), measured


def run_gitleaks(binary: str, mode: list[str], config: Path, work: Path) -> tuple[list[dict], dict]:
    """Run gitleaks with redaction and without any ignore file of the scanned tree.

    The working directory and --gitleaks-ignore-path are an empty directory,
    the source never has a .gitleaksignore at its root (a staging root or a git
    directory), the config is explicit, GITLEAKS_* variables are dropped and
    gitleaks:allow comments are ignored.
    """
    empty = work / "gitleaks-cwd"
    empty.mkdir()
    report = work / "gitleaks-report.json"
    command = [binary, *mode, "--config", str(config), "--redact", "--no-banner", "--no-color",
               "--exit-code", str(LEAK_EXIT), "--ignore-gitleaks-allow", "--gitleaks-ignore-path", str(empty),
               "--max-archive-depth", "0", "--log-level", "trace" if mode[0] == "dir" else "info",
               "--report-format", "json", "--report-path", str(report)]
    env = {key: value for key, value in os.environ.items() if not key.startswith("GITLEAKS")}
    proc = subprocess.run(command, cwd=empty, env=env, capture_output=True, text=True, errors="replace")
    log = ANSI.sub("", proc.stderr + "\n" + proc.stdout)
    if proc.returncode not in (0, LEAK_EXIT):
        raise NotRun(f"gitleaks stopped with exit code {proc.returncode}: {masked(log)}")
    if "partial scan" in log:
        raise NotRun(f"gitleaks completed only a partial scan: {masked(log)}")
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise NotRun("gitleaks wrote no readable report") from exc
    finally:
        report.unlink(missing_ok=True)
    if not isinstance(data, list) or (proc.returncode == LEAK_EXIT) != bool(data):
        raise NotRun("gitleaks' report does not agree with its exit code")
    kept = []
    for finding in data:
        try:
            kept.append({"file": str(finding["File"]), "rule": str(finding["RuleID"]),
                         "line": int(finding["StartLine"]), "end_line": int(finding["EndLine"]),
                         "column": int(finding["StartColumn"]), "commit": str(finding.get("Commit") or "")})
        except (KeyError, TypeError, ValueError) as exc:
            raise NotRun("gitleaks' report has an unexpected shape") from exc
    scanned = re.search(r"scanned ~(\d+) bytes", log)
    commits = re.search(r"(\d+) commits scanned", log)
    if scanned is None:
        raise NotRun("gitleaks did not say what it scanned")
    # At trace level gitleaks names each file it reads and each it skips.
    read = len(re.findall(r"^\S+ TRC scanning path path=", log, re.MULTILINE))
    skipped = re.findall(r"^\S+ DBG (skipping [^\n]*)$", log, re.MULTILINE)
    return kept, {"bytes": int(scanned.group(1)), "commits": int(commits.group(1)) if commits else None,
                  "read": read, "skipped": skipped}


# -- payloads: staging and unpacking -----------------------------------------

def archive_kind(name: str) -> str | None:
    lower = name.lower()
    if lower.endswith(TAR_SUFFIXES):
        return "tar"
    if lower.endswith(ZIP_SUFFIXES):
        return "zip"
    if lower.endswith(GZIP_SUFFIXES):
        return "gzip"
    return None


def safe_member(name: str, archive: str) -> str:
    name = name.replace("\\", "/")
    parts = [part for part in name.split("/") if part not in ("", ".")]
    if name.startswith("/") or re.match(r"[A-Za-z]:", name) or ".." in parts:
        raise NotRun(f"{archive} has a member outside the archive; it was not unpacked")
    return "/".join(parts)


class Stager:
    """Copy payload files under one staging root, unpacking archives on the way.

    A file is staged at LABEL/PATH; an archive member at LABEL/PATH!/MEMBER.
    gitleaks reports those staged paths, which are also the public paths.
    """

    def __init__(self, root: Path, source_index: dict[str, list[str]] | None = None):
        self.root = root
        # staged path -> (repo path, sha256, inside an archive, is the repository file itself)
        self.files: dict[str, tuple[str | None, str, bool, bool]] = {}
        self.unpacked = 0
        self.links_skipped = 0
        self.source_index = source_index or {}
        # staged path, archive members included -> the commit it was taken from (binary files of a commit range)
        self.commit_of: dict[str, str] = {}
        self._commit: str | None = None  # the commit of the file add_file() is staging

    def _target(self, display: str) -> Path:
        target = self.root / display
        if display in self.files or target.exists():
            raise NotRun(f"{display} appears twice in the payload")
        if len(self.files) >= MAX_STAGED_FILES:
            raise NotRun(f"the payload has more than {MAX_STAGED_FILES} files")
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def _repo_path(self, sha: str, own: str | None) -> str | None:
        if own is not None:
            return own
        matches = self.source_index.get(sha)
        return min(matches, key=lambda path: (is_generated_copy(path), len(path), path)) if matches else None

    def add_file(self, source: Path, display: str, repo_path: str | None, commit: str | None = None) -> str:
        """Stage SOURCE at DISPLAY; with COMMIT, every staged path it yields is recorded in commit_of."""
        sha = sha256_file(source)
        kind = archive_kind(display)
        self._commit = commit
        try:
            if kind:
                # The file's own name, which DISPLAY may prefix (COMMIT12:PATH), names a gzip member.
                self._unpack(source, display, kind, depth=1, name=PurePosixPath(repo_path or display).name)
            else:
                target = self._target(display)
                try:
                    os.link(source, target)
                except OSError:
                    shutil.copyfile(source, target)
                self.files[display] = (self._repo_path(sha, repo_path), sha, False, repo_path is not None)
                self._record_commit(display)
        finally:
            self._commit = None
        return sha

    def _record_commit(self, display: str) -> None:
        if self._commit is not None:
            self.commit_of[display] = self._commit

    def _write_member(self, stream, display: str, depth: int) -> None:
        kind = archive_kind(display)
        target = self._target(display) if not kind else None
        if kind:
            # A nested archive is unpacked from a private temporary copy.
            with tempfile.NamedTemporaryFile(dir=self.root, prefix=".nested-", delete=False) as handle:
                self._copy_limited(stream, handle, display)
                nested = Path(handle.name)
            try:
                if depth >= MAX_ARCHIVE_DEPTH:
                    raise NotRun(f"{display} nests archives deeper than {MAX_ARCHIVE_DEPTH}; it was not unpacked")
                self._unpack(nested, display, kind, depth + 1)
            finally:
                nested.unlink(missing_ok=True)
            return
        with target.open("wb") as handle:
            self._copy_limited(stream, handle, display)
        sha = sha256_file(target)
        self.files[display] = (self._repo_path(sha, None), sha, True, False)
        self._record_commit(display)

    def _copy_limited(self, stream, handle, display: str) -> None:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            self.unpacked += len(chunk)
            if self.unpacked > MAX_UNPACKED_BYTES:
                raise NotRun(f"the payload unpacks to more than {MAX_UNPACKED_BYTES} bytes (at {display})")
            handle.write(chunk)

    def _unpack(self, path: Path, display: str, kind: str, depth: int, name: str | None = None) -> None:
        try:
            if kind == "zip":
                with zipfile.ZipFile(path) as archive:
                    for info in archive.infolist():
                        if info.is_dir():
                            continue
                        if (info.external_attr >> 16) & 0o170000 == 0o120000:
                            self.links_skipped += 1
                            continue
                        member = safe_member(info.filename, display)
                        with archive.open(info) as stream:
                            self._write_member(stream, f"{display}!/{member}", depth)
            elif kind == "tar":
                with tarfile.open(path) as archive:
                    for info in archive:
                        if info.isdir():
                            continue
                        if not info.isfile():
                            self.links_skipped += 1
                            continue
                        member = safe_member(info.name, display)
                        stream = archive.extractfile(info)
                        if stream is None:
                            raise NotRun(f"cannot read {display}!/{member}")
                        with stream:
                            self._write_member(stream, f"{display}!/{member}", depth)
            else:
                member = (name or PurePosixPath(display).name)[: -len(".gz")] or "content"
                with gzip.open(path, "rb") as stream:
                    self._write_member(stream, f"{display}!/{member}", depth)
        except NotRun:
            raise
        except (OSError, EOFError, zipfile.BadZipFile, tarfile.TarError, gzip.BadGzipFile) as exc:
            raise NotRun(f"cannot unpack {display}: {type(exc).__name__}") from exc


def payload_files(directory: Path) -> list[str]:
    if directory.is_file():
        return [directory.name]
    if not directory.is_dir():
        raise NotRun(f"payload {directory} does not exist")
    files = []
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise NotRun(f"payload {directory} contains a symbolic link ({path.relative_to(directory).as_posix()})")
        if path.is_file():
            files.append(path.relative_to(directory).as_posix())
    return files


def tracked_files(tree: Path) -> tuple[list[str], int]:
    """Regular files in the git index of `tree`; symbolic links and submodules are counted, not read."""
    listed = git(tree, "ls-files", "-z", "--stage", check=False)
    if listed.returncode != 0:
        raise NotRun(f"{tree} is not a git work tree")
    files, skipped = [], 0
    for record in listed.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if not record:
            continue
        meta, path = record.split("\t", 1)
        if meta.split()[0] in ("100644", "100755"):
            if not (tree / path).is_file():
                raise NotRun(f"tracked file {path} is missing from the work tree")
            files.append(path)
        else:
            skipped += 1
    return sorted(set(files)), skipped


def source_index(root: Path) -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for path in tracked_files(root)[0]:
        index.setdefault(sha256_file(root / path), []).append(path)
    return index


# -- targets ----------------------------------------------------------------

def _staged_since(stager: Stager, before: set[str]) -> tuple[int, int]:
    """(files with content, empty files) staged since `before`; gitleaks reads exactly the first."""
    new = [name for name in stager.files if name not in before]
    full = sum(1 for name in new if (stager.root / name).stat().st_size)
    return full, len(new) - full


def stage_targets(stager: Stager, payloads: list[tuple[str, Path]], trees: list[tuple[str, Path]]) -> list[Target]:
    """Stage every payload and tree; a target's `paths` counts the files gitleaks will read."""
    targets = []
    for label, directory in payloads:
        files = payload_files(directory)
        before = set(stager.files)
        manifest = []
        for relative in files:
            source = directory if directory.is_file() else directory / relative
            manifest.append((f"{label}/{relative}", stager.add_file(source, f"{label}/{relative}", None)))
        full, empty = _staged_since(stager, before)
        note = f", {empty} empty" if empty else ""
        targets.append(Target(f"payload {label} ({len(files)} files; {full} read after unpacking{note})",
                              full, manifest))
    for label, tree in trees:
        files, skipped = tracked_files(tree)
        before = set(stager.files)
        manifest = []
        for relative in files:
            manifest.append((f"{label}/{relative}",
                             stager.add_file(tree / relative, f"{label}/{relative}", relative)))
        full, empty = _staged_since(stager, before)
        note = (f", {empty} empty" if empty else "") + (
            f", {skipped} links or submodules not read" if skipped else "")
        targets.append(Target(f"tree {label} ({len(files)} tracked files; {full} read after unpacking{note})",
                              full, manifest))
    return targets


def scan_staged(binary: str, stager: Stager, config: Path, work: Path) -> tuple[list[Raw], int]:
    """Scan the staging root; returns the findings and how many files gitleaks read.

    gitleaks names each file it reads; every staged file with content must be
    among them, so no file is counted as scanned that was skipped.
    """
    if not stager.files:
        raise NotRun("the payload has no files; nothing was scanned")
    found, stats = run_gitleaks(binary, ["dir", str(stager.root)], config, work)
    with_content = sum(1 for name in stager.files if (stager.root / name).stat().st_size)
    if stats["bytes"] == 0 and with_content:
        raise NotRun("gitleaks scanned 0 bytes of a payload that has content")
    unexpected = [line for line in stats["skipped"] if not line.startswith("skipping empty file")]
    if stats["read"] != with_content or unexpected:
        detail = f"; it says: {masked(unexpected[0])}" if unexpected else ""
        raise NotRun(f"gitleaks read {stats['read']} of the {with_content} staged files with content{detail}")
    prefix = str(stager.root) + os.sep
    raws = []
    for item in found:
        if not item["file"].startswith(prefix):
            raise NotRun("gitleaks reported a file outside the staged payload")
        display = item["file"][len(prefix):].replace(os.sep, "/")
        if display not in stager.files:
            raise NotRun("gitleaks reported a file that was not staged")
        repo_path, sha, in_archive, own = stager.files[display]
        print_ = line_fingerprint((stager.root / display).read_bytes(), item["rule"], item["line"], item["end_line"])
        raws.append(Raw(display, repo_path, sha, in_archive, item["rule"], item["line"], item["column"], own, print_,
                        stager.commit_of.get(display)))
    for display, (repo_path, sha, in_archive, own) in stager.files.items():
        if scanner_file(display.rsplit("!/", 1)[-1]):
            raws.append(Raw(display, repo_path, sha, in_archive, SCANNER_FILE_RULE, 0, 0, own,
                            commit=stager.commit_of.get(display)))
    return raws, stats["read"]


def _added_text(repo: Path, base: str, head: str) -> tuple[set[str], set[str], set[tuple[str, str]]]:
    """(commits that add text lines, paths with added text, (commit, path) of binary changes) in BASE..HEAD.

    Merge commits are diffed against each parent (-m), as gitleaks is asked to
    read them, so a value introduced while resolving a merge is seen.
    """
    out = git(repo, "log", "-m", "--format=commit %H", "--numstat", "--no-renames", "-z",
              f"{base}..{head}").stdout.decode("utf-8", "surrogateescape")
    commits: set[str] = set()
    paths: set[str] = set()
    binary: set[tuple[str, str]] = set()
    current = ""
    for record in out.split("\0"):
        record = record.lstrip("\n")
        if record.startswith("commit "):
            current = record[len("commit "):]
            continue
        fields = record.split("\t", 2)
        if len(fields) != 3:
            continue
        added, _, path = fields
        if added == "-":
            binary.add((current, path))
        elif int(added) > 0:
            commits.add(current)
            paths.add(path)
    return commits, paths, binary


def binary_blobs(repo: Path, changes: set[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """(commit, path, blob) for each binary file version a commit range adds, one per blob.

    git shows no text for these, so gitleaks' commit scan cannot read them;
    they are staged and read as files (archives unpacked), also when a later
    commit removes them. A deletion has no blob at its commit and is skipped.
    """
    blobs: dict[str, tuple[str, str]] = {}
    for commit, path in sorted(changes):
        shown = git(repo, "rev-parse", "--verify", "--quiet", f"{commit}:{path}", check=False)
        blob = shown.stdout.decode().strip()
        if shown.returncode == 0 and blob not in blobs:
            blobs[blob] = (commit, path)
    return [(commit, path, blob) for blob, (commit, path) in blobs.items()]


def stage_blobs(stager: Stager, repo: Path, blobs: list[tuple[str, str, str]], folder: Path) -> Target:
    """Stage each binary blob of a commit range at COMMIT12:PATH, as the file of PATH at that commit."""
    folder.mkdir()
    before = set(stager.files)
    manifest = []
    for commit, path, blob in blobs:
        source = folder / blob
        with source.open("wb") as handle:
            if subprocess.run(["git", "-C", str(repo), "cat-file", "blob", blob], stdout=handle).returncode:
                raise NotRun(f"cannot read the blob of {path} at {commit[:12]}")
        display = f"{commit[:12]}:{path}"
        manifest.append((f"blobs/{display}", stager.add_file(source, display, path, commit)))
        source.unlink()
    full, empty = _staged_since(stager, before)
    note = f", {empty} empty" if empty else ""
    return Target(f"binary files of the commits ({len(blobs)} blobs; {full} read after unpacking{note})",
                  full, manifest)


def scan_commits(binary: str, repo: Path, spec: str, config: Path, work: Path) -> tuple[Target, list]:
    """The text the commits add, through gitleaks' git mode; returns the target and the binary blobs to stage."""
    base, sep, head = spec.partition("..")
    if not sep or not base or not head or head.startswith("."):
        raise NotRun(f"--commits wants BASE..HEAD, got {spec!r}")
    for ref in (base, head):
        if set(ref) == {"0"} or git(repo, "cat-file", "-e", f"{ref}^{{commit}}", check=False).returncode != 0:
            raise NotRun(f"commit {ref} is not in this clone (fetch more history)")
    commits = git(repo, "rev-list", f"{base}..{head}").stdout.decode().split()
    if not commits:
        raise NotRun(f"no commits between {base} and {head}; nothing was scanned")
    adding, changed, binaries = _added_text(repo, base, head)
    gitdir = git(repo, "rev-parse", "--absolute-git-dir").stdout.decode().strip()
    # -m: merge commits are read against each parent; plain `git log -p` shows them without a diff.
    found, stats = run_gitleaks(binary, ["git", gitdir, "--log-opts", f"-m {base}..{head}"], config, work)
    if adding and not stats["commits"]:
        raise NotRun("gitleaks scanned no commits although the range adds lines")
    raws = []
    blobs: dict[str, bytes] = {}
    for item in found:
        blob = git(repo, "rev-parse", f"{item['commit']}:{item['file']}", check=False)
        blob_id = blob.stdout.decode().strip() if blob.returncode == 0 else ""
        if blob_id and blob_id not in blobs:
            blobs[blob_id] = git(repo, "cat-file", "blob", blob_id).stdout
        data = blobs.get(blob_id)
        # The same identity as a payload or tree finding (sha256 of the bytes),
        # so one value in a commit and in the wheel built from it groups as one.
        content = hashlib.sha256(data).hexdigest() if data is not None else f"{item['commit']}:{item['file']}"
        print_ = line_fingerprint(data, item["rule"], item["line"], item["end_line"]) if data is not None else None
        raws.append(Raw(item["file"], item["file"], content, False, item["rule"], item["line"], item["column"], True,
                        print_, item["commit"] or None))
    present = git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=d", f"{base}...{head}")
    for path in present.stdout.decode("utf-8", "surrogateescape").splitlines():
        if scanner_file(path):
            raws.append(Raw(path, path, f"{head}:{path}", False, SCANNER_FILE_RULE, 0, 0, True))
    blobs = binary_blobs(repo, binaries)
    note = f"; {len(blobs)} binary file versions, read as files" if blobs else ""
    description = (f"commits {base[:12]}..{head[:12]} ({len(commits)} commits, merges against each parent; "
                   f"{stats['commits']} with added lines scanned, {len(changed)} paths with added text{note})")
    return Target(description, len(changed), [(f"commits/{sha}", sha) for sha in commits], raws), blobs


# -- findings: copies and exceptions ----------------------------------------

def _rank(raw: Raw) -> tuple:
    path = raw.repo_path or raw.display
    return (raw.repo_path is None, is_generated_copy(path), raw.in_archive, len(path), path)


def _groups(raws: list[Raw]) -> list[list[Raw]]:
    """Findings that are one value: the same bytes (copies), or the same line at the same source.

    Two keys join findings: (content, rule, line, column), for identical files
    in several places; and (source path, rule, line fingerprint), for one line
    seen in a commit and in a payload built later, or twice in a merge.
    """
    parent = list(range(len(raws)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    first: dict[tuple, int] = {}
    for index, raw in enumerate(raws):
        keys = [("bytes", raw.content, raw.rule, raw.line, raw.column)]
        if raw.fingerprint is not None:
            keys.append(("line", raw.repo_path or raw.display, raw.rule, raw.fingerprint))
        for key in keys:
            if key in first:
                parent[find(index)] = find(first[key])
            else:
                first[key] = index
    groups: dict[int, list[Raw]] = {}
    for index, raw in enumerate(raws):
        groups.setdefault(find(index), []).append(raw)
    return list(groups.values())


def triage(raws: list[Raw], policy: Policy) -> tuple[list[dict], list[dict]]:
    """Report each finding once, at its source; mark the rest copy-of:<source>.

    Copies are the same bytes in several places (a synced reference, an
    installed example, a file inside a wheel, sdist or skill zip), so a finding
    in them has the same rule, line and column. The source is a repository
    path where one is known, preferring the canonical file over its copies.

    An exception covers a finding only when rule, path and the fingerprint of
    the finding's line all match a reviewed entry: a new value in an excepted
    file, or a changed value on an excepted line, is new.
    Returns (findings for the result, the primary findings with copy counts).
    """
    primaries = []
    for members in _groups(raws):
        best = min(members, key=_rank)
        source = best.repo_path or best.display
        copies = sorted({member.display for member in members
                         if member.display != source and not (member.own and member.repo_path == source)})
        prints = {member.fingerprint for member in members if member.fingerprint is not None}
        # Where to look: the line of the source finding, and the commit that holds it when one is known.
        commit = min((member.commit for member in members if member.commit), default=None,
                     key=lambda sha: (sha != best.commit, sha))
        primaries.append({"path": source, "rule": best.rule, "copies": copies, "fingerprints": prints,
                          "line": best.line, "commit": commit})
    primaries.sort(key=lambda item: (item["path"], item["rule"], item["copies"]))
    findings = []
    for primary in primaries:
        entry = {"path": primary["path"], "rule": primary["rule"], "disposition": "new"}
        # A reviewed line whose exception has expired is `expired`: it fails the scan, but it is not new.
        for disposition, entries in (("excepted", policy.exceptions), ("expired", policy.lapsed)):
            match = next((exception for exception in entries if exception["rule"] == primary["rule"]
                          and fnmatch.fnmatchcase(primary["path"], exception["path"]) and primary["fingerprints"]
                          and primary["fingerprints"] <= set(exception["fingerprints"])), None)
            if match:
                entry.update(disposition=disposition, exception_id=match["id"])
                break
        primary["disposition"] = entry["disposition"]
        del primary["fingerprints"]
        findings.append(entry)
        for copy in primary["copies"]:
            findings.append({"path": copy, "rule": primary["rule"], "disposition": f"copy-of:{primary['path']}"})
    return findings, primaries


# -- the scan ---------------------------------------------------------------

def parse_labelled(values: list[str], option: str) -> list[tuple[str, Path]]:
    pairs, labels = [], set()
    for value in values:
        label, sep, directory = value.partition("=")
        if not sep or not LABEL.fullmatch(label) or label in labels:
            raise SystemExit(f"{option} wants a unique LABEL=DIR, got {value!r}")
        labels.add(label)
        pairs.append((label, Path(directory)))
    return pairs


def head_sha(repo: Path) -> str:
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"]
    shown = git(repo, "rev-parse", "HEAD", check=False)
    return shown.stdout.decode().strip() if shown.returncode == 0 else "unknown"


def scan(*, repo: Path = ROOT, commits: str | None = None, payloads: list[tuple[str, Path]] = (),
         trees: list[tuple[str, Path]] = (), source_root: Path | None = None, policy_ref: str | None = None,
         gitleaks: str | None = None, today: dt.date | None = None, policy: Policy | None = None,
         out: Path | None = None, binary_sha256: str = GITLEAKS_BINARY_SHA256) -> dict:
    result = {
        "schema": SCHEMA, "check": CHECK,
        "repository": os.environ.get("GITHUB_REPOSITORY", REPOSITORY),
        "head_sha": head_sha(repo),
        "event": os.environ.get("GITHUB_EVENT_NAME", "local"),
        "scanned": {"description": "nothing", "paths": 0, "digest": None},
        # sha256: the pinned release archive; binary_sha256: measured from the
        # binary that ran, before it ran (null when it did not run).
        "tool": {"name": "gitleaks", "version": GITLEAKS_VERSION, "sha256": GITLEAKS_SHA256, "binary_sha256": None},
        "verdict": "not_run", "reason": "", "findings": [],
        "exceptions": {"file": EXCEPTIONS_PATH, "expired": [], "expiring_soon": [], "changed_in_this_change": False,
                       "invalid_in_this_change": []},
        "warnings": [],
    }
    primaries: list[dict] = []
    try:
        if not (commits or payloads or trees):
            raise NotRun("nothing to scan: give --commits, --payload or --tree")
        # The real date, unless given; read only where exceptions need it, so a scan without them never reads it.
        if policy is None or policy.exceptions:
            today = today or dt.date.today()
        # A push has no policy ref: the change is its commit range, so the range's first commit is what it changes.
        since = (commits.partition("..")[0] or None) if commits and policy_ref is None else None
        policy = policy or load_policy(repo, policy_ref, today, since)
        result["exceptions"].update(expired=policy.expired, changed_in_this_change=policy.changed,
                                    invalid_in_this_change=policy.own)
        for item in expiring_soon(policy, today):
            result["exceptions"]["expiring_soon"].append(item)
            result["warnings"].append(
                f"exception {item['id']} expires on {item['expires']}: from the day after, every scan fails "
                "(releases included) until it is reviewed and its date moved, or it is removed")
        with tempfile.TemporaryDirectory(prefix="oms-secrets-") as tmp:
            work = Path(tmp)
            binary, result["tool"]["binary_sha256"] = find_gitleaks(gitleaks, work, binary_sha256)
            config = work / "scanner.toml"
            config.write_bytes(policy.config)
            targets: list[Target] = []
            raws: list[Raw] = []
            blobs: list[tuple[str, str, str]] = []
            if commits:
                commit_work = work / "commits"
                commit_work.mkdir()
                target, blobs = scan_commits(binary, repo, commits, config, commit_work)
                targets.append(target)
                raws += target.raws
            if payloads or trees or blobs:
                index = source_index(source_root) if source_root else None
                stager = Stager(work / "stage", index)
                stager.root.mkdir()
                staged = [stage_blobs(stager, repo, blobs, work / "blobs")] if blobs else []
                payload_targets = stage_targets(stager, list(payloads), list(trees))
                for target in payload_targets:
                    if target.paths == 0:
                        raise NotRun(f"{target.description}: nothing to scan")
                staged += payload_targets
                stage_work = work / "dir"
                stage_work.mkdir()
                raws += scan_staged(binary, stager, config, stage_work)[0]
                if stager.links_skipped:
                    staged[-1].description += f"; {stager.links_skipped} archive links not read"
                targets += staged
        if not sum(target.paths for target in targets):
            raise NotRun(f"{'; '.join(target.description for target in targets)}: nothing was scanned")
        manifest = [entry for target in targets for entry in target.manifest]
        result["scanned"] = {"description": "; ".join(target.description for target in targets),
                             "paths": sum(target.paths for target in targets),
                             "digest": manifest_digest(manifest)}
        findings, primaries = triage(raws, policy)
        result["findings"] = findings
        new = [item for item in primaries if item["disposition"] == "new"]
        reasons = []
        if new:
            reasons.append(f"{len(new)} new finding(s)")
        if policy.own:
            reasons.append(f"{EXCEPTIONS_PATH} as this change edits it: {'; '.join(policy.own)}. {OWN_STEPS}")
        if policy.expired:
            reasons.append(f"expired exception(s): {', '.join(policy.expired)}. {EXPIRED_STEPS}")
        if policy.problems:
            reasons.append("; ".join(policy.problems))
        result["verdict"] = "failed" if reasons else "passed"
        result["reason"] = "; ".join(reasons) if reasons else (
            f"no new findings; policy from {policy.origin}")
    except NotRun as exc:
        result["verdict"], result["reason"] = "not_run", str(exc)
    except Exception as exc:  # noqa: BLE001 - a crash must still leave a result that is not a pass
        result["verdict"], result["reason"] = "not_run", f"the scanner itself failed: {type(exc).__name__}"
        primaries = []
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    report(result, primaries, policy.origin if policy else "")
    return result


def expiring_soon(policy: Policy, today: dt.date) -> list[dict]:
    """Accepted exceptions that expire within EXPIRY_WARNING_DAYS, soonest first."""
    soon = []
    for exception in policy.exceptions:
        expires = exception.get("expires")
        if expires and (dt.date.fromisoformat(expires) - today).days <= EXPIRY_WARNING_DAYS:
            soon.append({"id": exception["id"], "expires": expires})
    return sorted(soon, key=lambda item: (item["expires"], item["id"]))


def where(item: dict) -> str:
    """'line N of commit C' for a finding, as far as it is known."""
    parts = [f"line {item['line']}"] if item.get("line") else []
    if item.get("commit"):
        parts.append(f"commit {item['commit'][:12]}")
    return f"  ({', '.join(parts)})" if parts else ""


def workflow_command(text: str) -> str:
    """A workflow command's message: one line, with '%' escaped as the runner expects."""
    return printable(text).replace("%", "%25")


def report(result: dict, primaries: list[dict], origin: str = "") -> None:
    """The log. Every path and reason passes printable(): no file name can start a line of its own."""
    print(f"secret scan: {result['verdict']} - {printable(result['reason'])}")
    print(f"scanned: {printable(result['scanned']['description'])} ({result['scanned']['paths']} paths)")
    if result["scanned"]["digest"]:
        print(f"digest: {result['scanned']['digest']}")
    if "base has none" in origin:
        print("note: the base has no scanner policy yet, so this scan used the change's own")
    elif result["exceptions"]["changed_in_this_change"]:
        print("note: this change edits the scanner policy; the scan used the base commit's policy")
    for item in primaries:
        copies = f" (+{len(item['copies'])} copies)" if item["copies"] else ""
        print(f"  {item['disposition']:<9} {item['rule']}  {printable(item['path'])}{where(item)}{copies}")
    new = any(item["disposition"] == "new" for item in primaries)
    # The change's own findings come first: revoking a real credential cannot wait for an exception's renewal.
    if new:
        print("next: open each new finding at its line (and commit). A real credential: revoke it at its "
              f"provider first, then remove it ({SECURITY_STEPS}); deleting it, also in a later commit, "
              "does not undo the leak. A false positive: ask for a reviewed exception "
              "(docs/maintainers/security-secrets.md, \"Policy and exceptions\").")
    if result["exceptions"].get("invalid_in_this_change"):
        print(f"next: {EXCEPTIONS_PATH} as this change edits it is not valid. {OWN_STEPS}.")
    if result["exceptions"].get("expired"):
        print(f"next: expired exception(s) {printable(', '.join(result['exceptions']['expired']))}. "
              f"{EXPIRED_STEPS}.")
    for warning in result["warnings"]:
        print(f"warning: {printable(warning)}")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for warning in result["warnings"]:
            print(f"::warning title=Secret scan exception expires soon::{workflow_command(warning)}")
        if result["verdict"] != "passed":
            hint = (f". The log lists each finding with path, line and commit; revoke a real credential first "
                    f"({SECURITY_STEPS})") if new else ""
            print(f"::error title=Secret scan {result['verdict']}::{workflow_command(result['reason'] + hint)}")


EXIT = {"passed": 0, "failed": 1, "not_run": 2}


# -- selftest: the two fixtures ---------------------------------------------

def render_flagged(destination: Path, token: str) -> None:
    """The flagged fixture: the clean one plus FLAGGED_FIXTURE with the placeholder filled in."""
    shutil.copytree(ROOT / CLEAN_FIXTURE, destination)
    for template in sorted((ROOT / FLAGGED_FIXTURE).rglob("*.in")):
        target = destination / template.relative_to(ROOT / FLAGGED_FIXTURE).with_suffix("")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(template.read_text(encoding="utf-8").replace(SYNTHETIC_PLACEHOLDER, token),
                          encoding="utf-8")


def selftest(gitleaks: str | None = None) -> int:
    """Clean fixture passes; a fresh synthetic credential fails with path and rule; no value in any output."""
    policy = Policy(scanner_config(ROOT), [], [], [], False, "working tree, without exceptions")
    token = synthetic_token()
    failures = []
    with tempfile.TemporaryDirectory(prefix="oms-secrets-selftest-") as tmp:
        work = Path(tmp)
        flagged = work / "payload"
        render_flagged(flagged, token)
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            clean = scan(payloads=[("clean", ROOT / CLEAN_FIXTURE)], policy=policy, gitleaks=gitleaks,
                         out=work / "out" / "clean.json")
            dirty = scan(payloads=[("flagged", flagged)], policy=policy, gitleaks=gitleaks,
                         out=work / "out" / "flagged.json")
        if clean["verdict"] != "passed" or clean["scanned"]["paths"] < 1:
            failures.append(f"clean fixture: expected passed, got {clean['verdict']} ({clean['reason']})")
        wanted = {"path": "flagged/config/settings.yaml", "rule": "github-pat", "disposition": "new"}
        if dirty["verdict"] != "failed" or dirty["findings"] != [wanted]:
            failures.append(f"flagged fixture: expected one new github-pat finding at {wanted['path']}, "
                            f"got {dirty['verdict']} with {dirty['findings']}")
        outputs = [captured.getvalue()] + [path.read_text(encoding="utf-8") for path in (work / "out").iterdir()]
        if any(token in text for text in outputs):
            failures.append("the synthetic value appears in an output")
        log = captured.getvalue()
    print(log, end="")
    for failure in failures:
        print(f"SELFTEST FAILED: {failure}")
    if not failures:
        print("selftest passed: the clean fixture passes, the synthetic credential fails at "
              "flagged/config/settings.yaml (github-pat), and no output holds its value")
    return 1 if failures else 0


def fingerprints(files: list[Path], repo: Path = ROOT, gitleaks: str | None = None) -> int:
    """Print path, line, rule and line fingerprint of each finding in FILES, for a reviewed exception.

    Run it locally on the file a maintainer has reviewed. It prints no value and
    no line, only the one-way fingerprint that exceptions.yaml takes.
    """
    config = scanner_config(repo)
    with tempfile.TemporaryDirectory(prefix="oms-secrets-prints-") as tmp:
        work = Path(tmp)
        binary, _ = find_gitleaks(gitleaks, work)
        (work / "scanner.toml").write_bytes(config)
        stager = Stager(work / "stage")
        stager.root.mkdir()
        for path in files:
            resolved = path.resolve()
            try:
                display = resolved.relative_to(repo.resolve()).as_posix()
            except ValueError:
                display = resolved.name
            stager.add_file(resolved, display, display)
        (work / "dir").mkdir()
        raws, _ = scan_staged(binary, stager, work / "scanner.toml", work / "dir")
    for raw in sorted(raws, key=lambda item: (item.display, item.line, item.rule)):
        print(f"{printable(raw.display)}:{raw.line}  {raw.rule}  {raw.fingerprint or '(no fingerprint)'}")
    if not raws:
        print("no findings")
    return 0


def main(argv: list[str] | None = None, today: dt.date | None = None) -> int:
    """The command line. `today` (default: the real date) is for tests, which must not depend on the calendar."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("scan", help="scan commits, payloads or work trees")
    run.add_argument("--commits", metavar="BASE..HEAD")
    run.add_argument("--payload", action="append", default=[], metavar="LABEL=DIR",
                     help="a built payload; archives in it are unpacked")
    run.add_argument("--tree", action="append", default=[], metavar="LABEL=DIR",
                     help="the tracked files of a git work tree")
    run.add_argument("--source-root", type=Path,
                     help="a checkout whose tracked files name the source of identical payload files")
    run.add_argument("--policy-ref", help="read the scanner config and exceptions from this commit (a PR's base)")
    run.add_argument("--repo", type=Path, default=ROOT)
    run.add_argument("--gitleaks", help="gitleaks binary (default: $OPENMAPSTACK_GITLEAKS, then PATH)")
    run.add_argument("--out", type=Path, default=Path("security-result.json"))
    test = sub.add_parser("selftest", help="the two fixtures: clean passes, synthetic credential fails")
    test.add_argument("--gitleaks")
    prints = sub.add_parser("fingerprints", help="line fingerprints of the findings in reviewed files")
    prints.add_argument("files", nargs="+", type=Path)
    prints.add_argument("--gitleaks")
    vendor = sub.add_parser("vendor-config", help=f"rewrite {CONFIG_PATH} from gitleaks' config/gitleaks.toml")
    vendor.add_argument("upstream", type=Path, help=f"config/gitleaks.toml at tag v{GITLEAKS_VERSION}")
    args = parser.parse_args(argv)
    if args.command == "selftest":
        return selftest(args.gitleaks)
    if args.command == "fingerprints":
        try:
            return fingerprints(args.files, gitleaks=args.gitleaks)
        except NotRun as exc:
            print(f"not run: {exc}")
            return 2
    if args.command == "vendor-config":
        (ROOT / CONFIG_PATH).write_bytes(vendor_config(args.upstream.read_bytes()))
        print(f"wrote {CONFIG_PATH}")
        return 0
    result = scan(repo=args.repo, commits=args.commits, payloads=parse_labelled(args.payload, "--payload"),
                  trees=parse_labelled(args.tree, "--tree"), source_root=args.source_root,
                  policy_ref=args.policy_ref, gitleaks=args.gitleaks, today=today, out=args.out)
    return EXIT[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
