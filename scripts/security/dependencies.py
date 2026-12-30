#!/usr/bin/env python3
"""Check the dependency manifests of this repository against published advisories.

Usage:
  dependencies.py scan --osv PATH [--event NAME] [--base REV] [--head-sha SHA] [--out FILE]
  dependencies.py selftest --osv PATH
  dependencies.py ensure-result --out FILE --step NAME=OUTCOME ... [--event NAME] [--head-sha SHA]
  dependencies.py issue --result FILE --status RESULT --run-url URL [--dry-run]

`scan` exits 0 when the verdict is passed, 1 when it is failed and 2 when it is not_run.

`scan` reads `security/dependencies/inventory.yaml`, which lists every dependency manifest in
the repository, and gives the scanner what each one pins: a requirements file without its
`-r` includes (each included file is scanned at its own row), an npm lockfile, the
dependencies of `pyproject.toml`, and the Python requirements that `openmapstack run` installs
from a project's `runtime.environment`. The scanner is osv-scanner at a pinned version and
checksum. It reads files only: nothing is installed, built or executed, and transitive
resolution is off. A finding in a generated copy (`skills/*/examples`, synced templates) whose
bytes equal its source is reported once, at the source, and the copies are marked
`copy-of:<source>`.

Gate: a new finding (no exception, not in the baseline) of HIGH, CRITICAL or unknown severity
in a shipped manifest, for which a fixed version is published, fails the scan. Eval-only
tooling is reported, never gated. On a pull request only findings in the manifests that the
pull request changed (with their sources and copies) are gated; the exception file is read from
the base commit, so an exception added in the same change does not count; and the inventory is
compared with the base commit, so a shipped manifest cannot leave it while the file stays, and a
`not_dependencies` entry added in the change does not hide a manifest. Only paths under evals/,
scripts/, tests/ and .github/ can be eval-only. Inventory and exception changes are listed in
the result.

Dates: the scan reads the exceptions against today's date (the unit tests pass a fixed one). An
expired exception fails the scan, and the failure says that it is not the contributor's change
and what the maintainer does. An exception that expired on the base commit fails a pull request
until a change removes or renews it; the change that does is not failed for the expiry. An
exception that expires within EXPIRY_WARNING_DAYS (30) days is a warning in the result, the job
summary and the weekly issue.

Not run: a missing or foreign scanner, a scanner exit other than 0 or 1, unreadable output, a
file or a declared package missing from the output, an unreadable manifest and nothing to scan
all end `not_run`, never `passed`.

`selftest` runs the scanner on the clean and the flagged fixture under
`tests/fixtures/security/dependencies/` (a requirements file and an npm lockfile, each with
generated copies) and checks that each ends as it must.

`ensure-result` runs after the scan job's other steps and writes a not_run result naming the
step that failed when the scan step left no result (standard library only).

`issue` opens, updates or closes the one issue that tracks the weekly scan. It needs only the
standard library, GITHUB_TOKEN with issues: write and GITHUB_REPOSITORY.

The result is written as `security-result.json` (schema openmapstack-security-result/v1):
paths, package names, advisory ids, severities, fixed versions and dispositions only. Its
`head_sha` is the commit the result is about (on a pull request, the pull request's head commit);
`checkout_sha` is the commit that was checked out (on a pull request, GitHub's merge commit).
"""
from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
REPOSITORY = "jaakla/openmapstack-skills"
INVENTORY = "security/dependencies/inventory.yaml"
EXCEPTIONS = "security/dependencies/exceptions.yaml"
FIXTURES = "tests/fixtures/security/dependencies"
RESULT_SCHEMA = "openmapstack-security-result/v1"
INVENTORY_SCHEMA = "openmapstack-dependency-inventory/v1"
EXCEPTIONS_SCHEMA = "openmapstack-security-exceptions/v1"

TOOL_NAME = "osv-scanner"
TOOL_VERSION = "2.8.1"
# sha256 of osv-scanner_linux_amd64 of the v2.8.1 release; scripts/ci/install-osv-scanner.sh
# checks the same value before it installs the binary.
TOOL_SHA256 = "57f5f728d1d2e5fe74c38e9e900d3ce707316b206360cfc3a798eb997d183b1f"

GATED_SEVERITIES = frozenset({"CRITICAL", "HIGH", "UNKNOWN"})
MAX_EXCEPTION_DAYS = 186
ISSUE_JOB = "dependency-advisories"

KINDS = ("requirements", "pyproject", "npm-manifest", "npm-lockfile", "project-runtime-environment", "other")
AUDIENCES = ("shipped", "eval-only")
PIN_STYLES = ("exact", "ranges", "mixed", "placeholder", "none")

# The paths pip users give requirements files: requirements.txt, requirements-dev.txt,
# dev-requirements.txt, constraints.txt, and any .txt or .in file in a requirements/ folder.
# Case is ignored: pip reads `Requirements.txt` as readily, and a case-insensitive file system
# (macOS, Windows) opens `requirements.txt` under any spelling.
REQUIREMENTS_PATH = re.compile(
    r"(^|/)([^/]*requirements[^/]*\.(txt|in)|[^/]*constraints[^/]*\.txt|requirements/[^/]+\.(txt|in))$", re.IGNORECASE)
# Every other file name that declares dependencies in an ecosystem we know. A tracked file with
# one of these paths or names and no inventory row fails the inventory check.
MANIFEST_NAME = re.compile(
    r"^(pyproject\.toml|setup\.(py|cfg)|Pipfile(\.lock)?"
    r"|poetry\.lock|uv\.lock|pdm\.lock|pylock(\.[^/]+)?\.toml|environment\.ya?ml|conda-lock\.ya?ml"
    r"|package(-lock)?\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lockb?|deno\.(json|lock)"
    r"|project\.ya?ml|go\.(mod|sum)|Cargo\.(toml|lock)|Gemfile(\.lock)?|composer\.(json|lock))$",
    re.IGNORECASE,
)
RULE_ID = re.compile(r"^[A-Z][A-Z0-9]*-[0-9A-Za-z][0-9A-Za-z._:-]*$")
EXCEPTION_ID = re.compile(r"^dep-[a-z0-9][a-z0-9-]*$")
# Only CI and eval tooling can be eval-only; any other manifest is shipped with the package, a
# skill, an example or a template.
EVAL_ONLY_PREFIXES = ("evals/", "scripts/", "tests/", ".github/")
# On a pull_request run actions/checkout checks out GitHub's merge commit with fetch-depth 2; its
# first parent is the tip of the base branch, which the change is compared with.
DEFAULT_BASE = "HEAD^1"
# An exception that expires within this many days is a warning in the result, the job summary
# and the weekly issue, so that a maintainer renews it before it fails every pull request.
EXPIRY_WARNING_DAYS = 30


class NotRun(Exception):
    """The scanner did not produce a result that can be trusted."""


# --------------------------------------------------------------------------------------------
# Small helpers


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def kind_of(path: str) -> str:
    name = path.rsplit("/", 1)[-1].lower()
    if REQUIREMENTS_PATH.search(path):
        return "requirements"
    if name == "pyproject.toml":
        return "pyproject"
    if name == "package.json":
        return "npm-manifest"
    if name in {"package-lock.json", "npm-shrinkwrap.json"}:
        return "npm-lockfile"
    if re.match(r"^project\.ya?ml$", name):
        return "project-runtime-environment"
    return "other"


def is_manifest(path: str) -> bool:
    return bool(REQUIREMENTS_PATH.search(path) or MANIFEST_NAME.match(path.rsplit("/", 1)[-1]))


def canonical(name: str, ecosystem: str = "PyPI") -> str:
    if ecosystem.lower() == "pypi":
        return re.sub(r"[-_.]+", "-", name).lower()
    return name.lower()


def load_yaml(text: str) -> Any:
    import yaml  # the scan job installs PyYAML from a hash-pinned requirements file

    return yaml.safe_load(text)


def tracked_files(root: Path) -> list[str]:
    """Tracked files, and untracked files git would not ignore (so a local run sees a new manifest)."""
    output = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                            cwd=root, check=True, capture_output=True).stdout
    return sorted(item for item in output.decode("utf-8").split("\0") if item)


def git_show(root: Path, rev: str, path: str) -> str | None:
    """The file at `rev`, or None when it does not exist there."""
    done = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=root, capture_output=True)
    return done.stdout.decode("utf-8") if done.returncode == 0 else None


def changed_files(root: Path, base: str) -> set[str]:
    done = subprocess.run(["git", "diff", "--name-only", "-z", base, "HEAD"], cwd=root, capture_output=True)
    if done.returncode != 0:
        raise NotRun(f"cannot list the files changed since {base}: git diff exited {done.returncode}")
    return {item for item in done.stdout.decode("utf-8").split("\0") if item}


# --------------------------------------------------------------------------------------------
# Reading what a manifest pins


def requirement_lines(text: str) -> list[str]:
    """The requirement lines of a requirements file, without comments, options and includes."""
    lines = []
    for raw in re.sub(r"\\\r?\n", " ", text).splitlines():  # join continued lines first
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        # Per-requirement options such as --hash belong to the installer, not to the pin.
        line = re.split(r"\s+--", line, 1)[0].strip()
        lines.append(line)
    return lines


def includes(text: str) -> list[str]:
    """The files a requirements file includes with -r/-c, as pip reads them ('' when none is given)."""
    found = []
    for raw in re.sub(r"\\\r?\n", " ", text).splitlines():
        line = re.sub(r"(^|\s+)#.*$", "", raw).strip()
        if not line.startswith("-"):
            continue  # a requirement line; pip does not follow -r options on it
        try:
            tokens = shlex.split(line)
        except ValueError:
            tokens = line.split()
        # Every option token of the line, as optparse reads it: a short option takes the rest of
        # its token literally (`-r=x` names the file `=x`) or else the next token; a long option
        # its `=` value or else the next token. Any prefix of --requirement or --constraint counts
        # (pip rejects an ambiguous one, so counting it only asks for one row too many).
        for index, token in enumerate(tokens):
            following = tokens[index + 1] if index + 1 < len(tokens) else ""
            if token.startswith("--"):
                name, equals, value = token.partition("=")
                if len(name) > 3 and ("--requirement".startswith(name) or "--constraint".startswith(name)):
                    found.append(value if equals else following)
            elif len(token) > 1 and token[0] == "-" and token[1] in "rc":
                found.append(token[2:] or following)
    return found


def include_target(path: str, include: str) -> str | None:
    """The repository path of an include of `path`, or None when it is a URL or outside the tree."""
    if not include or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", include) or include.startswith(("/", "~")):
        return None
    included = os.path.normpath(os.path.join(os.path.dirname(path), include))
    return None if included == ".." or included.startswith("../") else included


def pin_style_of(requirements: list[str]) -> str:
    from packaging.requirements import InvalidRequirement, Requirement

    exact = ranged = 0
    for value in requirements:
        try:
            requirement = Requirement(value)
        except InvalidRequirement:
            ranged += 1
            continue
        specifiers = list(requirement.specifier)
        if (len(specifiers) == 1 and specifiers[0].operator in {"==", "==="}
                and "*" not in specifiers[0].version and not requirement.url):
            exact += 1
        else:
            ranged += 1
    if not exact and not ranged:
        return "none"
    if exact and ranged:
        return "mixed"
    return "exact" if exact else "ranges"


def pyproject_requirements(text: str) -> list[str]:
    import tomllib

    data = tomllib.loads(text)
    project = data.get("project") or {}
    name = canonical(str(project.get("name", "")))
    values = list(project.get("dependencies") or [])
    for extra in (project.get("optional-dependencies") or {}).values():
        values.extend(extra)
    # `openmapstack[geo,...]` in an extra refers to the package itself.
    return [value for value in values if canonical(re.split(r"[\s\[<>=!~;]", value, 1)[0]) != name]


def project_requirements(path: Path, root: Path) -> tuple[str, list[str]]:
    """What `openmapstack run` installs for a project manifest: ('placeholder'|'ok', requirements).

    The translation is the one `run` uses (openmapstack.environment.python_requirements), so the
    scan sees exactly what a user's run would install.
    """
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from openmapstack.environment import python_requirements
        from openmapstack.project import ProjectError
    except ImportError as error:
        raise NotRun(f"cannot read runtime.environment: openmapstack does not import ({error.name})") from error
    project = load_yaml(path.read_text(encoding="utf-8")) or {}
    try:
        return "ok", python_requirements(project)
    except ProjectError as error:
        if "needs a Python package version" in str(error):
            return "placeholder", []
        raise


def npm_pin_style(text: str) -> str:
    data = json.loads(text)
    values = [str(value) for section in ("dependencies", "devDependencies", "optionalDependencies")
              for value in (data.get(section) or {}).values()]
    if not values:
        return "none"
    exact = sum(bool(re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?", value)) for value in values)
    return "exact" if exact == len(values) else "ranges" if exact == 0 else "mixed"


@dataclass
class Target:
    """One file given to the scanner, and the inventory row its findings belong to.

    `names`: the packages the file declares (canonical names). The scanner must list each of them
    for this file, so a scanner that reads a file and reports no packages is not a clean result.
    """

    row: str
    scanned: Path
    names: frozenset[str] = frozenset()
    ecosystem: str = "PyPI"


def requirement_names(values: list[str]) -> frozenset[str]:
    """The canonical names of the requirements osv-scanner can look up (no URL or path requirements)."""
    from packaging.requirements import InvalidRequirement, Requirement

    names = set()
    for value in values:
        try:
            requirement = Requirement(value)
        except InvalidRequirement:
            continue
        if not requirement.url:
            names.add(canonical(requirement.name))
    return frozenset(names)


def lockfile_names(text: str) -> frozenset[str]:
    """The packages an npm lockfile installs (lockfileVersion 2/3 `packages`, or v1 `dependencies`)."""
    data = json.loads(text)
    names = set()
    for key, entry in (data.get("packages") or {}).items():
        if "node_modules/" in key and isinstance(entry, dict) and not entry.get("link") and entry.get("version"):
            # An aliased install (`"x-cjs": "npm:x@4"`) sits at node_modules/x-cjs with name: x.
            names.add(canonical(str(entry.get("name") or key.rsplit("node_modules/", 1)[1]), "npm"))

    def walk(dependencies: dict) -> None:
        for name, entry in (dependencies or {}).items():
            if isinstance(entry, dict) and entry.get("version"):
                names.add(canonical(name, "npm"))
                walk(entry.get("dependencies") or {})

    if not data.get("packages"):
        walk(data.get("dependencies") or {})
    return frozenset(names)


def pins_and_target(row: dict, root: Path, work: Path, index: int) -> tuple[str, Target | None]:
    """The pin style of a row and the file the scanner reads for it (None: nothing to scan)."""
    path = root / row["path"]
    kind = row["kind"]
    text = path.read_text(encoding="utf-8")
    folder = work / f"{index:03d}"
    if kind == "requirements":
        lines = requirement_lines(text)
        if not lines:
            return pin_style_of(lines), None
        folder.mkdir(parents=True)
        # Includes are left out: each included file is scanned at its own row, so a package is
        # reported once, at the file that pins it.
        (folder / "requirements.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return pin_style_of(lines), Target(row["path"], folder / "requirements.txt", requirement_names(lines))
    if kind == "pyproject":
        values = pyproject_requirements(text)
        if not values:
            return "none", None
        folder.mkdir(parents=True)
        (folder / "requirements.txt").write_text("\n".join(values) + "\n", encoding="utf-8")
        return pin_style_of(values), Target(row["path"], folder / "requirements.txt", requirement_names(values))
    if kind == "project-runtime-environment":
        state, values = project_requirements(path, root)
        if state == "placeholder":
            return "placeholder", None
        if not values:
            return "none", None
        folder.mkdir(parents=True)
        (folder / "requirements.txt").write_text("\n".join(values) + "\n", encoding="utf-8")
        return pin_style_of(values), Target(row["path"], folder / "requirements.txt", requirement_names(values))
    if kind == "npm-lockfile":
        names = lockfile_names(text)  # also: a lockfile that is not JSON ends the scan not_run
        folder.mkdir(parents=True)
        shutil.copyfile(path, folder / path.name)
        return "exact", Target(row["path"], folder / path.name, names, "npm")
    if kind == "npm-manifest":
        return npm_pin_style(text), None  # read through its lockfile row
    if row.get("scan") == "direct":
        folder.mkdir(parents=True)
        shutil.copyfile(path, folder / path.name)
        return row.get("pins", "none"), Target(row["path"], folder / path.name)
    return row.get("pins", "none"), None


# --------------------------------------------------------------------------------------------
# Inventory


def parse_inventory(text: str | None) -> dict:
    if text is None:
        return {"schema": INVENTORY_SCHEMA, "manifests": [], "not_dependencies": []}
    data = load_yaml(text) or {}
    data.setdefault("manifests", [])
    data.setdefault("not_dependencies", [])
    return data


def inventory_problems(inventory: dict, tracked: list[str], root: Path, applied_ignores: list | None = None) -> list[str]:
    """Why the inventory does not describe the tracked manifests, one plain sentence each.

    `applied_ignores`: on a pull request, the `not_dependencies` entries of the base commit. An
    entry added in the change itself is not applied, so it cannot hide a manifest it adds.
    """
    problems: list[str] = []
    if inventory.get("schema") != INVENTORY_SCHEMA:
        problems.append(f"{INVENTORY}: schema must be {INVENTORY_SCHEMA}")
    rows = inventory.get("manifests") or []
    tracked_set = set(tracked)
    by_path: dict[str, dict] = {}
    for row in rows:
        path = row.get("path") if isinstance(row, dict) else None
        if not path:
            problems.append(f"{INVENTORY}: a row has no path")
            continue
        if path in by_path:
            problems.append(f"{path}: listed twice")
        by_path[path] = row
        if path not in tracked_set:
            problems.append(f"{path}: has a row but is not a tracked file")
        for key, allowed in (("kind", KINDS), ("audience", AUDIENCES), ("pins", PIN_STYLES)):
            if row.get(key) not in allowed:
                problems.append(f"{path}: {key} must be one of {', '.join(allowed)}")
        # A requirements file can have any name when another one includes it (-r other.txt).
        loose_requirements = row.get("kind") == "requirements" and path.endswith((".txt", ".in"))
        if row.get("kind") in KINDS and row.get("kind") != kind_of(path) and not loose_requirements:
            problems.append(f"{path}: kind is {kind_of(path)}, not {row.get('kind')}")
        if row.get("kind") == "other" and row.get("scan") not in {"direct", "none"}:
            problems.append(f"{path}: a row of kind other needs scan: direct or scan: none")
        if row.get("kind") == "other" and row.get("scan") == "none" and not row.get("note"):
            problems.append(f"{path}: scan: none needs a note saying why")
    ignored = []
    for entry in inventory.get("not_dependencies") or []:
        if not (isinstance(entry, dict) and entry.get("path") and entry.get("reason")):
            problems.append(f"{INVENTORY}: each not_dependencies entry needs a path (glob) and a reason")
            continue
        ignored.append(entry["path"])
    applied = ignored if applied_ignores is None else [
        entry["path"] for entry in applied_ignores if isinstance(entry, dict) and entry.get("path") and entry.get("reason")]
    for path in tracked:
        if not is_manifest(path) or path in by_path or any(fnmatch.fnmatch(path, glob) for glob in applied):
            continue
        proposed = [glob for glob in ignored if fnmatch.fnmatch(path, glob)]
        problems.append(f"{path}: dependency manifest without an inventory row" + (
            f" (the not_dependencies entry {proposed[0]} that would cover it is added in this change and "
            "applies only once it is on the base branch)" if proposed else ""))
    for path, row in by_path.items():
        source = row.get("copy_of")
        if source is not None:
            origin = by_path.get(source)
            if origin is None:
                problems.append(f"{path}: copy_of names {source}, which has no row")
            elif origin.get("copy_of") is not None:
                problems.append(f"{path}: copy_of must name a source, but {source} is itself a copy")
            elif origin.get("kind") != row.get("kind") or origin.get("audience") != row.get("audience"):
                problems.append(f"{path}: a copy has the kind and audience of its source {source}")
        if row.get("audience") == "eval-only" and not path.startswith(EVAL_ONLY_PREFIXES):
            problems.append(f"{path}: only CI and eval tooling ({', '.join(EVAL_ONLY_PREFIXES)}) can be eval-only; "
                            "the package, skills, examples and templates are shipped")
        if path.startswith("evals/") and row.get("audience") != "eval-only":
            problems.append(f"{path}: files under evals/ are eval-only tooling")
        if row.get("kind") == "npm-manifest":
            lock = row.get("lockfile")
            if not lock or (by_path.get(lock) or {}).get("kind") != "npm-lockfile":
                problems.append(f"{path}: an npm manifest names its lockfile row (lockfile:), which must exist")
        if row.get("kind") == "requirements" and path in tracked_set and (root / path).is_file():
            try:
                text = (root / path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as error:
                problems.append(f"{path}: cannot be read as UTF-8 text ({type(error).__name__})")
                continue
            for include in includes(text):
                included = include_target(path, include)
                if included is None:
                    problems.append(f"{path}: includes {include or 'an empty value'}, which is not a file in this "
                                    "repository and cannot be scanned")
                elif included not in by_path:
                    problems.append(f"{path}: includes {included}, which has no row")
    return problems


def inventory_regressions(base: dict, head: dict, tracked: list[str]) -> list[str]:
    """Shipped manifests that the change drops from the inventory or reclassifies while they stay."""
    head_rows = {row.get("path"): row for row in head.get("manifests") or [] if isinstance(row, dict)}
    tracked_set = set(tracked)
    problems = []
    for row in base.get("manifests") or []:
        if not isinstance(row, dict) or row.get("audience") != "shipped" or row.get("path") not in tracked_set:
            continue
        now = head_rows.get(row["path"])
        if now is None:
            problems.append(f"{row['path']}: a shipped manifest is still in the tree but this change drops its inventory row")
        elif now.get("audience") != "shipped":
            problems.append(f"{row['path']}: this change reclassifies a shipped manifest as {now.get('audience')}")
    return problems


def inventory_changes(base: dict, head: dict) -> dict:
    """What a change does to the inventory, for the reviewer and for a later gate."""
    def rows(data):
        return {row.get("path"): row for row in data.get("manifests") or [] if isinstance(row, dict) and row.get("path")}

    def globs(data):
        return {entry.get("path") for entry in data.get("not_dependencies") or [] if isinstance(entry, dict) and entry.get("path")}

    before, after = rows(base), rows(head)
    changed = sorted(path for path in set(before) & set(after) if before[path] != after[path])
    return {
        "changed_in_this_change": before != after or globs(base) != globs(head),
        "rows_added": sorted(set(after) - set(before)),
        "rows_removed": sorted(set(before) - set(after)),
        "rows_changed": changed,
        "eval_only_added": sorted(path for path, row in after.items() if row.get("audience") == "eval-only"
                                  and (before.get(path) or {}).get("audience") != "eval-only"),
        "not_dependencies_added": sorted(globs(head) - globs(base)),
    }


# --------------------------------------------------------------------------------------------
# Exceptions


@dataclass
class Exceptions:
    entries: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    expired: list[str] = field(default_factory=list)
    expiring_soon: list[str] = field(default_factory=list)  # within EXPIRY_WARNING_DAYS
    ids: set[str] = field(default_factory=set)  # every id in the file, valid or not
    expires: dict[str, dt.date] = field(default_factory=dict)  # id -> expiry date, where it is a date


def as_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        return None


def parse_exceptions(text: str | None, today: dt.date | None, sources: set[str] | None = None) -> Exceptions:
    """Read the exception file as of `today`.

    The scan passes today's date, so an expired entry fails it. With `today=None` only the form of
    each entry is checked (no expiry, no six-month window): the unit suite checks the committed file
    that way, so an old commit gives the same unit-test result on any day.
    """
    result = Exceptions()
    if text is None:
        return result
    data = load_yaml(text) or {}
    if data.get("schema") != EXCEPTIONS_SCHEMA or data.get("check") != "dependencies":
        result.problems.append(f"{EXCEPTIONS}: schema must be {EXCEPTIONS_SCHEMA} with check: dependencies")
    seen = set()
    for entry in data.get("exceptions") or []:
        ident = entry.get("id") if isinstance(entry, dict) else None
        if not ident or not EXCEPTION_ID.match(str(ident)):
            result.problems.append(f"{EXCEPTIONS}: an exception needs an id like dep-<words>")
            continue
        if ident in seen:
            result.problems.append(f"{ident}: id used twice")
        seen.add(ident)
        result.ids.add(ident)
        rules = entry.get("rules")
        if not entry.get("path") or not entry.get("package"):
            result.problems.append(f"{ident}: needs path and package")
        elif sources is not None and entry["path"] not in sources:
            result.problems.append(f"{ident}: path must be a source manifest in the inventory (copies follow their source)")
        if not isinstance(rules, list) or not rules or not all(isinstance(rule, str) and RULE_ID.match(rule) for rule in rules):
            result.problems.append(f"{ident}: rules must list advisory ids one by one (no patterns)")
        if len(str(entry.get("reason") or "").strip()) < 20:
            result.problems.append(f"{ident}: needs a reason a reviewer can check")
        expires = as_date(entry.get("expires"))
        if expires is None:
            result.problems.append(f"{ident}: expires must be a date (YYYY-MM-DD)")
            continue
        result.expires[ident] = expires
        if today is None:
            result.entries.append(entry)
            continue
        if expires < today:
            result.expired.append(ident)
            continue
        if (expires - today).days > MAX_EXCEPTION_DAYS:
            result.problems.append(f"{ident}: expires more than six months ahead")
        if (expires - today).days <= EXPIRY_WARNING_DAYS:
            result.expiring_soon.append(ident)
        result.entries.append(entry)
    return result


def expired_on_pull_request(base: Exceptions, head: Exceptions) -> list[str]:
    """The expired entries a pull request still holds.

    An entry that expired on the base commit fails the pull request only while the change keeps
    it as it is (or keeps it expired or invalid). A change that removes it, or renews it with a
    valid date, does not fail on the expiry: the renewal is proposed and not applied, so its
    findings are new, and gated where the change touches their manifest. An entry the change adds
    already expired fails too.
    """
    valid = {entry["id"] for entry in head.entries}
    return sorted(set(head.expired) | {ident for ident in base.expired if ident in head.ids and ident not in valid})


def exception_for(finding: dict, entries: list[dict]) -> dict | None:
    for entry in entries:
        if (entry.get("path") == finding["path"]
                and canonical(str(entry.get("package")), finding["ecosystem"]) == canonical(finding["package"], finding["ecosystem"])
                and set(entry.get("rules") or []) & set(finding["ids"])):
            return entry
    return None


# --------------------------------------------------------------------------------------------
# Running the scanner and reading its output


def osv_command(osv: Path, targets: list[Target], output: Path, config: Path) -> list[str]:
    command = [str(osv), "scan", "source", "--no-resolve", "--all-packages", "--format", "json",
               "--config", str(config), "--output-file", str(output)]
    for target in targets:
        command += ["--lockfile", str(target.scanned)]
    return command


def check_tool(osv: Path) -> None:
    if not osv.is_file() or not os.access(osv, os.X_OK):
        raise NotRun(f"the scanner is missing: no executable {TOOL_NAME} at the given path")
    actual = sha256_file(osv)
    if actual != TOOL_SHA256:
        raise NotRun(f"the {TOOL_NAME} binary is not the pinned one (sha256 differs)")
    done = subprocess.run([str(osv), "--version"], capture_output=True, text=True)
    first = (done.stdout or "").splitlines()[:1]
    if done.returncode != 0 or first != [f"osv-scanner version: {TOOL_VERSION}"]:
        raise NotRun(f"{TOOL_NAME} does not report version {TOOL_VERSION}")


def run_osv(osv: Path, targets: list[Target], work: Path, runner: Callable = subprocess.run) -> dict:
    if not targets:
        raise NotRun("nothing to scan: the inventory gave the scanner no file")
    output = work / "osv.json"
    config = work / "osv-scanner.toml"
    config.write_text("# Empty on purpose: a planted osv-scanner.toml next to a manifest must not ignore advisories.\n")
    done = runner(osv_command(osv, targets, output, config), capture_output=True, text=True, cwd=work)
    if done.returncode not in (0, 1):
        tail = (done.stderr or "").strip().splitlines()[-1:] or ["no message"]
        raise NotRun(f"{TOOL_NAME} exited {done.returncode}: {tail[0][:200]}")
    try:
        data = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise NotRun(f"{TOOL_NAME} wrote no readable JSON result ({type(error).__name__})") from error
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise NotRun(f"{TOOL_NAME} result has no results list")
    seen = {str(Path(result.get("source", {}).get("path", ""))) for result in data["results"]}
    missing = [target.row for target in targets if str(target.scanned) not in seen]
    if missing:
        raise NotRun(f"{TOOL_NAME} returned nothing for {len(missing)} file(s), first {missing[0]}")
    # A file listed with no packages, or without a package it declares, was not read: a scanner
    # that lists every file and no packages must not end passed.
    listed: dict[str, set[str]] = {}
    for result in data["results"]:
        names = listed.setdefault(str(Path(result.get("source", {}).get("path", ""))), set())
        for item in result.get("packages") or []:
            package = item.get("package") or {}
            names.add(canonical(str(package.get("name", "")), str(package.get("ecosystem", ""))))
    unread = [(target, sorted(target.names - listed.get(str(target.scanned), set()))) for target in targets]
    unread = [(target, absent) for target, absent in unread if absent]
    if unread:
        target, absent = unread[0]
        raise NotRun(f"{TOOL_NAME} did not list {len(absent)} declared package(s) of {len(unread)} file(s), "
                     f"first {target.row} ({absent[0]}), so it did not read them")
    return data


def severity_of(group: dict, vulnerabilities: list[dict]) -> tuple[str, str]:
    score = str(group.get("max_severity") or "").strip()
    try:
        value = float(score)
    except ValueError:
        value = None
    if value is not None:
        label = "CRITICAL" if value >= 9 else "HIGH" if value >= 7 else "MEDIUM" if value >= 4 else "LOW" if value > 0 else "NONE"
        return label, score
    order = {"LOW": 1, "MODERATE": 2, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
    labels = [str((vuln.get("database_specific") or {}).get("severity") or "").upper() for vuln in vulnerabilities]
    labels = [label for label in labels if label in order]
    if labels:
        best = max(labels, key=order.get)
        return ("MEDIUM" if best == "MODERATE" else best), ""
    return "UNKNOWN", ""


def has_fix(package: str, ecosystem: str, vulnerabilities: list[dict]) -> bool:
    for vuln in vulnerabilities:
        for affected in vuln.get("affected") or []:
            name = (affected.get("package") or {}).get("name", "")
            if canonical(name, ecosystem) != canonical(package, ecosystem):
                continue
            for span in affected.get("ranges") or []:
                if any("fixed" in event for event in span.get("events") or []):
                    return True
    return False


def fixed_version(package: str, version: str, ecosystem: str, vulnerabilities: list[dict]) -> str:
    """The lowest published fixed version above `version`, for the message ('' when none is known).

    When the versions cannot be compared, every fixed version the advisories name is listed.
    """
    from packaging.version import InvalidVersion, Version

    fixed = sorted({str(event["fixed"]) for vuln in vulnerabilities for affected in vuln.get("affected") or []
                    if canonical((affected.get("package") or {}).get("name", ""), ecosystem) == canonical(package, ecosystem)
                    for span in affected.get("ranges") or [] for event in span.get("events") or [] if "fixed" in event})
    try:
        current = Version(version) if version else None
        above = sorted((Version(value), value) for value in fixed)
    except InvalidVersion:
        return " or ".join(fixed)
    candidates = [value for parsed, value in above if current is None or parsed > current]
    return candidates[0] if candidates else ""


def rule_of(ids: list[str]) -> str:
    ghsa = sorted(item for item in ids if item.startswith("GHSA-"))
    return ghsa[0] if ghsa else sorted(ids)[0]


def raw_findings(data: dict, targets: list[Target]) -> list[dict]:
    rows = {str(target.scanned): target.row for target in targets}
    findings = []
    for result in data["results"]:
        row = rows.get(str(Path(result.get("source", {}).get("path", ""))))
        if row is None:
            continue
        for item in result.get("packages") or []:
            package = item.get("package") or {}
            vulns = item.get("vulnerabilities") or []
            for group in item.get("groups") or []:
                ids = sorted(set(group.get("ids") or []) | set(group.get("aliases") or []))
                if not ids:
                    continue
                members = [vuln for vuln in vulns if vuln.get("id") in set(group.get("ids") or [])]
                severity, score = severity_of(group, members)
                ecosystem = package.get("ecosystem", "")
                findings.append({
                    "path": row, "package": package.get("name", ""), "version": package.get("version", ""),
                    "ecosystem": ecosystem, "rule": rule_of(group.get("ids") or ids), "ids": ids,
                    "severity": severity, "score": score,
                    "actionable": has_fix(package.get("name", ""), ecosystem, members),
                    "fixed_in": fixed_version(package.get("name", ""), package.get("version", ""), ecosystem, members),
                })
    return findings


# --------------------------------------------------------------------------------------------
# Turning findings into a verdict


@dataclass
class Scan:
    mode: str  # "full" or "pull_request"
    inventory: dict
    tracked: list[str]
    exceptions: Exceptions
    head_exceptions: Exceptions | None = None
    changed: set[str] | None = None
    base_inventory: dict | None = None
    exceptions_changed: bool = False
    # On a pull request: the expired entries the change still holds (expired_on_pull_request).
    # None in a full scan, where the expired entries of the scanned file count.
    expired: list[str] | None = None
    today: dt.date | None = None  # the date the exceptions were read against


def copy_sources(inventory: dict, root: Path) -> dict[str, str]:
    """Each copy row whose bytes equal its source, mapped to the source path."""
    mapping = {}
    for row in inventory.get("manifests") or []:
        source = row.get("copy_of")
        if source and (root / row["path"]).is_file() and (root / source).is_file():
            if (root / row["path"]).read_bytes() == (root / source).read_bytes():
                mapping[row["path"]] = source
    return mapping


def touched_rows(inventory: dict, changed: set[str]) -> set[str]:
    """The rows a change touches: changed files, with their sources, copies and lockfile partners."""
    rows = inventory.get("manifests") or []
    groups: dict[str, set[str]] = {}
    for row in rows:
        source = row.get("copy_of") or row["path"]
        groups.setdefault(source, set()).add(row["path"])
    partners: dict[str, set[str]] = {}
    for row in rows:
        lock = row.get("lockfile")
        if lock:
            partners.setdefault(row["path"], set()).add(lock)
            partners.setdefault(lock, set()).add(row["path"])
    touched: set[str] = set()
    for row in rows:
        source = row.get("copy_of") or row["path"]
        members = groups[source]
        if members & changed:
            touched |= members
    for path in list(touched):
        for partner in partners.get(path, ()):
            partner_row = next((row for row in rows if row["path"] == partner), {})
            touched |= groups.get(partner_row.get("copy_of") or partner, {partner})
    return touched


def evaluate(findings: list[dict], scan: Scan, copies: dict[str, str]) -> tuple[list[dict], dict]:
    """Dispositions, gating and the summary for raw findings."""
    rows = {row["path"]: row for row in scan.inventory.get("manifests") or []}
    touched = touched_rows(scan.inventory, scan.changed) if scan.mode == "pull_request" else set(rows)
    applied = scan.exceptions.entries
    proposed = scan.head_exceptions.entries if scan.head_exceptions is not None else []
    out = []
    primary_keys = set()
    used = set()
    for finding in sorted(findings, key=lambda item: (item["path"], item["package"], item["rule"])):
        row = rows.get(finding["path"], {})
        record = {"path": finding["path"], "rule": finding["rule"],
                  "package": f"{finding['package']}@{finding['version']}" if finding["version"] else finding["package"],
                  "severity": finding["severity"], "audience": row.get("audience", "shipped"),
                  "fix_published": finding["actionable"], "fixed_in": finding.get("fixed_in", ""), "gated": False}
        source = copies.get(finding["path"])
        if source is not None:
            record["disposition"] = f"copy-of:{source}"
            out.append(record)
            continue
        key = (finding["path"], canonical(finding["package"], finding["ecosystem"]), finding["version"], finding["rule"])
        if key in primary_keys:
            continue
        primary_keys.add(key)
        entry = exception_for(finding, applied)
        if entry is not None:
            used.add(entry["id"])
            record["disposition"] = "baseline" if entry.get("baseline") else "excepted"
            record["exception_id"] = entry["id"]
        else:
            record["disposition"] = "new"
            candidate = exception_for(finding, proposed)
            if candidate is not None:
                record["exception_id"] = candidate["id"]
                record["note"] = "the exception is added or changed in this change and is not applied until it is on the base branch"
            record["gated"] = bool(
                record["audience"] == "shipped" and finding["severity"] in GATED_SEVERITIES
                and finding["actionable"] and finding["path"] in touched)
        out.append(record)
    summary = {
        "new_gated": sum(1 for item in out if item["disposition"] == "new" and item["gated"]),
        "new_reported": sum(1 for item in out if item["disposition"] == "new" and not item["gated"]),
        "excepted": sum(1 for item in out if item["disposition"] == "excepted"),
        "baseline": sum(1 for item in out if item["disposition"] == "baseline"),
        "copies": sum(1 for item in out if item["disposition"].startswith("copy-of:")),
        "unused_exceptions": sorted(entry["id"] for entry in applied if entry["id"] not in used),
    }
    return out, summary


def digest(root: Path, paths: list[str]) -> str:
    lines = "".join(f"{path}\t{sha256_file(root / path)}\n" for path in sorted(paths))
    return "sha256:" + hashlib.sha256(lines.encode("utf-8")).hexdigest()


def expiry_warnings(ids: list[str], exceptions: Exceptions, today: dt.date | None) -> list[str]:
    """One warning per exception that expires within EXPIRY_WARNING_DAYS."""
    warnings = []
    for ident in sorted(ids):
        expires = exceptions.expires.get(ident)
        days = f" (in {(expires - today).days} days)" if expires and today else ""
        warnings.append(f"exception {ident} expires on {expires}{days}: a maintainer renews it in its own pull request "
                        "with a reason that is still true, or fixes the pin at its source and removes the entry, "
                        "before that date; after it, the check fails on every pull request that keeps the entry")
    return warnings


def expiry_reasons(inherited: list[str], added: list[str], dates: dict[str, dt.date]) -> list[str]:
    """The failure text for expired exceptions: whose action it needs, and what to do."""
    reasons = []
    if inherited:
        listed = ", ".join(f"{ident} (expired after {dates.get(ident, 'its date')})" for ident in inherited)
        reasons.append(f"expired exception(s): {listed}. This is not caused by the change under test: a reviewed entry "
                       f"in {EXCEPTIONS} reached its expiry date. A maintainer renews it in its own pull request (a new "
                       "date and a reason that is still true) or fixes the pin at its source and removes the entry; "
                       "re-run this check once that is merged")
    if added:
        reasons.append(f"this change adds or edits exception(s) that are already expired: {', '.join(added)}; "
                       "give each a date in the future")
    return reasons


def scan_repository(root: Path, osv: Path, scan: Scan, event: str, work: Path,
                    runner: Callable = subprocess.run, check_binary: bool = True, plant: str | None = None,
                    head: str | None = None) -> dict:
    """Scan, evaluate and return the result document. Never raises for a scanner failure.

    `plant`: selftest only. Text written as osv-scanner.toml beside every file given to the
    scanner, where osv-scanner looks for its per-file configuration, to prove that `--config`
    keeps such a file from ignoring advisories.
    `head`: the commit the result is about (on a pull request, the pull request's head commit, not
    the merge commit that was checked out); see head_sha.
    """
    expired = list(scan.exceptions.expired) if scan.expired is None else list(scan.expired)
    # An expired entry that is already on the base commit (or, in a full scan, in the file) is a
    # maintainer's task, not the contributor's; one the change itself adds or edits is the change's.
    inherited = [ident for ident in expired if scan.expired is None or ident in scan.exceptions.expired]
    added = [ident for ident in expired if ident not in inherited]
    current = scan.head_exceptions if scan.head_exceptions is not None else scan.exceptions
    expiring = current.expiring_soon
    result: dict[str, Any] = {
        "schema": RESULT_SCHEMA, "check": "dependencies",
        "repository": os.environ.get("GITHUB_REPOSITORY", REPOSITORY),
        "head_sha": head if head is not None else head_sha(root), "checkout_sha": checkout_sha(root),
        "event": event, "mode": scan.mode,
        "scanned": {"description": "", "paths": 0, "digest": ""},
        "tool": {"name": TOOL_NAME, "version": TOOL_VERSION, "sha256": TOOL_SHA256},
        "verdict": "not_run", "reason": "", "findings": [],
        "warnings": expiry_warnings(expiring, current, scan.today),
        "exceptions": {"file": EXCEPTIONS, "expired": expired,
                       "expired_not_from_this_change": inherited, "expired_added_in_this_change": added,
                       "expiring_soon": sorted(expiring),
                       "changed_in_this_change": scan.exceptions_changed,
                       # Entries added or changed in this change: listed, not applied.
                       "proposed": sorted(entry["id"] for entry in (scan.head_exceptions.entries if scan.head_exceptions else [])
                                          if entry not in scan.exceptions.entries)},
        "inventory": {"file": INVENTORY, "manifests": len(scan.inventory.get("manifests") or []), "problems": []},
    }
    if scan.mode == "pull_request":
        # Entries that expired on the base commit and that this change removes or renews.
        result["exceptions"]["expired_on_base_and_resolved"] = sorted(set(scan.exceptions.expired) - set(expired))
    try:
        problems = inventory_problems(scan.inventory, scan.tracked, root,
                                      applied_ignores=(scan.base_inventory.get("not_dependencies") or [])
                                      if scan.base_inventory is not None else None)
        if scan.base_inventory is not None:
            problems += inventory_regressions(scan.base_inventory, scan.inventory, scan.tracked)
            result["inventory"].update(inventory_changes(scan.base_inventory, scan.inventory))
    except Exception as error:  # a malformed inventory is a scan that did not run, not a pass
        result["reason"] = f"could not read the inventory: {type(error).__name__}: {str(error)[:200]}"
        return result
    problems += scan.exceptions.problems
    if scan.head_exceptions is not None:
        problems += [problem for problem in scan.head_exceptions.problems if problem not in scan.exceptions.problems]
    targets: list[Target] = []
    read: list[str] = []
    counts = {"derived": 0, "through_lockfile": 0, "nothing_installable": 0}
    tracked = set(scan.tracked)
    work = Path(tempfile.mkdtemp(prefix="scan-", dir=work))
    try:
        if check_binary:
            check_tool(osv)
        for index, row in enumerate(scan.inventory.get("manifests") or []):
            if not isinstance(row, dict) or row.get("path") not in tracked or row.get("kind") not in KINDS:
                continue  # inventory_problems reports these rows
            path = root / row["path"]
            if path.is_symlink() or not path.is_file():
                # A tracked manifest that cannot be read is a scan that did not run, not a pass.
                raise NotRun(f"{row['path']}: an inventoried manifest is not a regular file here and cannot be read")
            read.append(row["path"])
            pins, target = pins_and_target(row, root, work, index)
            if pins != row.get("pins"):
                problems.append(f"{row['path']}: pins is {pins}, not {row.get('pins')}")
            if target is not None:
                targets.append(target)
                counts["derived"] += row["kind"] in {"pyproject", "project-runtime-environment"}
            elif row["kind"] == "npm-manifest":
                counts["through_lockfile"] += 1
            else:
                counts["nothing_installable"] += 1
        if plant is not None:
            for target in targets:
                (target.scanned.parent / "osv-scanner.toml").write_text(plant, encoding="utf-8")
        data = run_osv(osv, targets, work, runner)
    except NotRun as error:
        result["reason"] = str(error)
        result["inventory"]["problems"] = problems
        return result
    except Exception as error:  # an unreadable manifest is a scan that did not run, not a pass
        result["reason"] = f"could not prepare the scan: {type(error).__name__}: {str(error)[:200]}"
        result["inventory"]["problems"] = problems
        return result
    findings, summary = evaluate(raw_findings(data, targets), scan, copy_sources(scan.inventory, root))
    result["findings"] = findings
    result["summary"] = summary
    result["inventory"]["problems"] = problems
    result["scanned"] = {
        "description": (f"{len(read)} inventoried manifests read; {len(targets)} given to {TOOL_NAME} "
                        f"({counts['derived']} derived from pyproject.toml or runtime.environment), "
                        f"{counts['through_lockfile']} npm manifests read through their lockfiles, "
                        f"{counts['nothing_installable']} without installable pins"),
        "paths": len(targets), "digest": digest(root, read),
    }
    # Expired entries first: their findings count as new from that day, so they explain the rest.
    reasons = expiry_reasons(inherited, added, {**current.expires, **scan.exceptions.expires})
    if summary["new_gated"]:
        first = next(item for item in findings if item["gated"])
        fixed = f", fixed in {first['fixed_in']}" if first.get("fixed_in") else ""
        reasons.append(f"{summary['new_gated']} new advisory finding(s) of high, critical or unknown severity with a "
                       f"published fix in shipped manifests, first {first['path']} {first['package']} {first['rule']}"
                       f"{fixed}: upgrade the pin at its source")
    if problems:
        reasons.append(f"{len(problems)} inventory or exception problem(s), first: {problems[0]}")
    result["verdict"] = "failed" if reasons else "passed"
    result["reason"] = "; ".join(reasons) if reasons else (
        f"no new gated advisory; {summary['new_reported']} reported, {summary['baseline']} baseline, "
        f"{summary['excepted']} excepted, {summary['copies']} in copies")
    return result


def checkout_sha(root: Path) -> str:
    """The commit that was checked out and scanned (on a pull request, GitHub's merge commit)."""
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"]
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True)
    except OSError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def head_sha(root: Path, explicit: str | None = None) -> str:
    """The commit the result is about.

    On a pull_request run GitHub checks out a merge commit (GITHUB_SHA); the result names the pull
    request's head commit instead (github.event.pull_request.head.sha), which the workflow passes
    as --head-sha and which is also read from the event file. Otherwise the checked-out commit.
    """
    if explicit:
        return explicit
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if event_path:
        try:
            event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            event = {}
        sha = ((event.get("pull_request") or {}).get("head") or {}).get("sha") if isinstance(event, dict) else None
        if sha:
            return str(sha)
    return checkout_sha(root)


def source_paths(inventory: dict) -> set[str]:
    return {row["path"] for row in inventory.get("manifests") or [] if isinstance(row, dict) and row.get("path") and not row.get("copy_of")}


def build_scan(root: Path, event: str, base: str | None, today: dt.date, tracked: list[str] | None = None) -> Scan:
    tracked = tracked if tracked is not None else tracked_files(root)
    head_inventory = parse_inventory((root / INVENTORY).read_text(encoding="utf-8") if (root / INVENTORY).is_file() else None)
    sources = source_paths(head_inventory)
    head_text = (root / EXCEPTIONS).read_text(encoding="utf-8") if (root / EXCEPTIONS).is_file() else None
    if event != "pull_request":
        return Scan("full", head_inventory, tracked, parse_exceptions(head_text, today, sources), today=today)
    base = base or DEFAULT_BASE
    base_text = git_show(root, base, EXCEPTIONS)
    base_inventory_text = git_show(root, base, INVENTORY)
    base_inventory = parse_inventory(base_inventory_text)
    # The base exceptions are checked against the inventory they were reviewed with: a change that
    # removes a manifest with its row and its exception leaves that entry unused, not invalid.
    base_exceptions = parse_exceptions(base_text, today, source_paths(base_inventory) if base_inventory_text is not None else None)
    head_exceptions = parse_exceptions(head_text, today, sources)
    return Scan("pull_request", head_inventory, tracked, base_exceptions,
                head_exceptions=head_exceptions, changed=changed_files(root, base),
                base_inventory=base_inventory, exceptions_changed=(base_text != head_text),
                expired=expired_on_pull_request(base_exceptions, head_exceptions), today=today)


# --------------------------------------------------------------------------------------------
# Reports


def markdown(result: dict, limit: int = 200, only_new: bool = False) -> str:
    lines = [f"### Dependency advisories: `{result['verdict']}`", "", result.get("reason", ""), "",
             f"Scanned: {result['scanned']['description'] or 'nothing'} (digest `{result['scanned']['digest'] or '-'}`), "
             f"{result['tool']['name']} {result['tool']['version']}."]
    problems = result.get("inventory", {}).get("problems") or []
    if problems:
        lines += ["", "Inventory and exception problems:"] + [f"- {problem}" for problem in problems]
    if result["exceptions"].get("expired"):
        lines += ["", "Expired exceptions: " + ", ".join(f"`{item}`" for item in result["exceptions"]["expired"])]
        if result["exceptions"].get("expired_not_from_this_change"):
            lines += ["", "**Not caused by the change under test:** "
                      + ", ".join(f"`{item}`" for item in result["exceptions"]["expired_not_from_this_change"])
                      + f" reached the expiry date set when it was reviewed. A maintainer renews it in `{EXCEPTIONS}` "
                      "in its own pull request (a new date, a reason that is still true) or fixes the pin and removes "
                      "the entry; then re-run this check."]
    warnings = result.get("warnings") or [f"exception {item} expires within {EXPIRY_WARNING_DAYS} days"
                                           for item in result["exceptions"].get("expiring_soon") or []]
    if warnings:
        lines += ["", f"Warnings (exceptions that expire within {EXPIRY_WARNING_DAYS} days):"] + [
            f"- {warning}" for warning in warnings]
    if result["exceptions"].get("changed_in_this_change"):
        lines += ["", "The exception file is changed in this change; proposed entries (not applied): "
                  + (", ".join(f"`{item}`" for item in result["exceptions"].get("proposed") or []) or "none")]
    inventory = result.get("inventory") or {}
    if inventory.get("changed_in_this_change"):
        parts = [f"{label}: {', '.join(f'`{item}`' for item in inventory.get(key) or [])}"
                 for key, label in (("rows_added", "rows added"), ("rows_removed", "rows removed"),
                                    ("rows_changed", "rows changed"), ("eval_only_added", "new eval-only (reported, not gated)"),
                                    ("not_dependencies_added", "not_dependencies added (applied once on the base branch)"))
                 if inventory.get(key)]
        lines += ["", "The inventory is changed in this change. " + "; ".join(parts)]
    shown = [item for item in result.get("findings") or [] if not item["disposition"].startswith("copy-of:")
             and (item["disposition"] == "new" or not only_new)]
    if shown:
        lines += ["", "| Manifest | Package | Advisory | Severity | Fixed in | Audience | Disposition | Gated |",
                  "|---|---|---|---|---|---|---|---|"]
        for item in shown[:limit]:
            lines.append(f"| `{item['path']}` | `{item['package']}` | {item['rule']} | {item['severity']} | "
                         f"{item.get('fixed_in') or '-'} | {item['audience']} | "
                         f"{item['disposition']}{' (' + item['exception_id'] + ')' if item.get('exception_id') else ''} | "
                         f"{'yes' if item['gated'] else 'no'} |")
        if len(shown) > limit:
            lines.append(f"| ... | {len(shown) - limit} more in the result artifact | | | | | | |")
    copies = sum(1 for item in result.get("findings") or [] if item["disposition"].startswith("copy-of:"))
    if copies:
        lines += ["", f"{copies} further finding(s) are in generated copies and are reported at their source."]
    return "\n".join(lines) + "\n"


def scheduled_run_issue(root: Path = ROOT):
    """The shared scheduled-run issue helpers (scripts/ci/scheduled_run_issue.py)."""
    spec = importlib.util.spec_from_file_location("scheduled_run_issue", root / "scripts/ci/scheduled_run_issue.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def issue_report(request, repo: str, result: dict | None, status: str, run_url: str,
                 author: str | None = None, tracker=None) -> str:
    """Open, update or close the one issue that tracks the weekly scan, and say what was done.

    Anything to look at -- a verdict other than passed, a missing result, a new finding in any
    manifest (also eval-only and not gated), an expired exception or one that expires within
    EXPIRY_WARNING_DAYS -- opens the issue or, when it is open, replaces its body with the
    current list and comments. A clean run closes it.
    """
    tracker = tracker or scheduled_run_issue()
    author = author or tracker.WORKFLOW_ACCOUNT
    api = f"https://api.github.com/repos/{repo}"
    marker = tracker.marker(ISSUE_JOB)
    number = tracker.open_issue(request, api, ISSUE_JOB, author)
    status = (status or "").strip() or "unknown"
    if result is None:
        verdict, body_result = "not_run", f"The scan job ended `{status}` and left no readable result.\n"
        new = []
    else:
        verdict = result.get("verdict", "not_run")
        body_result = markdown(result, only_new=True)
        new = [item for item in result.get("findings") or [] if item.get("disposition") == "new"]
    exceptions = (result or {}).get("exceptions", {})
    attention = (verdict != "passed" or status != "success" or bool(new) or bool(exceptions.get("expired"))
                 or bool(exceptions.get("expiring_soon")))
    if attention:
        body = (f"{marker}\nThe weekly dependency advisory scan needs a decision. Run: {run_url}\n\n{body_result}\n"
                "For each new finding: upgrade the pin at its source (generated copies follow from "
                "`scripts/sync_skill_assets.py`), or add a dated exception with a reason to "
                f"`{EXCEPTIONS}` in a reviewed pull request. This issue is rewritten by each weekly run and "
                "closed by the first run with nothing to report.")
        if number is None:
            code, created = request("POST", f"{api}/issues", {"title": "Weekly dependency advisory scan needs attention", "body": body})
            if code != 201:
                raise RuntimeError(f"opening the issue: HTTP {code}")
            return f"{ISSUE_JOB}: opened #{created['number']}"
        code, _ = request("PATCH", f"{api}/issues/{number}", {"body": body})
        if code != 200:
            raise RuntimeError(f"updating #{number}: HTTP {code}")
        code, _ = request("POST", f"{api}/issues/{number}/comments",
                          {"body": f"Updated by {run_url}: verdict `{verdict}`, {len(new)} new finding(s)."})
        if code != 201:
            raise RuntimeError(f"commenting on #{number}: HTTP {code}")
        return f"{ISSUE_JOB}: updated #{number}"
    if number is None:
        return f"{ISSUE_JOB}: nothing to report, no open issue"
    code, _ = request("POST", f"{api}/issues/{number}/comments", {"body": f"Nothing to report in {run_url}. Closing."})
    if code != 201:
        raise RuntimeError(f"commenting on #{number}: HTTP {code}")
    code, _ = request("PATCH", f"{api}/issues/{number}", {"state": "closed", "state_reason": "completed"})
    if code != 200:
        raise RuntimeError(f"closing #{number}: HTTP {code}")
    return f"{ISSUE_JOB}: closed #{number}"


# --------------------------------------------------------------------------------------------
# Self-test on the two fixtures


def lockfile_text(packages: list[dict]) -> str:
    """An npm lockfile (lockfileVersion 3) that installs exactly these packages."""
    return json.dumps({
        "name": "fixture", "version": "1.0.0", "lockfileVersion": 3, "requires": True,
        "packages": {"": {"name": "fixture", "version": "1.0.0",
                          "dependencies": {item["name"]: item["version"] for item in packages}},
                     **{f"node_modules/{item['name']}": {"version": item["version"]} for item in packages}},
    }, indent=1) + "\n"


def build_fixture(spec: dict, into: Path) -> list[str]:
    """Write a fixture tree from its JSON description. Pins are assembled here, not committed."""
    files: dict[str, str] = {}
    rows = []
    sources = [(path, "requirements", "".join(f"{item['name']}=={item['version']}\n" for item in packages))
               for path, packages in spec["manifests"].items()]
    sources += [(path, "npm-lockfile", lockfile_text(packages)) for path, packages in spec.get("npm_lockfiles", {}).items()]
    for path, kind, text in sources:
        files[path] = text
        rows.append({"path": path, "kind": kind, "audience": spec["audience"], "pins": "exact"})
        for copy in spec.get("copies", {}).get(path, []):
            files[copy] = text
            rows.append({"path": copy, "kind": kind, "audience": spec["audience"], "pins": "exact", "copy_of": path})
    files.update(spec.get("other_files", {}))
    files[INVENTORY] = json.dumps({"schema": INVENTORY_SCHEMA, "manifests": rows}, indent=1)
    for path, text in files.items():
        (into / path).parent.mkdir(parents=True, exist_ok=True)
        (into / path).write_text(text, encoding="utf-8")
    return sorted(files)


def selftest(osv: Path, root: Path = ROOT, today: dt.date | None = None, runner: Callable = subprocess.run,
             check_binary: bool = True, out=print) -> int:
    """Run the scan on both fixtures; 0 when each ends as its `expect` says, 1 otherwise."""
    failures = []
    for name in ("clean", "flagged"):
        spec = json.loads((root / FIXTURES / name / "fixture.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder).resolve()
            tree = folder / "tree"
            tracked = build_fixture(spec, tree)
            scan = Scan("full", parse_inventory((tree / INVENTORY).read_text()), tracked, Exceptions(), today=today)
            work = folder / "work"
            work.mkdir()
            result = scan_repository(tree, osv, scan, "local", work, runner, check_binary,
                                     plant=spec.get("planted_scanner_config"), head="")
        expect = spec["expect"]
        expected = expect["findings"]  # source path -> the advisory ids it must report
        primary = [item for item in result["findings"] if not item["disposition"].startswith("copy-of:")]
        copies = [item for item in result["findings"] if item["disposition"].startswith("copy-of:")]
        out(f"{name}: verdict {result['verdict']}; {result['reason']}")
        for item in primary:
            out(f"  {item['path']} {item['package']} {item['rule']} {item['severity']} fixed in {item.get('fixed_in') or '-'} "
                f"{item['disposition']} gated={item['gated']}")
        out(f"  {len(copies)} finding(s) in copies, marked copy-of")
        if result["verdict"] != expect["verdict"]:
            failures.append(f"{name}: verdict {result['verdict']}, expected {expect['verdict']}")
        if result["scanned"]["paths"] != expect["scanned_paths"]:
            failures.append(f"{name}: scanned {result['scanned']['paths']} files, expected {expect['scanned_paths']}")
        if not expected and primary:
            failures.append(f"{name}: expected no finding, got {len(primary)}")
        for source, rules in expected.items():
            reported = {item["rule"] for item in primary if item["path"] == source}
            for rule in rules:
                if rule not in reported:
                    failures.append(f"{name}: {rule} not reported at {source}")
        for item in primary:
            if item["path"] not in expected:
                failures.append(f"{name}: a finding is reported at {item['path']}, not at a source")
            if item["gated"] and not item.get("fixed_in"):
                failures.append(f"{name}: {item['rule']} is gated but names no fixed version")
        keys = [(item["path"], item["rule"], item["package"]) for item in primary]
        if len(keys) != len(set(keys)):
            failures.append(f"{name}: an advisory is reported more than once at the source")
        want = sum(len(spec.get("copies", {}).get(item["path"], [])) for item in primary)
        if len(copies) != want:
            failures.append(f"{name}: {len(copies)} copy findings, expected {want}")
        if expect["verdict"] == "failed" and not (any(source in result["reason"] for source in expected)
                                                  and any(item["rule"] in result["reason"] for item in primary)
                                                  and "fixed in " in result["reason"]):
            failures.append(f"{name}: the reason does not name the path, the rule and the fixed version")
    with tempfile.TemporaryDirectory() as folder:
        missing = scan_repository(root, Path(folder) / "no-such-scanner",
                                  Scan("full", {"schema": INVENTORY_SCHEMA, "manifests": []}, [], Exceptions()),
                                  "local", Path(folder), runner, True)
    out(f"missing scanner: verdict {missing['verdict']}; {missing['reason']}")
    if missing["verdict"] != "not_run":
        failures.append("a missing scanner did not end not_run")
    for failure in failures:
        out(f"SELFTEST FAILED: {failure}")
    return 1 if failures else 0


# --------------------------------------------------------------------------------------------
# Command line


def not_run_result(reason: str, event: str, head: str, root: Path = ROOT) -> dict:
    """A result that says the scan did not run, and why. Standard library only."""
    return {"schema": RESULT_SCHEMA, "check": "dependencies", "repository": os.environ.get("GITHUB_REPOSITORY", REPOSITORY),
            "head_sha": head, "checkout_sha": checkout_sha(root), "event": event, "mode": "",
            "scanned": {"description": "", "paths": 0, "digest": ""},
            "tool": {"name": TOOL_NAME, "version": TOOL_VERSION, "sha256": TOOL_SHA256},
            "verdict": "not_run", "reason": reason, "findings": [], "warnings": [],
            "exceptions": {"file": EXCEPTIONS, "expired": [], "expiring_soon": [], "changed_in_this_change": False},
            "inventory": {"file": INVENTORY, "problems": []}}


EXIT_CODES = {"passed": 0, "failed": 1}  # anything else, not_run included, exits 2


def report(result: dict, out: Path) -> int:
    """Write the result and the job summary; return the exit code of the verdict."""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    text = markdown(result)
    print(text)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for warning in result.get("warnings") or []:
            print(f"::warning title=Dependency advisory exception::{warning}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(text)
    return EXIT_CODES.get(result.get("verdict"), 2)


def ensure_result(out: Path, steps: list[tuple[str, str]], event: str, head: str) -> int:
    """After the scan job's steps: keep the scan's result, or write a not_run result saying why.

    The scan step writes the result only when it runs. When an earlier step (installing the
    scanner, the fixture self-test) failed, or the scan step ended without a readable result,
    this writes a not_run result naming the step, so a later gate never finds no artifact.
    """
    outcomes = dict(steps)
    if outcomes.get("scan") in {"success", "failure"}:
        try:
            kept = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            kept = None
        if isinstance(kept, dict) and kept.get("verdict") in {"passed", "failed", "not_run"}:
            print(f"kept the scan's result: verdict {kept['verdict']}")
            return 0
    failed = [(name, outcome or "not reported") for name, outcome in steps if outcome != "success"]
    if failed:
        reason = (f"the scan did not run to a result: step {failed[0][0]} ended {failed[0][1]}"
                  + "".join(f", step {name} ended {outcome}" for name, outcome in failed[1:])
                  + "; a missing or broken scanner or a failed fixture self-test is never a pass")
    else:
        reason = "the scan step succeeded but left no readable result"
    return report(not_run_result(reason, event, head), out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    scan_cmd = commands.add_parser("scan")
    scan_cmd.add_argument("--osv", required=True, type=Path)
    scan_cmd.add_argument("--event", default="local")
    scan_cmd.add_argument("--base", help=f"base revision on a pull request (default {DEFAULT_BASE}, the merge commit's base)")
    scan_cmd.add_argument("--head-sha", default="", help="the commit the result is about (on a pull request, its head commit)")
    scan_cmd.add_argument("--out", type=Path, default=Path("security-result.json"))
    scan_cmd.add_argument("--root", type=Path, default=ROOT)
    scan_cmd.add_argument("--today", type=dt.date.fromisoformat)
    test_cmd = commands.add_parser("selftest")
    test_cmd.add_argument("--osv", required=True, type=Path)
    ensure_cmd = commands.add_parser("ensure-result", help="write a not_run result when the scan step left none")
    ensure_cmd.add_argument("--out", type=Path, required=True)
    ensure_cmd.add_argument("--step", action="append", default=[], metavar="NAME=OUTCOME",
                            help="a step of the scan job and its outcome, in order (install, selftest, scan)")
    ensure_cmd.add_argument("--event", default="local")
    ensure_cmd.add_argument("--head-sha", default="")
    issue_cmd = commands.add_parser("issue")
    issue_cmd.add_argument("--result", type=Path, required=True)
    issue_cmd.add_argument("--status", required=True)
    issue_cmd.add_argument("--run-url", required=True)
    issue_cmd.add_argument("--dry-run", action="store_true", help="print the issue body instead of writing it")
    args = parser.parse_args(argv)

    if args.command == "selftest":
        return selftest(args.osv.resolve())

    if args.command == "ensure-result":
        steps = [tuple(item.split("=", 1)) if "=" in item else (item, "") for item in args.step]
        return ensure_result(args.out, steps, args.event, head_sha(ROOT, args.head_sha))

    if args.command == "issue":
        try:
            result = json.loads(args.result.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = None
        if args.dry_run:
            print(markdown(result) if result else "no readable result")
            return 0
        tracker = scheduled_run_issue()
        repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
        if not (repo and token):
            print("GITHUB_TOKEN and GITHUB_REPOSITORY are needed", file=sys.stderr)
            return 2
        try:
            print(issue_report(tracker.http_request(token), repo, result, args.status, args.run_url, tracker=tracker))
        except (RuntimeError, OSError, ValueError) as error:
            print(f"could not write the dependency-advisory issue: {error}", file=sys.stderr)
            return 1
        return 0

    root = args.root.resolve()
    today = args.today or dt.date.today()  # the check uses today's date; the unit tests pass a fixed one
    head = head_sha(root, args.head_sha)
    with tempfile.TemporaryDirectory() as folder:
        try:
            scan = build_scan(root, args.event, args.base, today)
        except Exception as error:  # no inventory, no base commit, no git: not a pass
            result = not_run_result(f"could not read the inventory, the exceptions or the base commit: "
                                    f"{type(error).__name__}: {str(error)[:200]}", args.event, head, root)
        else:
            result = scan_repository(root, args.osv.resolve(), scan, args.event, Path(folder).resolve(), head=head)
    return report(result, args.out)


if __name__ == "__main__":
    sys.exit(main())
