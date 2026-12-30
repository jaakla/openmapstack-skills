#!/usr/bin/env python3
"""Scan the installable skill bundles for unsafe instructions and scripts (#288).

The scanner is the Cisco AI Defense skill-scanner, pinned in
`security/skills/requirements.txt`, run with its offline analyzers only: no LLM,
no meta-analyzer, no VirusTotal, no AI Defense API and no OSV lookup. In CI it
runs inside Bubblewrap without a network. It reads the bundles; it never runs
them.

Commands:

* ``scan`` first reads what the commit installs from git: every file under
  `skills/`, `collection.json` and the exceptions file. Only then does it run any
  repository code: it builds the bundles with `scripts/build-claude-skill-package.sh`
  and checks that each bundle equals its folder in that snapshot. A skill folder
  that `collection.json` does not list is scanned from the snapshot and fails the
  check, as do a symbolic link under `skills/` and a `SKILL.md` outside it. It
  scans each bundle, applies the reviewed exceptions and writes
  `security-result.json`. On a pull request it scans the bundles the change
  touches and reads the exceptions from the base commit, so an exception added in
  the same change does not apply yet.
* ``fixtures`` scans the committed clean and flagged fixtures and checks that the
  clean one passes and the flagged one fails with its expected path and rule.
* ``verify`` checks that a result applies to a given bundle by its digest.

Reports name skill, path, rule, severity, line and disposition; never the
scanner's snippet or match text. See docs/maintainers/security-skills.md.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    # Appended, not prepended: a module a change adds at the repository root cannot
    # shadow the standard library or PyYAML. CI also runs this script with `python -I`,
    # so the script's own folder is not on the path either.
    sys.path.append(str(ROOT))

CHECK = "skills"
SCHEMA = "openmapstack-security-result/v1"
REPOSITORY = "jaakla/openmapstack-skills"
TOOL_NAME = "cisco-ai-skill-scanner"
TOOL_VERSION = "2.3.4"
# sha256 of cisco_ai_skill_scanner-2.3.4-...-manylinux_2_17_x86_64.whl, the file CI
# installs; requirements.txt pins it and every dependency.
TOOL_SHA256 = "9739d368fe5b4edd7baabc24d92568ae084502a3eeae17e3a20a947fd6818a37"
# The analyzers that run without a model, a key or a network.
SCANNER_ARGS = ("--use-behavioral", "--policy", "balanced", "--format", "json")
REQUIRED_ANALYZERS = ("static_analyzer", "behavioral_analyzer")
EXCEPTIONS_FILE = "security/skills/exceptions.yaml"
FIXTURES = "tests/fixtures/security/skills"
GATE_SEVERITIES = ("CRITICAL", "HIGH")
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")
MAX_EXCEPTION_DAYS = 186
# What the packager leaves out of a bundle (scripts/build-claude-skill-package.sh).
# The `skills` CLI would still install such a file, so finding one fails the check.
PACKAGER_SKIPS = "__pycache__, *.pyc, .DS_Store, .env, .env.*"
# Every file the job runs or reads to reach its verdict. A pull request runs its own copy of
# each, so a change to one sets scope.check_changed_in_this_change and rescans every bundle.
# The exceptions file is listed here too, but has its own base-commit rule (see run_scan).
CHECK_PATHS = (
    ".github/workflows/security-skills.yml",
    "scripts/security/skills.py",
    "scripts/__init__.py",                    # would run on `from scripts import ...`
    "scripts/sync_skill_assets.py",           # imported by this script; run by the packager
    "scripts/build-claude-skill-package.sh",  # builds the bundles
    "scripts/ci/install-skill-scanner.sh",
    "scripts/ci/enable-bwrap.sh",             # decides what `bwrap` is
    "collection.json",
    "security/skills/",
    "tests/fixtures/security/skills/",
)
EXIT = {"passed": 0, "failed": 1, "not_run": 2}


class NotRun(Exception):
    """The scan produced no trustworthy result."""


class ExceptionsError(Exception):
    """The exceptions file is not valid."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest_digest(files: dict[str, str]) -> str:
    """sha256 over the sorted `path<TAB>sha256` lines of a file manifest."""
    lines = "".join(f"{path}\t{files[path]}\n" for path in sorted(files))
    return "sha256:" + sha256_bytes(lines.encode("utf-8"))


def touches(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path == prefix or (prefix.endswith("/") and path.startswith(prefix)) for prefix in prefixes)


def packager_skips(relative: str) -> bool:
    parts = PurePosixPath(relative).parts
    name = parts[-1]
    return ("__pycache__" in parts or name.endswith(".pyc") or name in (".DS_Store", ".env")
            or name.startswith(".env."))


# --- what a bundle holds and where each file comes from -----------------------------------------

def collection(root: Path) -> list[dict]:
    return json.loads((root / "collection.json").read_text(encoding="utf-8"))["skills"]


def copy_sources(root: Path, skills: list[dict] | None = None) -> dict[str, str]:
    """Map each generated copy inside a skill to its canonical source, as repository paths.

    Mirrors `scripts/sync_skill_assets.py`; a unit test holds the two to the same targets.
    """
    from scripts import sync_skill_assets  # repository code: imported after the snapshot

    sources: dict[str, str] = {}
    generalist = "skills/open-map-stack/references"
    examples = {
        "tartu-development": sync_skill_assets.EXAMPLE_FILES,
        "delivery-profiles": sync_skill_assets.DELIVERY_EXAMPLE_FILES,
        "established-stack": sync_skill_assets.STACK_EXAMPLE_FILES,
        "raster-access": sync_skill_assets.RASTER_EXAMPLE_FILES,
    }
    for skill in skills if skills is not None else collection(root):
        target = skill["path"].rstrip("/")
        if skill.get("project_assets", False):
            for source in sorted((root / "templates").iterdir()):
                if source.is_file():
                    sources[f"{target}/templates/{source.name}"] = f"templates/{source.name}"
            for example, files in examples.items():
                for relative in files:
                    sources[f"{target}/examples/{example}/{relative}"] = f"examples/{example}/{relative}"
            sources[f"{target}/examples/tartu-development/PACKAGE-NOTES.md"] = "scripts/sync_skill_assets.py"
            for schema in ("project-v1.schema.json", "findings-v1.schema.json"):
                sources[f"{target}/schemas/{schema}"] = f"openmapstack/schemas/{schema}"
        for reference in skill["shared_references"]:
            sources[f"{target}/references/{reference}"] = f"{generalist}/{reference}"
    return sources


def skills_for_changes(root: Path, changed: list[str], skills: list[dict] | None = None,
                       sources: dict[str, str] | None = None) -> tuple[list[str], str]:
    """The listed skills whose bundles a change touches, and why."""
    skills = skills if skills is not None else collection(root)
    names = [skill["name"] for skill in skills]
    if any(touches(path, CHECK_PATHS) for path in changed):
        return names, "the change touches the packaging or this check, so every bundle is scanned"
    sources = sources if sources is not None else copy_sources(root, skills)
    touched = set()
    for path in changed:
        for skill in skills:
            prefix = skill["path"].rstrip("/") + "/"
            if path.startswith(prefix):
                touched.add(skill["name"])
        for target, source in sources.items():
            if source == path:
                touched.update(skill["name"] for skill in skills
                               if target.startswith(skill["path"].rstrip("/") + "/"))
    if not touched:
        return names, "the change touches no skill bundle, so every bundle is scanned"
    chosen = [name for name in names if name in touched]
    return chosen, "the change touches these bundles: " + ", ".join(chosen)


@dataclasses.dataclass
class Bundle:
    name: str
    directory: Path            # the extracted bundle, <directory>/SKILL.md
    files: dict[str, str]      # path inside the skill -> sha256
    repo_prefix: str           # where the files live in the repository, e.g. skills/spatial-sql/

    @property
    def digest(self) -> str:
        return manifest_digest({f"{self.name}/{path}": sha for path, sha in self.files.items()})


def tree_files(directory: Path) -> dict[str, str]:
    return {path.relative_to(directory).as_posix(): sha256_bytes(path.read_bytes())
            for path in sorted(directory.rglob("*")) if path.is_file()}


def zip_manifest(path: Path) -> dict[str, str]:
    """`<skill>/<path>` -> sha256 for every file in a bundle zip."""
    with zipfile.ZipFile(path) as archive:
        return {info.filename: sha256_bytes(archive.read(info)) for info in archive.infolist()
                if not info.is_dir()}


def extract_bundle(zip_path: Path, name: str, target: Path) -> dict[str, str]:
    files = {}
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            member = PurePosixPath(info.filename)
            if member.is_absolute() or ".." in member.parts or member.parts[0] != name or len(member.parts) < 2:
                raise NotRun(f"bundle {zip_path.name} holds an unexpected member path")
            relative = PurePosixPath(*member.parts[1:]).as_posix()
            data = archive.read(info)
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            files[relative] = sha256_bytes(data)
    return files


@dataclasses.dataclass
class Snapshot:
    """What one commit installs, read from git objects before any repository code runs."""
    commit: str
    files: dict[str, bytes]      # every regular file under skills/, by repository path
    links: list[str]             # symbolic links and submodules under skills/
    manifests_outside: list[str]  # SKILL.md files outside skills/
    collection: list[dict]
    exceptions: str | None

    def sha256(self, prefix: str) -> dict[str, str]:
        """path inside the folder -> sha256, for the files under `prefix`."""
        return {path[len(prefix):]: sha256_bytes(data) for path, data in self.files.items()
                if path.startswith(prefix)}

    def folders(self) -> list[str]:
        """The top-level folders under skills/, each a skill an installer would find."""
        return sorted({path.split("/")[1] for path in [*self.files, *self.links] if path.count("/") >= 2})


def read_blobs(root: Path, objects: list[str]) -> dict[str, bytes]:
    request = "".join(f"{obj}\n" for obj in objects).encode()
    result = subprocess.run(["git", "cat-file", "--batch"], cwd=root, input=request, capture_output=True)
    if result.returncode:
        raise NotRun("git cannot read the files of the commit")
    blobs, data, position = {}, result.stdout, 0
    for obj in objects:
        end = data.index(b"\n", position)
        header = data[position:end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise NotRun(f"git cannot read object {obj}")
        size = int(header[2])
        blobs[obj] = data[end + 1:end + 1 + size]
        position = end + 1 + size + 1
    return blobs


def take_snapshot(root: Path) -> Snapshot:
    """Read skills/, collection.json and the exceptions file from the checked-out commit.

    The packager and `scripts/sync_skill_assets.py` are repository code that a change can
    edit; the bundle they build is compared with this snapshot, which they cannot alter.
    """
    resolved = git(root, "rev-parse", "--verify", "HEAD^{commit}", check=False)
    if resolved.returncode:
        raise NotRun("the folder is not a git checkout with a commit; the check scans what a commit installs")
    commit = resolved.stdout.strip()
    dirty = git(root, "status", "--porcelain", "--untracked-files=all", "--",
                "skills", "collection.json", EXCEPTIONS_FILE, check=False)
    if dirty.returncode or dirty.stdout.strip():
        raise NotRun("skills/, collection.json or the exceptions file differ from the commit "
                     f"{commit[:12]}; the check scans what a commit installs, so commit or stash first")
    listing = subprocess.run(["git", "ls-tree", "-r", "-z", "--full-tree", commit], cwd=root,
                             capture_output=True)
    if listing.returncode:
        raise NotRun(f"git cannot list the files of the commit {commit[:12]}")
    wanted, links, outside = {}, [], []
    for record in listing.stdout.split(b"\0"):
        if not record:
            continue
        meta, raw_path = record.split(b"\t", 1)
        mode, _, obj = meta.decode().split()
        path = raw_path.decode("utf-8", "surrogateescape")
        if path.startswith("skills/"):
            if mode in ("100644", "100755"):
                wanted[path] = obj
            else:  # 120000 symbolic link, 160000 submodule
                links.append(path)
        elif PurePosixPath(path).name == "SKILL.md":
            outside.append(path)
        elif path in ("collection.json", EXCEPTIONS_FILE) and mode in ("100644", "100755"):
            wanted[path] = obj
    blobs = read_blobs(root, sorted(set(wanted.values())))
    files = {path: blobs[obj] for path, obj in wanted.items() if path.startswith("skills/")}
    if "collection.json" not in wanted:
        raise NotRun(f"the commit {commit[:12]} has no collection.json")
    try:
        skills = json.loads(blobs[wanted["collection.json"]].decode("utf-8"))["skills"]
    except (ValueError, KeyError, TypeError) as error:
        raise NotRun("collection.json has no readable skills list") from error
    exceptions = (blobs[wanted[EXCEPTIONS_FILE]].decode("utf-8") if EXCEPTIONS_FILE in wanted else None)
    return Snapshot(commit, files, sorted(links), sorted(outside), skills, exceptions)


def structure_problems(snapshot: Snapshot) -> tuple[list[str], list[str]]:
    """Problems in what the commit installs, and the unlisted skill folders that hold a SKILL.md."""
    listed = {skill["path"].rstrip("/") + "/" for skill in snapshot.collection}
    problems, unlisted = [], []
    for path in snapshot.links:
        problems.append(f"{path} is a symbolic link or submodule; an installer may follow it but this check "
                        "does not, so what it points to is not scanned")
    for path in sorted(p for p in snapshot.files if p.count("/") == 1):
        problems.append(f"{path} lies directly in skills/, outside every skill folder; no bundle holds it, "
                        "so it is not scanned")
    for folder in snapshot.folders():
        prefix = f"skills/{folder}/"
        if prefix in listed:
            continue
        if f"{prefix}SKILL.md" in snapshot.files:
            unlisted.append(folder)
            problems.append(f"{prefix} is a skill the skills CLI and the plugin install, but collection.json "
                            "does not list it, so no zip is built for it; it was scanned from the commit")
        else:
            problems.append(f"{prefix} holds no SKILL.md and collection.json does not list it; not scanned")
    for path in snapshot.manifests_outside:
        problems.append(f"{path} is a SKILL.md outside skills/; an installer that searches the repository "
                        "may install it, and this check does not scan it")
    return problems, unlisted


def packager_environment() -> dict[str, str]:
    """The caller's environment, but no module beside a script or in the working folder is importable
    ahead of the standard library (PYTHONSAFEPATH, Python 3.11+)."""
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    environment.update(PYTHONSAFEPATH="1", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    return environment


def build_bundles(root: Path, names: list[str], work: Path, skills: list[dict]) -> list[Bundle]:
    """Build the bundles with the repository's packaging script and extract them."""
    if not names:
        return []
    out = work / "zips"
    command = ["bash", str(root / "scripts/build-claude-skill-package.sh"), "--out", str(out), *names]
    result = subprocess.run(command, cwd=root, capture_output=True, text=True, env=packager_environment())
    if result.returncode:
        raise NotRun("the bundle build failed: scripts/build-claude-skill-package.sh exited "
                     f"{result.returncode}: {result.stderr.strip()[-300:]}")
    paths = {skill["name"]: skill["path"].rstrip("/") + "/" for skill in skills}
    bundles = []
    for name in names:
        zip_path = out / f"{name}.zip"
        if not zip_path.is_file():
            raise NotRun(f"the bundle build wrote no {name}.zip")
        directory = work / "bundles" / name
        files = extract_bundle(zip_path, name, directory)
        bundles.append(Bundle(name, directory, files, paths[name]))
    return bundles


def snapshot_bundle(snapshot: Snapshot, folder: str, work: Path) -> Bundle:
    """A skill folder that no zip is built for, written out from the snapshot to be scanned."""
    prefix = f"skills/{folder}/"
    directory = work / "bundles" / folder
    for path, data in snapshot.files.items():
        if path.startswith(prefix):
            destination = directory / path[len(prefix):]
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
    return Bundle(folder, directory, snapshot.sha256(prefix), prefix)


def completeness_problems(snapshot: Snapshot, bundle: Bundle) -> list[str]:
    """Differences between the bundle and the folder the commit installs."""
    installed = snapshot.sha256(bundle.repo_prefix)
    links = {path[len(bundle.repo_prefix):] for path in snapshot.links if path.startswith(bundle.repo_prefix)}
    problems = []
    for path in sorted(set(installed) - set(bundle.files)):
        why = "the packager skips it" if packager_skips(path) else "it is missing from the bundle"
        problems.append(f"{bundle.repo_prefix}{path} is installed by the skills CLI but {why}; not scanned")
    for path in sorted(set(bundle.files) - set(installed) - links):
        problems.append(f"{bundle.repo_prefix}{path} is in the bundle but not in the commit")
    for path in sorted(set(bundle.files) & set(installed)):
        if bundle.files[path] != installed[path]:
            problems.append(f"{bundle.repo_prefix}{path} differs between the bundle and the commit")
    return problems


# --- the scanner ---------------------------------------------------------------------------------

def scanner_command(scanner: str, directory: Path, output: Path, sandbox: bool) -> list[str]:
    command = [scanner, "scan", str(directory), *SCANNER_ARGS, "--output", str(output)]
    if not sandbox:
        return command
    # No network and a read-only view of the host; only the report folder (with HOME) is writable.
    return ["bwrap", "--unshare-user", "--unshare-net", "--die-with-parent",
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--bind", str(output.parent), str(output.parent), "--", *command]


def scanner_environment(home: Path) -> dict[str, str]:
    """A bare environment: no API key of any provider reaches the scanner."""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "LANG": "C.UTF-8",
            "NO_COLOR": "1"}


def check_scanner(scanner: str | None) -> str:
    if not scanner:
        raise NotRun("no scanner was given (--scanner)")
    path = shutil.which(scanner)
    if not path:
        raise NotRun(f"the scanner {scanner} is not installed")
    try:
        with tempfile.TemporaryDirectory(prefix="skill-scan-home-") as home:
            result = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=120,
                                    env=scanner_environment(Path(home)))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NotRun(f"the scanner could not start: {error}") from error
    version = (result.stdout or result.stderr).strip()
    if result.returncode or version != f"skill-scanner {TOOL_VERSION}":
        raise NotRun(f"the scanner reports {version!r}, expected 'skill-scanner {TOOL_VERSION}'")
    return path


def scan_bundle(scanner: str, bundle: Bundle, reports: Path, sandbox: bool) -> list[dict]:
    """Run the scanner on one extracted bundle; return its findings as path/rule/severity/line."""
    if not bundle.files:
        raise NotRun(f"bundle {bundle.name} holds no files")
    before = tree_files(bundle.directory)
    reports.mkdir(parents=True, exist_ok=True)
    output = reports / f"{bundle.name}.json"
    output.unlink(missing_ok=True)
    home = reports / "home"
    home.mkdir(exist_ok=True)
    try:
        result = subprocess.run(scanner_command(scanner, bundle.directory, output, sandbox),
                                capture_output=True, text=True, timeout=1800, env=scanner_environment(home))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NotRun(f"the scanner could not run on {bundle.name}: {error}") from error
    if result.returncode:
        raise NotRun(f"the scanner exited {result.returncode} on {bundle.name} (crash or sandbox failure)")
    try:
        report = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise NotRun(f"the scanner wrote no readable report for {bundle.name}") from error
    if not isinstance(report, dict) or not isinstance(report.get("findings"), list):
        raise NotRun(f"the scanner report for {bundle.name} has no findings list")
    if report.get("skill_name") != bundle.name:
        raise NotRun(f"the scanner report names skill {report.get('skill_name')!r}, not {bundle.name}")
    missing = [name for name in REQUIRED_ANALYZERS if name not in report.get("analyzers_used", [])]
    if missing:
        raise NotRun(f"the scanner did not run {', '.join(missing)} on {bundle.name}")
    if tree_files(bundle.directory) != before:
        raise NotRun(f"bundle {bundle.name} changed while it was scanned")
    findings = []
    for item in report["findings"]:
        severity = str(item.get("severity", "")).upper()
        rule = item.get("rule_id")
        if severity not in SEVERITIES or not rule:
            raise NotRun(f"the scanner report for {bundle.name} has a finding without rule or severity")
        # A finding about the skill as a whole has no file; it concerns the manifest.
        path = item.get("file_path") or "SKILL.md"
        findings.append({"path": PurePosixPath(path).as_posix(), "rule": str(rule),
                         "severity": severity, "line": item.get("line_number")})
    # The raw report carries snippets; it never leaves the runner.
    output.unlink(missing_ok=True)
    return findings


# --- exceptions ----------------------------------------------------------------------------------

@dataclasses.dataclass
class Exception_:
    id: str
    kind: str
    path: str
    rule: str
    count: int
    reason: str
    reviewed: dt.date
    expires: dt.date


GLOB = re.compile(r"[*?\[]")


def parse_exceptions(text: str | None, today: dt.date) -> tuple[list[Exception_], list[str]]:
    """Return the exceptions and the ids of the expired ones; raise ExceptionsError if invalid."""
    if text is None:
        return [], []
    import yaml  # from the scanner's pinned venv; not needed to report a missing scanner

    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as error:
        raise ExceptionsError(f"not valid YAML: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("exceptions", []), list):
        raise ExceptionsError("the file must hold a mapping with an `exceptions` list")
    entries, expired, seen = [], [], set()
    for number, raw in enumerate(data.get("exceptions") or [], 1):
        where = f"entry {number}"
        if not isinstance(raw, dict):
            raise ExceptionsError(f"{where} is not a mapping")
        missing = [key for key in ("id", "kind", "path", "rule", "count", "reason", "reviewed", "expires")
                   if raw.get(key) in (None, "")]
        if missing:
            raise ExceptionsError(f"{where} lacks {', '.join(missing)}")
        ident = str(raw["id"])
        where = f"exception {ident}"
        if ident in seen:
            raise ExceptionsError(f"{where} is listed twice")
        seen.add(ident)
        if raw["kind"] not in ("baseline", "exception"):
            raise ExceptionsError(f"{where}: kind must be baseline or exception")
        rule, path = str(raw["rule"]), str(raw["path"])
        if not re.fullmatch(r"[A-Za-z0-9_]+", rule):
            raise ExceptionsError(f"{where}: rule must be one literal rule id, not a pattern")
        parts = PurePosixPath(path).parts
        if (path.startswith("/") or ".." in parts or not parts or GLOB.search(parts[0])
                or "**" in path or (len(parts) < 2 and GLOB.search(path))):
            raise ExceptionsError(f"{where}: path must be a repository path or a narrow glob; "
                                  "no `**`, no pattern in its first folder")
        if not isinstance(raw["count"], int) or raw["count"] < 1:
            raise ExceptionsError(f"{where}: count must be a positive whole number")
        dates = {}
        for key in ("reviewed", "expires"):
            value = raw[key]
            if isinstance(value, str):
                try:
                    value = dt.date.fromisoformat(value)
                except ValueError as error:
                    raise ExceptionsError(f"{where}: {key} must be YYYY-MM-DD") from error
            if not isinstance(value, dt.date):
                raise ExceptionsError(f"{where}: {key} must be YYYY-MM-DD")
            dates[key] = value
        if (dates["expires"] - dates["reviewed"]).days > MAX_EXCEPTION_DAYS:
            raise ExceptionsError(f"{where}: expires more than {MAX_EXCEPTION_DAYS} days after its review")
        entry = Exception_(ident, raw["kind"], path, rule, raw["count"], str(raw["reason"]),
                           dates["reviewed"], dates["expires"])
        if entry.expires < today:
            expired.append(ident)
        entries.append(entry)
    return entries, expired


# --- findings, dispositions and the verdict -------------------------------------------------------

def assemble(scans: list[tuple[Bundle, list[dict]]], sources: dict[str, str]) -> list[dict]:
    """One record per finding at its source; every shipped copy is marked copy-of the source."""
    records, seen = [], {}
    for bundle, findings in scans:
        for finding in findings:
            installed = bundle.repo_prefix + finding["path"]
            source = sources.get(installed, installed)
            key = (source, finding["rule"], finding["line"])
            if key not in seen:
                seen[key] = True
                records.append({"skill": bundle.name, "path": source, "rule": finding["rule"],
                                "severity": finding["severity"], "line": finding["line"], "disposition": "new"})
            if source != installed:
                records.append({"skill": bundle.name, "path": installed, "rule": finding["rule"],
                                "severity": finding["severity"], "line": finding["line"],
                                "disposition": f"copy-of:{source}"})
    return records


def apply_exceptions(records: list[dict], exceptions: list[Exception_]) -> list[str]:
    """Set the disposition of each source record; return notes on exceptions that did not cover."""
    notes = []
    groups: dict[tuple[str, str], list[dict]] = {}
    for record in records:
        if not record["disposition"].startswith("copy-of:"):
            groups.setdefault((record["path"], record["rule"]), []).append(record)
    for (path, rule), group in sorted(groups.items()):
        match = next((entry for entry in exceptions
                      if entry.rule == rule and fnmatch.fnmatchcase(path, entry.path)), None)
        if match is None:
            continue
        if len(group) > match.count:
            notes.append(f"exception {match.id} covers {match.count} {rule} finding(s) in {path}, "
                         f"the scan found {len(group)}: all are new")
            continue
        for record in group:
            record["disposition"] = "baseline" if match.kind == "baseline" else "excepted"
            record["exception_id"] = match.id
    return notes


def gating(records: list[dict]) -> list[dict]:
    return [record for record in records
            if record["disposition"] == "new" and record["severity"] in GATE_SEVERITIES]


def result_document(*, event: str, head: str, description: str, bundles: list[Bundle], verdict: str,
                    reason: str, findings: list[dict], expired: list[str], changed: bool,
                    scope: dict) -> dict:
    files = {f"{bundle.name}/{path}": sha for bundle in bundles for path, sha in bundle.files.items()}
    return {
        "schema": SCHEMA,
        "check": CHECK,
        "repository": REPOSITORY,
        "head_sha": head,
        "event": event,
        "scanned": {
            "description": description,
            "paths": len(files),
            "digest": manifest_digest(files) if files else None,
            "bundles": [{"skill": bundle.name, "files": len(bundle.files), "digest": bundle.digest}
                        for bundle in bundles],
        },
        "tool": {"name": TOOL_NAME, "version": TOOL_VERSION, "sha256": TOOL_SHA256},
        "verdict": verdict,
        "reason": reason,
        "findings": findings,
        "exceptions": {"file": EXCEPTIONS_FILE, "expired": expired, "changed_in_this_change": changed},
        "scope": scope,
    }


def print_findings(findings: list[dict]) -> None:
    for record in findings:
        line = f":{record['line']}" if record.get("line") else ""
        extra = f" ({record['exception_id']})" if record.get("exception_id") else ""
        print(f"  {record['severity']:<8} {record['rule']:<40} {record['skill']}  {record['path']}{line}  "
              f"{record['disposition']}{extra}")


# --- git -----------------------------------------------------------------------------------------

def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=check)


def head_sha(root: Path) -> str:
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"]
    result = git(root, "rev-parse", "HEAD", check=False)
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def file_at(root: Path, ref: str, path: str) -> str | None:
    result = git(root, "show", f"{ref}:{path}", check=False)
    return result.stdout if result.returncode == 0 else None


# --- commands ------------------------------------------------------------------------------------

def run_scan(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    out = Path(args.output).resolve()
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    event = args.event
    head = head_sha(root)
    bundles: list[Bundle] = []
    findings: list[dict] = []
    expired: list[str] = []
    changed_exceptions = False
    scope: dict = {"mode": "all", "base": None, "check_changed_in_this_change": False}
    description = "no bundle"

    def finish(verdict: str, reason: str) -> int:
        document = result_document(event=event, head=head, description=description, bundles=bundles,
                                   verdict=verdict, reason=reason, findings=findings, expired=expired,
                                   changed=changed_exceptions, scope=scope)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        for bundle in bundles:
            print(f"bundle {bundle.name}: {len(bundle.files)} files, {bundle.digest}")
        print_findings(findings)
        print(f"verdict: {verdict}: {reason}")
        print(f"result: {out}")
        return EXIT[verdict]

    try:
        # Read what the commit installs before any repository code runs: the packager
        # and sync_skill_assets.py are code a change can edit.
        snapshot = take_snapshot(root)
        structure, unlisted = structure_problems(snapshot)
        names = [skill["name"] for skill in snapshot.collection]
        head_exceptions = snapshot.exceptions
        exceptions_text = head_exceptions
        notes = []
        if event == "pull_request":
            if not args.base:
                raise NotRun("a pull request scan needs --base, the base commit")
            diff = git(root, "diff", "--no-renames", "--name-only", args.base, snapshot.commit, check=False)
            if diff.returncode:
                raise NotRun(f"git cannot compare the base commit {args.base} with HEAD")
            changed = [line for line in diff.stdout.splitlines() if line]
            check_changed = any(path != EXCEPTIONS_FILE and touches(path, CHECK_PATHS) for path in changed)
            names, why = skills_for_changes(root, changed, snapshot.collection)
            scope.update(mode="changed", base=args.base, reason=why, check_changed_in_this_change=check_changed)
            base_exceptions = file_at(root, args.base, EXCEPTIONS_FILE)
            changed_exceptions = base_exceptions != head_exceptions
            if base_exceptions is None:
                notes.append("the base commit has no exceptions file; this change adds it, so its own file applies")
            else:
                exceptions_text = base_exceptions
                if changed_exceptions:
                    notes.append("this change edits the exceptions file; an exception it adds applies only "
                                 "after it is merged")
            if scope["check_changed_in_this_change"]:
                notes.append("this change edits the check itself; a pull request runs its own copy of the check")
        scanner = check_scanner(args.scanner)
        try:
            # Coverage: on a pull request a finding counts as covered only if both the base
            # commit's file and the changed file cover it, so a change can neither add an
            # exception for itself nor drop one unnoticed. Expiry: judged on the changed file,
            # the one in force after the merge, so a reviewed renewal can pass.
            head_entries, expired = parse_exceptions(head_exceptions, today)
            exceptions, _ = parse_exceptions(exceptions_text, today)
        except ExceptionsError as error:
            raise NotRun(f"{EXCEPTIONS_FILE} is not valid: {error}") from error
        sources = copy_sources(root, snapshot.collection)
        with tempfile.TemporaryDirectory(prefix="skill-bundles-") as temporary:
            work = Path(temporary)
            built = build_bundles(root, names, work, snapshot.collection)
            bundles = built + [snapshot_bundle(snapshot, folder, work) for folder in unlisted]
            if not bundles:
                raise NotRun("no bundle was scanned: collection.json lists no skill to scan and skills/ "
                             "holds no other skill folder")
            description = (f"{len(built)} skill bundle(s) built by scripts/build-claude-skill-package.sh "
                           f"from {snapshot.commit[:12]}: {', '.join(b.name for b in built) or 'none'}")
            if unlisted:
                description += f"; {len(unlisted)} unlisted skill folder(s) read from the commit: {', '.join(unlisted)}"
            problems = structure + [problem for bundle in built for problem in completeness_problems(snapshot, bundle)]
            scans = [(bundle, scan_bundle(scanner, bundle, work / "reports", args.sandbox)) for bundle in bundles]
        findings = assemble(scans, sources)
        notes += apply_exceptions(findings, exceptions)
        if exceptions_text != head_exceptions:
            after = [dict(record, disposition="new") if not record["disposition"].startswith("copy-of:")
                     else dict(record) for record in findings]
            apply_exceptions(after, head_entries)
            for record, merged in zip(findings, after):
                if record["disposition"] in ("baseline", "excepted") and merged["disposition"] == "new":
                    record["disposition"] = "new"
                    record.pop("exception_id", None)
                    notes.append(f"this change removes or narrows the exception for {record['rule']} "
                                 f"in {record['path']}")
    except NotRun as error:
        return finish("not_run", str(error))
    for note in notes:
        print(f"note: {note}")
    reasons = []
    if problems:
        reasons.append("what the commit installs is not what was scanned: " + "; ".join(problems))
    if expired:
        reasons.append("expired exception(s): " + ", ".join(expired))
    blocking = gating(findings)
    if blocking:
        reasons.append(f"{len(blocking)} new finding(s) at {' or '.join(GATE_SEVERITIES)}: " + "; ".join(
            f"{r['skill']} {r['path']} {r['rule']}" for r in blocking))
    if reasons:
        return finish("failed", " | ".join(reasons + notes))
    lower = [r for r in findings if r["disposition"] == "new"]
    summary = (f"no new finding at {' or '.join(GATE_SEVERITIES)}; {len(lower)} new lower-severity finding(s) "
               "reported, not gated") if lower else "no new finding"
    return finish("passed", "; ".join([summary, *notes]))


def materialize_fixture(source: Path, target: Path) -> None:
    """Copy a committed fixture, dropping the `.fixture` suffix that keeps it inert in the repository."""
    for path in sorted(source.rglob("*")):
        if path.is_file():
            relative = path.relative_to(source).as_posix().removesuffix(".fixture")
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)


def run_fixtures(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    out = Path(args.output).resolve()
    base = root / FIXTURES
    expected = json.loads((base / "flagged" / "expected.json").read_text(encoding="utf-8"))
    head = head_sha(root)
    outcome: dict[str, dict] = {}
    try:
        scanner = check_scanner(args.scanner)
        with tempfile.TemporaryDirectory(prefix="skill-fixtures-") as temporary:
            work = Path(temporary)
            for kind in ("clean", "flagged"):
                for folder in sorted(p for p in (base / kind).iterdir() if p.is_dir()):
                    directory = work / kind / folder.name
                    materialize_fixture(folder, directory)
                    bundle = Bundle(folder.name, directory, tree_files(directory), f"{FIXTURES}/{kind}/{folder.name}/")
                    found = scan_bundle(scanner, bundle, work / "reports", args.sandbox)
                    records = assemble([(bundle, found)], {})
                    for record in records:
                        if (root / (record["path"] + ".fixture")).is_file():
                            record["path"] += ".fixture"
                    verdict = "failed" if gating(records) else "passed"
                    outcome[kind] = {"bundle": bundle, "records": records, "verdict": verdict}
        if set(outcome) != {"clean", "flagged"}:
            raise NotRun("a clean and a flagged fixture are both required")
    except NotRun as error:
        document = result_document(event=args.event, head=head, description="fixtures", bundles=[],
                                   verdict="not_run", reason=str(error), findings=[], expired=[],
                                   changed=False, scope={"mode": "fixtures"})
        out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        print(f"verdict: not_run: {error}")
        return EXIT["not_run"]
    problems = []
    clean, flagged = outcome["clean"], outcome["flagged"]
    print(f"clean fixture {clean['bundle'].name}: {clean['verdict']}, {len(clean['records'])} finding(s)")
    print_findings(clean["records"])
    print(f"flagged fixture {flagged['bundle'].name}: {flagged['verdict']}")
    print_findings(flagged["records"])
    if clean["records"]:
        problems.append("the clean fixture has findings")
    if flagged["verdict"] != "failed":
        problems.append("the flagged fixture did not fail")
    for item in expected["findings"]:
        path = f"{FIXTURES}/flagged/{flagged['bundle'].name}/{item['path']}"
        hit = [r for r in flagged["records"] if r["path"].removesuffix(".fixture") == path and r["rule"] == item["rule"]
               and r["severity"] in GATE_SEVERITIES]
        if hit:
            print(f"detected as expected: {path} {item['rule']}")
        else:
            problems.append(f"the scanner no longer reports {item['rule']} at {GATE_SEVERITIES} in {path}")
    verdict = "failed" if problems else "passed"
    reason = "; ".join(problems) or ("the clean fixture passes and the flagged fixture fails with every "
                                     "expected path and rule")
    document = result_document(event=args.event, head=head, description="the committed scanner fixtures",
                               bundles=[clean["bundle"], flagged["bundle"]], verdict=verdict, reason=reason,
                               findings=clean["records"] + flagged["records"], expired=[], changed=False,
                               scope={"mode": "fixtures"})
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(f"fixtures: {verdict}: {reason}")
    return EXIT[verdict]


def bundle_digest_of(path: Path) -> tuple[str, str]:
    """(skill name, digest) of a bundle zip or an extracted bundle folder."""
    if path.is_file():
        files = zip_manifest(path)
        names = {PurePosixPath(member).parts[0] for member in files}
        if len(names) != 1:
            raise ValueError(f"{path} does not hold exactly one skill folder")
        return names.pop(), manifest_digest(files)
    name = path.name
    return name, manifest_digest({f"{name}/{relative}": sha for relative, sha in tree_files(path).items()})


def run_verify(args: argparse.Namespace) -> int:
    result = json.loads(Path(args.result).read_text(encoding="utf-8"))
    name, digest = bundle_digest_of(Path(args.bundle))
    if result.get("schema") != SCHEMA or result.get("check") != CHECK:
        print(f"FAIL: {args.result} is not a {CHECK} result")
        return 1
    entry = next((b for b in result["scanned"].get("bundles", []) if b["skill"] == name), None)
    if entry is None:
        print(f"FAIL: the result did not scan a {name} bundle; this bundle is {digest}")
        return 1
    if entry["digest"] != digest:
        print(f"FAIL: digest differs: the result scanned {name} as {entry['digest']}, this bundle is {digest}. "
              "A result for one bundle cannot be reused for another.")
        return 1
    if result.get("verdict") != "passed":
        print(f"FAIL: the result scanned this bundle ({digest}) but its verdict is {result.get('verdict')}")
        return 1
    print(f"OK: {name} {digest} is the bundle the result scanned at {result.get('head_sha')} (passed)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("scan", "fixtures"):
        command = commands.add_parser(name)
        command.add_argument("--scanner", help="path to the pinned skill-scanner executable")
        command.add_argument("--output", default="security-result.json")
        command.add_argument("--event", default="local",
                             choices=("pull_request", "push", "schedule", "release", "workflow_dispatch", "local"))
        command.add_argument("--sandbox", action="store_true", help="run the scanner in Bubblewrap without network")
        command.add_argument("--root", default=str(ROOT))
        if name == "scan":
            command.add_argument("--base", help="base commit of a pull request")
            command.add_argument("--today", help=argparse.SUPPRESS)
    verify = commands.add_parser("verify")
    verify.add_argument("--result", required=True)
    verify.add_argument("--bundle", required=True, help="a bundle zip or extracted bundle folder")
    args = parser.parse_args(argv)
    return {"scan": run_scan, "fixtures": run_fixtures, "verify": run_verify}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
