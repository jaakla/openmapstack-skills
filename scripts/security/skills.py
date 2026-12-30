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
  check, as do a symbolic link under `skills/`, a `SKILL.md` outside it and any
  other Claude Code plugin component (the plugin root is the repository root). Every
  file in a `.claude/` folder of the repository is a finding too, which only a
  reviewed baseline entry covers. It scans each bundle with the scanner and with four
  rules of its own, applies the reviewed exceptions and writes
  `security-result.json`. On a pull request it scans
  the bundles the change touches and reads the exceptions from the base commit, so
  an exception added in the same change does not apply yet. It does not pass unless
  the fixtures passed for the same head.
* ``fixtures`` scans the committed clean and flagged fixtures and checks that the
  clean one passes and the flagged one fails with its expected path and rule.
* ``verify`` checks that a result applies to a given bundle by its digest.

Reports name skill, path, rule, severity, line and disposition; never the
scanner's snippet or match text. See docs/maintainers/security-skills.md.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import datetime as dt
import fnmatch
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize
import unicodedata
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
# A gated finding at this severity in a Python file (a name ending in `.py`) is bound to the whole
# function it is in (flagged_text). A HIGH finding, and any finding in another file, is bound to its
# line (in Python its statement).
FUNCTION_BOUND_SEVERITY = "CRITICAL"
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")
# Part of a bundle that is not, or not all, read as text: an archive or a binary file. The
# scanner extracts only some archive types, stops after 500 members or 50 MB and reports
# nothing about the rest, and LOW_ANALYZABILITY is a score over a whole skill, so one opaque
# file in a large bundle need not trigger it. So any archive or binary fails, at any severity,
# whether the scanner or the check's own OPENMAPSTACK_OPAQUE_FILE reports it, and no exception
# can cover it. The shipped skills hold none.
UNREAD_RULES = ("ARCHIVE_EXTRACTION_FAILED", "LOW_ANALYZABILITY", "ARCHIVE_FILE_DETECTED", "BINARY_FILE_DETECTED",
                "UNANALYZABLE_BINARY", "OPENMAPSTACK_OPAQUE_FILE")
MAX_EXCEPTION_DAYS = 186
# An exception this close to its expiry is a warning; from the day after it expires every run fails.
EXPIRY_WARNING_DAYS = 30
NOTE = "docs/maintainers/security-skills.md"
# The Claude Code plugin's root is the repository root (.claude-plugin/marketplace.json,
# "source": "./"). Besides skills/, Claude Code loads these from a plugin root (plugins
# reference, "Standard layout"); this check does not scan them, so any of them fails it.
PLUGIN_COMPONENT_DIRS = ("agents", "bin", "commands", "hooks", "monitors", "output-styles", "themes", "workflows")
PLUGIN_COMPONENT_FILES = (".lsp.json", ".mcp.json")
PLUGIN_MANIFESTS = (".claude-plugin/marketplace.json", ".claude-plugin/plugin.json")
# Manifest keys that declare a component inline or at another path, or pull in another plugin.
PLUGIN_COMPONENT_KEYS = ("agents", "channels", "commands", "dependencies", "experimental", "hooks", "lspServers",
                         "mcpServers", "monitors", "outputStyles", "skills", "themes", "workflows")
# Claude Code reads a project's `.claude/` folder (settings with hooks and permissions, commands,
# agents, skills, MCP servers) for everyone who opens the repository with it, the maintainer first,
# also in a subfolder it works in. So every file in a `.claude/` folder, at any depth and in any
# spelling a file system opens as `.claude` (agent_config_part), is a finding of this rule, bound to
# the file's whole contents; only a reviewed baseline entry covers it. A symbolic link or submodule
# there is a finding that no entry covers. `.claude-plugin/` is another name and is handled above.
AGENT_CONFIG_RULE = "OPENMAPSTACK_AGENT_CONFIG"
AGENT_CONFIG_DIR = ".claude"
AGENT_CONFIG_SKILL = "(repository)"  # the `skill` of such a finding: it is in no bundle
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
    ".claude-plugin/",                        # names the plugin root and its components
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


def path_matches(path: str, pattern: str) -> bool:
    """A glob matched folder by folder: `*` never crosses a `/`, so `skills/*/SKILL.md` is one level deep."""
    parts, wanted = PurePosixPath(path).parts, PurePosixPath(pattern).parts
    return len(parts) == len(wanted) and all(fnmatch.fnmatchcase(part, glob) for part, glob in zip(parts, wanted))


def printable(text: object) -> str:
    """Text for the log and the job summary: a control, format or separator character in a file
    name (a newline that would start a workflow command, a bidirectional override) is escaped."""
    return "".join(char if char == " " or unicodedata.category(char)[0] not in "CZ" else f"\\u{ord(char):04x}"
                   for char in str(text))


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
    plugin_paths: list[str] = dataclasses.field(default_factory=list)  # plugin components outside skills/
    plugin_manifests: dict[str, bytes] = dataclasses.field(default_factory=dict)
    # every entry in a `.claude/` folder: its bytes, or None for a symbolic link or a submodule (what
    # it points at is not what the check read, so no entry can cover it)
    agent_config: dict[str, bytes | None] = dataclasses.field(default_factory=dict)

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


def agent_config_part(part: str) -> bool:
    """A path part that names a `.claude` folder, also in a spelling that a file system opens as the
    same folder: any case; trailing dots or blanks, which Windows drops; characters that HFS+ ignores
    in a name (the default-ignorable ones, INVISIBLE); and the Windows short name `CLAUDE~<n>`."""
    name = INVISIBLE.sub("", part).rstrip(". ").casefold()
    return name == AGENT_CONFIG_DIR or re.fullmatch(r"claude~[0-9]+", name) is not None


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
    wanted, links, outside, plugin, agent = {}, [], [], [], {}
    for record in listing.stdout.split(b"\0"):
        if not record:
            continue
        meta, raw_path = record.split(b"\t", 1)
        mode, _, obj = meta.decode().split()
        path = raw_path.decode("utf-8", "surrogateescape")
        if any(agent_config_part(part) for part in path.split("/")):
            # A regular file is read. A symbolic link (a link named `.claude` to a folder elsewhere
            # counts too) or a submodule is not: Claude Code reads what it points at, which can
            # change without touching the link, so it gets no fingerprint and no entry covers it.
            agent[path] = obj if mode in ("100644", "100755") else None
        # Lower case: on a case-insensitive file system `Hooks/` is `hooks/`.
        if path.split("/", 1)[0].lower() in PLUGIN_COMPONENT_DIRS or path.lower() in PLUGIN_COMPONENT_FILES:
            plugin.append(path)
        if path in PLUGIN_MANIFESTS:
            if mode in ("100644", "100755"):
                wanted[path] = obj
            else:
                plugin.append(path)
        if path.startswith("skills/"):
            if mode in ("100644", "100755"):
                wanted[path] = obj
            else:  # 120000 symbolic link, 160000 submodule
                links.append(path)
        elif PurePosixPath(path).name == "SKILL.md":
            outside.append(path)
        elif path in ("collection.json", EXCEPTIONS_FILE) and mode in ("100644", "100755"):
            wanted[path] = obj
    blobs = read_blobs(root, sorted(set(wanted.values()) | {obj for obj in agent.values() if obj}))
    files = {path: blobs[obj] for path, obj in wanted.items() if path.startswith("skills/")}
    agent_config = {path: (blobs[obj] if obj else None) for path, obj in agent.items()}
    if "collection.json" not in wanted:
        raise NotRun(f"the commit {commit[:12]} has no collection.json")
    try:
        skills = json.loads(blobs[wanted["collection.json"]].decode("utf-8"))["skills"]
    except (ValueError, KeyError, TypeError) as error:
        raise NotRun("collection.json has no readable skills list") from error
    exceptions = (blobs[wanted[EXCEPTIONS_FILE]].decode("utf-8") if EXCEPTIONS_FILE in wanted else None)
    manifests = {path: blobs[wanted[path]] for path in PLUGIN_MANIFESTS if path in wanted}
    return Snapshot(commit, files, sorted(links), sorted(outside), skills, exceptions, sorted(plugin), manifests,
                    dict(sorted(agent_config.items())))


def plugin_manifest_problems(path: str, data: bytes) -> list[str]:
    """What a plugin manifest makes Claude Code load beyond skills/, or from elsewhere."""
    try:
        manifest = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return [f"{path} is not valid JSON, so this check cannot tell what the plugin loads"]
    if not isinstance(manifest, dict):
        return [f"{path} is not a JSON object, so this check cannot tell what the plugin loads"]
    if path.endswith("plugin.json"):
        entries = [("the plugin", manifest)]
    else:
        plugins = manifest.get("plugins", [])
        if not isinstance(plugins, list) or not all(isinstance(entry, dict) for entry in plugins):
            return [f"{path} has no readable plugins list, so this check cannot tell what the plugin loads"]
        entries = [(f"plugin {entry.get('name')!r}", entry) for entry in plugins]
    problems = []
    for label, entry in entries:
        keys = sorted(key for key in entry if key in PLUGIN_COMPONENT_KEYS)
        if keys:
            problems.append(f"{path}: {printable(label)} declares {', '.join(keys)}; Claude Code loads what "
                            "these keys name and this check scans only skills/")
        if path.endswith("marketplace.json") and entry.get("source") not in ("./", "."):
            problems.append(f"{path}: {printable(label)} installs from {printable(json.dumps(entry.get('source')))}, "
                            "not the repository root that this check covers")
    return problems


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
    for path in snapshot.plugin_paths:
        problems.append(f"{path} is a Claude Code plugin component outside skills/ (the plugin root is the "
                        "repository root); the plugin loads it and this check does not scan it")
    for path, data in sorted(snapshot.plugin_manifests.items()):
        problems.extend(plugin_manifest_problems(path, data))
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
    # No network and a read-only view of the host; only the report folder, which holds HOME
    # and the scanner's own temporary folder, is writable.
    return ["bwrap", "--unshare-user", "--unshare-net", "--die-with-parent",
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--bind", str(output.parent), str(output.parent), "--", *command]


def scanner_environment(home: Path, temporary: Path | None = None) -> dict[str, str]:
    """A bare environment: no API key or token of any provider reaches the scanner.

    `temporary` is the scanner's private writable temporary folder: in the sandbox the host's
    /tmp is read-only, and without one the scanner cannot extract an archive in a bundle.
    """
    environment = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "LANG": "C.UTF-8",
                   "NO_COLOR": "1"}
    if temporary is not None:
        environment.update(TMPDIR=str(temporary), TMP=str(temporary), TEMP=str(temporary))
    return environment


def installed_tool_sha256(executable: str) -> str:
    """sha256 of the scanner wheel that pip installed, from the venv's install report.

    scripts/ci/install-skill-scanner.sh writes `<venv>/install-report.json` (`pip install --report`).
    """
    report = Path(executable).resolve().parent.parent / "install-report.json"
    try:
        items = json.loads(report.read_text(encoding="utf-8"))["install"]
        item = next(item for item in items if item["metadata"]["name"] == "cisco-ai-skill-scanner")
        if item["metadata"]["version"] != TOOL_VERSION:
            raise NotRun(f"the install report names cisco-ai-skill-scanner {item['metadata']['version']}, "
                         f"expected {TOOL_VERSION}")
        return item["download_info"]["archive_info"]["hashes"]["sha256"]
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as error:
        raise NotRun(f"the scanner has no readable install report ({report.name} beside its bin folder); "
                     "install it with scripts/ci/install-skill-scanner.sh") from error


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
    installed = installed_tool_sha256(path)
    if installed != TOOL_SHA256:
        raise NotRun(f"the installed scanner wheel has sha256 {installed}, expected {TOOL_SHA256}")
    return path


# --- four rules of our own, for what the scanner lets through without a finding ------------------

OWN_RULE_SEVERITY = "HIGH"
# Unicode's Default_Ignorable_Code_Point set (DerivedCoreProperties.txt): zero-width and
# bidirectional formatting characters, both variation-selector blocks (the carrier of "emoji
# smuggling"), the Hangul fillers, the tag block and the rest of plane 14. Every other format
# (Cf) character is added below.
DEFAULT_IGNORABLE = ((0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
                     (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164),
                     (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3),
                     (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF))


def _invisible_pattern() -> re.Pattern:
    points = {point for low, high in DEFAULT_IGNORABLE for point in range(low, high + 1)}
    points |= {point for point in range(sys.maxunicode + 1) if unicodedata.category(chr(point)) == "Cf"}
    ranges, ordered = [], sorted(points)
    start = previous = ordered[0]
    for point in ordered[1:] + [-1]:
        if point != previous + 1:
            ranges.append(re.escape(chr(start)) + ("-" + re.escape(chr(previous)) if previous > start else ""))
            start = point
        previous = point
    return re.compile("[" + "".join(ranges) + "]+")


INVISIBLE = _invisible_pattern()
# One text or emoji presentation selector right after a visible character is how an emoji is
# written (U+26A0 U+FE0F); it carries no hidden text. So is one zero-width joiner, alone or after
# an emoji presentation selector, between two emoji (U+1F469 U+200D U+1F4BB, U+1F3F3 U+FE0F U+200D
# U+1F308). Any other run is reported.
PRESENTATION_SELECTORS = ("\ufe0e", "\ufe0f")
EMOJI_JOINERS = ("\u200d", "\ufe0f\u200d")
# Pictographic code points: the ranges of Unicode's Extended_Pictographic set below U+1F000, and the
# planes' emoji blocks U+1F000..U+1FAFF (with the skin-tone modifiers). No letter, digit or tag.
EMOJI_RANGES = ((0x00A9, 0x00A9), (0x00AE, 0x00AE), (0x203C, 0x203C), (0x2049, 0x2049), (0x2122, 0x2122),
                (0x2139, 0x2139), (0x2194, 0x21AA), (0x231A, 0x23FF), (0x24C2, 0x24C2), (0x25AA, 0x25FE),
                (0x2600, 0x27BF), (0x2934, 0x2935), (0x2B05, 0x2B55), (0x3030, 0x3030), (0x303D, 0x303D),
                (0x3297, 0x3297), (0x3299, 0x3299), (0x1F000, 0x1FAFF))
# Markdown is checked from 80 characters. Every other text file is checked too, except a lockfile
# (by its exact name), from 120: the longest base64 the shipped skills hold outside Markdown is an
# 88-character integrity hash in a lockfile.
# Both alphabets: the standard one (`+/`) and the URL-safe one (`-_`).
BASE64_RUN = re.compile(r"[A-Za-z0-9+/_-]{80,}={0,2}")
BASE64_RUN_OTHER = 120
LOCKFILES = ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "uv.lock",
             "poetry.lock", "Pipfile.lock", "pdm.lock", "Cargo.lock", "Gemfile.lock", "composer.lock")
# One line of base64 wrapped to a fixed width, as `base64` (76) and PEM (64) write it.
BASE64_LINE = re.compile(r"[A-Za-z0-9+/_-]+={0,2}")
BASE64_WRAP_MIN = 40
# What code or markup puts around each wrapped piece, removed before the piece is measured: in
# front, indentation, a quote, comment or list marker (`>`, `#`, `*`, `//`, `--` or `-` before a
# blank), quotes, brackets, separators and a leading CSV field of digits; behind, quotes, brackets,
# separators, a line continuation and a `+` that joins strings. None of these is a base64 character,
# except `/`, `-` and `+`, which are removed only next to a blank.
BASE64_LEAD = re.compile(r"^(?:[\s>#*'\"`,;(\[{]|[/-]+(?=\s)|\d+,)+")
BASE64_TAIL = re.compile(r"(?:[\s'\"`,;)\]}\\]|(?<=\s)\+)+$")
URL_HOST = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://([^\s/?#\\\"'<>`()\[\]{}|]+)")
# Archive and compressed formats, by their first bytes (tar: "ustar" at offset 257).
ARCHIVE_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08", b"\x1f\x8b", b"\x1f\x9d", b"BZh", b"\xfd7zXZ\x00",
                 b"7z\xbc\xaf\x27\x1c", b"\x28\xb5\x2f\xfd", b"Rar!", b"LZIP", b"\x04\x22\x4d\x18")


def opaque(data: bytes) -> bool:
    """An archive or a binary: what neither the scanner's text rules nor ours read as text."""
    if data.startswith(ARCHIVE_MAGIC) or data[257:262] == b"ustar" or b"\0" in data:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def is_emoji(char: str) -> bool:
    return bool(char) and any(low <= ord(char) <= high for low, high in EMOJI_RANGES)


def has_invisible(line: str) -> bool:
    for match in INVISIBLE.finditer(line):
        before = line[match.start() - 1] if match.start() else ""
        after = line[match.end()] if match.end() < len(line) else ""
        run = match.group(0)
        if run in PRESENTATION_SELECTORS and before.strip():
            continue  # an emoji or text presentation of the character before it
        if run in EMOJI_JOINERS and is_emoji(before) and is_emoji(after):
            continue  # a joined emoji
        return True
    return False


def wrapped_base64_lines(lines: list[str]) -> list[int]:
    """First line numbers of base64 wrapped over two or more lines: lines of the same width of at least
    BASE64_WRAP_MIN characters, then one shorter last line, joined before they are measured. What
    code or markup puts around each piece (BASE64_LEAD, BASE64_TAIL: a quote marker, a comment or
    list marker, quotes, brackets, separators) is ignored, and a fence line ends the run."""
    found: list[int] = []
    start, pieces = 0, []

    def flush() -> None:
        # The full-width lines alone must look like base64, so that hex hashes one per line followed
        # by a short word are not taken for it.
        full = "".join(piece for piece in pieces if len(piece) == len(pieces[0]))
        if len(pieces) >= 2 and len("".join(pieces)) >= 80 and looks_like_base64(full):
            found.append(start)

    for number, line in enumerate(lines, 1):
        text = BASE64_TAIL.sub("", BASE64_LEAD.sub("", line))
        if BASE64_LINE.fullmatch(text) and pieces and len(pieces[-1]) == len(pieces[0]):
            pieces.append(text)
            continue
        flush()
        start, pieces = number, ([text] if BASE64_LINE.fullmatch(text) and len(text) >= BASE64_WRAP_MIN else [])
    flush()
    return found


def looks_like_base64(run: str) -> bool:
    """Mixed case and a digit, and not a slash-separated path (base64 has about one `/` in 64)."""
    return (any(c.islower() for c in run) and any(c.isupper() for c in run) and any(c.isdigit() for c in run)
            and run.count("/") * 20 <= len(run))


def non_ascii_host(authority: str) -> bool:
    host = authority.rsplit("@", 1)[-1]
    host = host.split("]", 1)[0] if host.startswith("[") else host.split(":", 1)[0]
    if not any(char.isalnum() for char in host):
        return False  # a placeholder such as `https://…`, not a host
    return not host.isascii() or any(label.lower().startswith("xn--") for label in host.split("."))


def own_findings(directory: Path) -> list[dict]:
    """Findings of the four repository rules, as path/rule/severity/line; never the matched text.

    OPENMAPSTACK_OPAQUE_FILE: an archive or a binary file (archive signature, a NUL byte or not UTF-8),
    whatever its name; it is unread content (UNREAD_RULES). OPENMAPSTACK_INVISIBLE_CHARACTER: a
    default-ignorable or format character in any text file (a byte-order mark at the very start, one
    emoji presentation selector after a visible character and one zero-width joiner between two emoji
    excepted). OPENMAPSTACK_BASE64_RUN: base64 (standard or URL-safe alphabet) wrapped over several
    lines in any text file but a lockfile, also one quoted, commented or listed piece per line, or a
    run on one line of 80 or more characters in Markdown, 120 or more in another text file but a
    lockfile. OPENMAPSTACK_NON_ASCII_HOST: a URL whose host has non-ASCII characters or a
    punycode (`xn--`) label.
    """
    findings = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(directory).as_posix()
        data = path.read_bytes()
        if opaque(data):
            findings.append({"path": relative, "rule": "OPENMAPSTACK_OPAQUE_FILE", "severity": OWN_RULE_SEVERITY,
                             "line": None})
            continue
        text = data.decode("utf-8")
        markdown = path.suffix.lower() in (".md", ".markdown")
        base64_minimum = None if path.name in LOCKFILES else 80 if markdown else BASE64_RUN_OTHER
        if text.startswith("\ufeff"):
            text = " " + text[1:]
        lines = text.splitlines()
        wrapped = set(wrapped_base64_lines(lines)) if base64_minimum else set()
        for number, line in enumerate(lines, 1):
            rules = []
            if has_invisible(line):
                rules.append("OPENMAPSTACK_INVISIBLE_CHARACTER")
            if base64_minimum and (number in wrapped or any(
                    len(match.group(0)) >= base64_minimum and looks_like_base64(match.group(0))
                    for match in BASE64_RUN.finditer(line))):
                rules.append("OPENMAPSTACK_BASE64_RUN")
            if any(non_ascii_host(match.group(1)) for match in URL_HOST.finditer(line)):
                rules.append("OPENMAPSTACK_NON_ASCII_HOST")
            findings.extend({"path": relative, "rule": rule, "severity": OWN_RULE_SEVERITY, "line": number}
                            for rule in rules)
    return findings


# --- fingerprints: what an exception for a gating finding is bound to -----------------------------

FINGERPRINT_DOMAIN = b"openmapstack-skills-finding/v1\0"


def normalised(text: bytes) -> bytes:
    """Whitespace normalised: trailing blanks and blank lines dropped, the whole stripped, so that
    indentation of a single line, a blank line or a line ending does not change a fingerprint. A
    line that flagged_text marks with a NUL (Python: its line break is inside a string literal)
    is neither blank nor ends in a blank, so it is kept as it is."""
    return b"\n".join(line.rstrip() for line in text.split(b"\n") if line.strip()).strip()


# The tokens that open and close an f-string (Python 3.12) or a t-string (3.14) over several tokens;
# before 3.12 an f-string is one STRING token over the same characters.
STRING_OPENS = tuple(getattr(tokenize, name) for name in ("FSTRING_START", "TSTRING_START")
                     if hasattr(tokenize, name))
STRING_CLOSES = tuple(getattr(tokenize, name) for name in ("FSTRING_END", "TSTRING_END")
                      if hasattr(tokenize, name))


def literal_lines(source: str) -> set[int] | None:
    """The lines of Python source whose line break is inside a string literal (a triple-quoted
    string, a backslash-newline in a quoted one, an f-string over several lines): there a blank
    line or a trailing blank is part of the value. None when `tokenize` cannot read the source."""
    lines: set[int] = set()
    opened: list[int] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.STRING:
                lines.update(range(token.start[0], token.end[0]))
            elif token.type in STRING_OPENS:
                opened.append(token.start[0])
            elif token.type in STRING_CLOSES and opened:
                lines.update(range(opened.pop(), token.end[0]))
    except (tokenize.TokenError, SyntaxError):
        return None
    return lines


def statement_span(source: str, line: int) -> tuple[int, int] | None:
    """The lines of the Python statement that starts or continues on `line`, or None: a call over
    several lines is all of it, a compound statement (if, with, def, ...) its header only."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    best = None
    for node in ast.walk(tree):
        if isinstance(node, ast.stmt) and node.lineno <= line <= (node.end_lineno or node.lineno):
            if best is None or (node.lineno, -(node.end_lineno or node.lineno)) > (best.lineno, -best.end_lineno):
                best = node
    if best is None:
        return None
    body = getattr(best, "body", None)
    if isinstance(body, list) and body and isinstance(body[0], ast.stmt):
        if line >= body[0].lineno:
            return None  # a blank or comment line inside the block: only the line itself
        return best.lineno, max(best.lineno, body[0].lineno - 1)
    return best.lineno, best.end_lineno or best.lineno


def function_span(tree: ast.AST, line: int) -> tuple[int, int] | None:
    """The lines of the innermost function or method (def or async def) that contains `line`, from its
    first decorator to its last line, or None when `line` is at module level or in a class body at
    module level outside a method. A line in a class body inside a function gets that function."""
    best = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            first = min([node.lineno] + [decorator.lineno for decorator in node.decorator_list])
            last = node.end_lineno or node.lineno
            if first <= line <= last and (best is None or (first, -last) > best):
                best = (first, -last)
    return (best[0], -best[1]) if best else None


# Line breaks other than LF and CRLF: a lone CR, VT, FF, the file/group/record separators, NEL and
# U+2028/U+2029. Python's `ast` counts a lone CR as a line, str.splitlines (the check's own rules)
# counts all of them, and the scanner counts by LF in some rules and by `ast` in others. In a file
# with one of them, a line number can name different text, so it binds to nothing.
OTHER_LINE_BREAK = re.compile(rb"\r(?!\n)|[\x0b\x0c\x1c-\x1e]|\xc2\x85|\xe2\x80[\xa8\xa9]")


def flagged_text(name: str, data: bytes, line: object, severity: str = "") -> bytes | None:
    """What a finding points at: its line (in a Python file, one whose name ends in `.py`, the whole
    statement), or the whole file when it names no line; None when the line is not in the file or is
    blank, or when the file has a line break other than LF or CRLF (OTHER_LINE_BREAK), so that its
    lines are not numbered one way.

    A CRITICAL finding in a Python file points at the whole function or method it is in
    (function_span: the innermost def, decorators included), so a change in that function is new,
    while a change elsewhere in the file is not; at module level, or in a class body at module
    level, at its statement. If the file is not UTF-8 Python that `ast` parses, a CRITICAL finding
    points at the whole file.

    In Python, a line whose line break is inside a string literal (literal_lines) ends with a NUL
    (with no CR before it, as Python reads CRLF there as LF), so that normalised() keeps its
    trailing blanks and keeps it when blank: they are part of the value. Python source that `ast`
    parses has no NUL. If `tokenize` cannot read the file, every line is marked so."""
    if line is None:
        return data
    if OTHER_LINE_BREAK.search(data):
        return None
    lines = data.split(b"\n")
    if not isinstance(line, int) or isinstance(line, bool) or not 1 <= line <= len(lines):
        return None
    first = last = line
    if name.endswith(".py"):
        try:
            source = data.decode("utf-8")
            tree = ast.parse(source)
        except (UnicodeDecodeError, SyntaxError, ValueError):
            source = tree = None
        span = None
        if severity == FUNCTION_BOUND_SEVERITY:
            if not lines[line - 1].strip():
                return None
            if tree is None:
                return data
            span = function_span(tree, line)
        if span is None and source is not None:
            span = statement_span(source, line)
        if span:
            first, last = span
        if source is not None:
            literal = literal_lines(source)
            lines = [text.removesuffix(b"\r") + b"\0" if literal is None or number in literal else text
                     for number, text in enumerate(lines, 1)]
    text = b"\n".join(lines[first - 1:last])
    return text if text.strip() else None


def fingerprint(rule: str, severity: str, text: bytes | None) -> str | None:
    """sha256 over the rule, the severity and the normalised flagged text: a one-way hash, never the
    text. None when there is no text to bind to; then no exception covers a gating finding."""
    if text is None:
        return None
    return hashlib.sha256(FINGERPRINT_DOMAIN + rule.encode() + b"\0" + severity.encode() + b"\0"
                          + normalised(text)).hexdigest()


def add_fingerprints(directory: Path, findings: list[dict]) -> list[dict]:
    """Each finding with the fingerprint of what it points at in the extracted bundle. A finding inside
    an archive gets none: the archive itself fails the check. Its path (`x.zip!/notes.md`) is told
    apart only by the `!/`, so a real file under a folder whose name ends in `!` gets none either: it
    could stand in for an archive member of the same name."""
    for finding in findings:
        path = PurePosixPath(finding["path"])
        target = directory / path
        if "!/" in finding["path"] or not target.is_file():
            finding["fingerprint"] = None
            continue
        finding["fingerprint"] = fingerprint(finding["rule"], finding["severity"],
                                             flagged_text(path.name, target.read_bytes(), finding["line"],
                                                          finding["severity"]))
    return findings


def agent_config_findings(snapshot: Snapshot) -> list[dict]:
    """One finding per file in a `.claude/` folder, bound to its whole contents; a symbolic link or a
    submodule there gets no fingerprint, so no entry covers it."""
    return [{"skill": AGENT_CONFIG_SKILL, "path": path, "rule": AGENT_CONFIG_RULE, "severity": OWN_RULE_SEVERITY,
             "line": None, "disposition": "new", "sha256": sha256_bytes(data) if data is not None else None,
             "fingerprint": fingerprint(AGENT_CONFIG_RULE, OWN_RULE_SEVERITY, data)}
            for path, data in snapshot.agent_config.items()]


def scan_bundle(scanner: str, bundle: Bundle, reports: Path, sandbox: bool) -> list[dict]:
    """Run the scanner and the repository's own rules on one extracted bundle; return the findings
    as path/rule/severity/line."""
    if not bundle.files:
        raise NotRun(f"bundle {bundle.name} holds no files")
    before = tree_files(bundle.directory)
    reports.mkdir(parents=True, exist_ok=True)
    output = reports / f"{bundle.name}.json"
    output.unlink(missing_ok=True)
    home = reports / "home"
    home.mkdir(exist_ok=True)
    # A fresh private temporary folder for each bundle, inside the writable report folder.
    temporary = reports / "tmp"
    shutil.rmtree(temporary, ignore_errors=True)
    temporary.mkdir()
    try:
        result = subprocess.run(scanner_command(scanner, bundle.directory, output, sandbox),
                                capture_output=True, text=True, timeout=1800,
                                env=scanner_environment(home, temporary))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NotRun(f"the scanner could not run on {bundle.name}: {error}") from error
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    try:
        # The raw report carries snippets; it never leaves the runner, whatever happens next.
        report_text = output.read_text(encoding="utf-8")
    except OSError:
        report_text = None
    finally:
        output.unlink(missing_ok=True)
    if result.returncode:
        raise NotRun(f"the scanner exited {result.returncode} on {bundle.name} (crash or sandbox failure)")
    try:
        report = json.loads(report_text)
    except (TypeError, ValueError) as error:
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
        path = PurePosixPath(item.get("file_path") or "SKILL.md")
        if path.is_absolute():
            # The behavioral analyzer names the file by its absolute path on the runner.
            folders = [PurePosixPath(bundle.directory.as_posix()), PurePosixPath(bundle.directory.resolve().as_posix())]
            inside = [folder for folder in folders if path.is_relative_to(folder)]
            if not inside:
                raise NotRun(f"the scanner report for {bundle.name} names a file outside the bundle")
            path = path.relative_to(inside[0])
        if ".." in path.parts:
            raise NotRun(f"the scanner report for {bundle.name} names a file outside the bundle")
        findings.append({"path": path.as_posix(), "rule": str(rule),
                         "severity": severity, "line": item.get("line_number")})
    return add_fingerprints(bundle.directory, findings + own_findings(bundle.directory))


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
    # The reviewed lines: one fingerprint per finding at HIGH or CRITICAL that the entry covers. An
    # entry without them covers only findings below the gate, which need no binding.
    fingerprints: tuple[str, ...] = ()


GLOB = re.compile(r"[*?\[]")
SHA256 = re.compile(r"[0-9a-f]{64}")
EXCEPTION_KEYS = ("id", "kind", "path", "rule", "count", "reason", "reviewed", "expires", "fingerprints")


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
        missing = [key for key in EXCEPTION_KEYS[:-1] if raw.get(key) in (None, "", [])]
        if missing:
            raise ExceptionsError(f"{where} lacks {', '.join(missing)}")
        ident = str(raw["id"])
        if not re.fullmatch(r"[A-Za-z0-9._-]+", ident):
            # The id is printed in the log and the summary; on a pull request it comes from the change.
            raise ExceptionsError(f"{where}: id must be letters, digits, '.', '_' or '-'")
        where = f"exception {ident}"
        unknown = sorted(str(key) for key in raw if key not in EXCEPTION_KEYS)
        if unknown:
            # `sha256` (a whole-file hash) was replaced by `fingerprints`: a key that is not read must not
            # look like a binding.
            raise ExceptionsError(f"{where}: unknown key(s) {', '.join(unknown)}; an entry has "
                                  f"{', '.join(EXCEPTION_KEYS)}")
        if ident in seen:
            raise ExceptionsError(f"{where} is listed twice")
        seen.add(ident)
        if raw["kind"] not in ("baseline", "exception"):
            raise ExceptionsError(f"{where}: kind must be baseline or exception")
        rule, path = str(raw["rule"]), str(raw["path"])
        if not re.fullmatch(r"[A-Za-z0-9_]+", rule):
            raise ExceptionsError(f"{where}: rule must be one literal rule id, not a pattern")
        if rule in UNREAD_RULES:
            raise ExceptionsError(f"{where}: {rule} means the scanner could not read part of a bundle; "
                                  "it cannot be excepted")
        parts = PurePosixPath(path).parts
        if (path.startswith("/") or ".." in parts or not parts or GLOB.search(parts[0])
                or "**" in path or (len(parts) < 2 and GLOB.search(path))):
            raise ExceptionsError(f"{where}: path must be a repository path or a narrow glob; "
                                  "no `**`, no pattern in its first folder")
        if not isinstance(raw["count"], int) or isinstance(raw["count"], bool) or raw["count"] < 1:
            raise ExceptionsError(f"{where}: count must be a positive whole number")
        hashes = raw.get("fingerprints", [])
        if not isinstance(hashes, list) or not all(isinstance(value, str) and SHA256.fullmatch(value)
                                                   for value in hashes):
            raise ExceptionsError(f"{where}: fingerprints must be a list of the 64-hex `fingerprint` of each "
                                  "reviewed finding, as the result names it")
        if hashes and GLOB.search(path):
            # A fingerprint does not include the path, so under a glob one would cover the same line in
            # every matching file. An entry for a finding at HIGH or CRITICAL names one file.
            raise ExceptionsError(f"{where}: an entry with fingerprints names one file, not a glob; a "
                                  "fingerprint would cover the same line in every file the glob matches")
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
        if dates["reviewed"] > today:
            raise ExceptionsError(f"{where}: reviewed {dates['reviewed'].isoformat()} is after today "
                                  f"({today.isoformat()}); a future review date would stretch the "
                                  f"{MAX_EXCEPTION_DAYS}-day limit")
        if (dates["expires"] - dates["reviewed"]).days > MAX_EXCEPTION_DAYS:
            raise ExceptionsError(f"{where}: expires more than {MAX_EXCEPTION_DAYS} days after its review")
        entry = Exception_(ident, raw["kind"], path, rule, raw["count"], str(raw["reason"]),
                           dates["reviewed"], dates["expires"], tuple(hashes))
        if entry.expires < today:
            expired.append(ident)
        entries.append(entry)
    return entries, expired


def expiring_soon(entries: list[Exception_], today: dt.date) -> list[dict]:
    """Entries that expire within EXPIRY_WARNING_DAYS, soonest first: a warning, not a failure."""
    soon = [{"id": entry.id, "expires": entry.expires.isoformat()} for entry in entries
            if 0 <= (entry.expires - today).days <= EXPIRY_WARNING_DAYS]
    return sorted(soon, key=lambda item: (item["expires"], item["id"]))


# --- findings, dispositions and the verdict -------------------------------------------------------

def assemble(scans: list[tuple[Bundle, list[dict]]], sources: dict[str, str]) -> list[dict]:
    """One record per finding at its source; every shipped copy is marked copy-of the source."""
    records, seen = [], {}
    for bundle, findings in scans:
        for finding in findings:
            # A finding inside an archive (`references/x.zip!/notes.md`) belongs to the archive file.
            outer = finding["path"].split("!/", 1)[0]
            installed = bundle.repo_prefix + outer + finding["path"][len(outer):]
            source = sources.get(bundle.repo_prefix + outer, bundle.repo_prefix + outer) + finding["path"][len(outer):]
            key = (source, finding["rule"], finding["line"])
            mark = finding.get("fingerprint")
            if key not in seen:
                seen[key] = True
                records.append({"skill": bundle.name, "path": source, "rule": finding["rule"],
                                "severity": finding["severity"], "line": finding["line"], "disposition": "new",
                                "sha256": bundle.files.get(outer), "fingerprint": mark})
            if source != installed:
                records.append({"skill": bundle.name, "path": installed, "rule": finding["rule"],
                                "severity": finding["severity"], "line": finding["line"],
                                "disposition": f"copy-of:{source}", "sha256": bundle.files.get(outer),
                                "fingerprint": mark})
    return records


def apply_exceptions(records: list[dict], exceptions: list[Exception_]) -> list[str]:
    """Set the disposition of each source record; return notes on exceptions that did not cover.

    A finding at HIGH or CRITICAL is covered only on the line it was reviewed for (a CRITICAL one in
    Python: the function it is in; flagged_text): its fingerprint must be one the entry lists, and
    each listed fingerprint covers one finding (an entry with fingerprints names one file;
    parse_exceptions refuses them on a glob). So a changed flagged line (or function), or one more
    copy of it, is new, while an edit elsewhere in the file is not. A finding below the gate needs
    no binding. More findings than `count` make the whole group new.
    """
    notes = []
    groups: dict[tuple[str, str], list[dict]] = {}
    for record in records:
        if not record["disposition"].startswith("copy-of:"):
            groups.setdefault((record["path"], record["rule"]), []).append(record)
    for (path, rule), group in sorted(groups.items()):
        if rule in UNREAD_RULES:
            continue
        match = next((entry for entry in exceptions
                      if entry.rule == rule and path_matches(path, entry.path)), None)
        if match is None:
            continue
        if len(group) > match.count:
            notes.append(f"exception {match.id} covers {match.count} {rule} finding(s) in {path}, "
                         f"the scan found {len(group)}: all are new")
            continue
        reviewed = list(match.fingerprints)
        for record in group:
            if record["severity"] in GATE_SEVERITIES:
                mark = record.get("fingerprint")
                where = f"{path}:{record['line']}" if record.get("line") else path
                if mark is None:
                    notes.append(f"exception {match.id} covers {rule} in {path}, but the {record['severity']} "
                                 f"finding at {where} has no fingerprint (it points at no line the check can "
                                 "read, or at a symbolic link or submodule), so no exception can cover it: it "
                                 "is new")
                    continue
                if mark not in reviewed:
                    scope = (" (a CRITICAL finding in a Python file is bound to the whole function it is in, "
                             "so a change in that function is new, apart from whitespace the fingerprint "
                             "normalises outside string literals)"
                             if record["severity"] == FUNCTION_BOUND_SEVERITY and path.endswith(".py") else "")
                    notes.append(
                        f"exception {match.id} covers {rule} in {path}, but not this {record['severity']} "
                        f"finding at {where}: it is not a reviewed line{scope} (fingerprint {mark}), so it is "
                        f"new. Route: a maintainer reviews it and adds the fingerprint to the entry's "
                        f"fingerprints in a pull request of its own; once that is merged, bring this pull "
                        f"request up to date with main and the check passes ({NOTE})")
                    continue
                reviewed.remove(mark)
            record["disposition"] = "baseline" if match.kind == "baseline" else "excepted"
            record["exception_id"] = match.id
    return notes


def gating(records: list[dict]) -> list[dict]:
    return [record for record in records if record["disposition"] == "new"
            and (record["severity"] in GATE_SEVERITIES or record["rule"] in UNREAD_RULES)]


def result_document(*, event: str, head: str, description: str, bundles: list[Bundle], verdict: str,
                    reason: str, findings: list[dict], expired: list[str], changed: bool,
                    scope: dict, commit: str | None = None, soon: list[dict] | None = None,
                    warnings: list[str] | None = None) -> dict:
    files = {f"{bundle.name}/{path}": sha for bundle in bundles for path, sha in bundle.files.items()}
    return {
        "schema": SCHEMA,
        "check": CHECK,
        "repository": REPOSITORY,
        "head_sha": head,
        "event": event,
        "scanned": {
            "description": description,
            "commit": commit,
            "paths": len(files),
            "digest": manifest_digest(files) if files else None,
            "bundles": [{"skill": bundle.name, "files": len(bundle.files), "digest": bundle.digest}
                        for bundle in bundles],
        },
        "tool": {"name": TOOL_NAME, "version": TOOL_VERSION, "sha256": TOOL_SHA256},
        "verdict": verdict,
        "reason": reason,
        "findings": findings,
        "exceptions": {"file": EXCEPTIONS_FILE, "expired": expired, "expiring_soon": soon or [],
                       "changed_in_this_change": changed},
        "warnings": warnings or [],
        "scope": scope,
    }


def print_findings(findings: list[dict]) -> None:
    for record in findings:
        line = f":{record['line']}" if record.get("line") else ""
        extra = f" ({record['exception_id']})" if record.get("exception_id") else ""
        if record["disposition"] == "new" and record.get("fingerprint"):
            extra += f" fingerprint {record['fingerprint']}"
        print(f"  {record['severity']:<8} {printable(record['rule']):<40} {printable(record['skill'])}  "
              f"{printable(record['path'])}{line}  {printable(record['disposition'])}{extra}")


# --- what the contributor reads: the log, the job summary and the annotations --------------------

GUIDANCE_FINDING = (
    "Fix the file so that the finding goes away. If the finding is a false positive or intended, a maintainer "
    f"reviews it and adds an exception to {EXCEPTIONS_FILE} first, in a pull request of its own: an exception "
    f"added in the same pull request as the finding does not apply. See {NOTE}.")
GUIDANCE_STRUCTURE = (
    "Keep every installable file inside a skill folder that collection.json lists, add no symbolic link there, "
    "and add no other Claude Code plugin component (hooks, commands, agents, MCP or LSP servers, ...) or "
    f"component key in .claude-plugin/; a change that needs one also extends this check. See {NOTE}.")
GUIDANCE_AGENT_CONFIG = (
    "A file in a .claude/ folder configures Claude Code (hooks, permissions, commands, agents, skills, MCP "
    "servers) for everyone who opens this repository with it, the maintainer first. Leave it out of the change. "
    f"If the repository should carry it, a maintainer reviews it and adds a baseline entry with its fingerprint to "
    f"{EXCEPTIONS_FILE} first, in a pull request of its own. A symbolic link or a submodule there has no "
    f"fingerprint, since what it points at can change without it, so no entry covers it: commit the file "
    f"itself. See {NOTE}.")
GUIDANCE_UNREAD = (
    "Part of a bundle is an archive or a binary file, or the scanner could not read it, so it was not (all) "
    f"scanned. Ship readable text instead; no exception can cover this. See {NOTE}.")
GUIDANCE_NOT_RUN = (
    "The check produced no trustworthy result; the reason says why. A missing, broken or wrongly pinned "
    "scanner is for a maintainer to fix, not the contributor; a bundle that does not build is fixed in the "
    f"change. See {NOTE}.")
GUIDANCE_FIXTURES = (
    "The scanner fixtures did not pass for this head, so a clean scan proves nothing. Unless this change "
    f"edits the fixtures or the check, this is not caused by the change: a maintainer looks at the fixtures job. See {NOTE}.")


def guidance_expired(entries: list[Exception_]) -> str:
    listed = ", ".join(f"{entry.id} (expired after {entry.expires.isoformat()})" for entry in entries)
    return (f"Exception(s) {listed}: this is not caused by your change. A reviewed exception reached its expiry "
            "date, and from the day after, every run of this check fails. A maintainer re-reviews the finding "
            "and renews the entry (new reviewed and expires dates, at most "
            f"{MAX_EXCEPTION_DAYS} days apart, and the fingerprints of the findings it covers now) or removes it and "
            "fixes the file, "
            f"in a pull request of its own; then this check is run again. See {NOTE}.")


def expiry_warnings(soon: list[dict]) -> list[str]:
    return [f"exception {item['id']} expires on {item['expires']}: from the day after, every run of this check "
            f"fails until a maintainer renews or removes it ({NOTE})" for item in soon]


def markdown_text(text: object) -> str:
    """Plain text for Markdown: every ASCII punctuation character escaped, controls escaped."""
    return re.sub(r"([!-/:-@\[-`{-~])", r"\\\1", printable(text))


def report_to_github(document: dict, title: str, guidance: list[str]) -> None:
    """Annotations for the warnings and, in GitHub Actions, a job summary."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for warning in document["warnings"]:
            text = printable(warning).replace("%", "%25")
            print(f"::warning title={title}: an exception expires soon::{text}")
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if not target:
        return
    lines = [f"### {title}: {document['verdict']}", "", markdown_text(document["reason"]), ""]
    if document["warnings"]:
        lines += ["**Warnings**", ""] + [f"- {markdown_text(w)}" for w in document["warnings"]] + [""]
    if guidance:
        lines += ["**What to do**", ""] + [f"- {markdown_text(g)}" for g in guidance] + [""]
    shown = [r for r in document["findings"] if not r["disposition"].startswith("copy-of:")]
    if shown:
        # The fingerprint of a new finding is what a reviewed exception for it would list.
        lines += ["| Severity | Rule | Skill | Path | Line | Disposition | Fingerprint |",
                  "|---|---|---|---|---|---|---|"]
        for record in shown[:200]:
            disposition = record["disposition"] + (f" ({record['exception_id']})" if record.get("exception_id") else "")
            mark = (record.get("fingerprint") or "") if record["disposition"] == "new" else ""
            lines.append("| " + " | ".join(markdown_text(value) for value in (
                record["severity"], record["rule"], record["skill"], record["path"], record.get("line") or "",
                disposition, mark)) + " |")
        if len(shown) > 200:
            lines.append(f"\n{len(shown) - 200} more in the result artifact.")
        lines.append("")
    lines.append(f"Result: `security-skills-result` artifact. Head {markdown_text(document['head_sha'])}.")
    with open(target, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


# --- git -----------------------------------------------------------------------------------------

def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=check)


def head_sha(root: Path) -> str:
    """The checked-out commit. On a pull request that is GitHub's merge commit, so the workflow
    passes the pull request's head with --head-sha."""
    try:
        result = git(root, "rev-parse", "HEAD", check=False)
    except OSError:  # no git
        return "unknown"
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def checked_head(root: Path, given: str | None, commit: str) -> str:
    """The head to report: the checked-out commit, or a parent of it (the head of a pull request
    whose merge commit is checked out)."""
    if not given:
        return commit
    if not re.fullmatch(r"[0-9a-f]{40}", given):
        raise NotRun("--head-sha must be a full commit id")
    parents = git(root, "rev-parse", f"{commit}^@", check=False).stdout.split()
    if given != commit and given not in parents:
        raise NotRun(f"--head-sha {given[:12]} is neither the checked-out commit {commit[:12]} nor one of its "
                     "parents")
    return given


def file_at(root: Path, ref: str, path: str) -> str | None:
    result = git(root, "show", f"{ref}:{path}", check=False)
    return result.stdout if result.returncode == 0 else None


def changed_paths(root: Path, base: str, commit: str) -> list[str]:
    """The files a change touches, NUL-separated (-z): a non-ASCII or odd name arrives unquoted."""
    diff = subprocess.run(["git", "diff", "--no-renames", "--name-only", "-z", base, commit], cwd=root,
                          capture_output=True)
    if diff.returncode:
        raise NotRun(f"git cannot compare the base commit {base} with HEAD")
    return [path.decode("utf-8", "surrogateescape") for path in diff.stdout.split(b"\0") if path]


def fixtures_problem(path: str | None, event: str, head: str) -> str | None:
    """Why the fixtures result does not let this scan pass, or None."""
    if not path:
        return None if event == "local" else "no fixtures result was given (--fixtures-result)"
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
        verdict, reason = document["verdict"], document.get("reason", "")
        matches = (document.get("schema") == SCHEMA and document.get("check") == CHECK
                   and document.get("scope", {}).get("mode") == "fixtures")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return f"the fixtures result {Path(path).name} is missing or unreadable"
    if not matches:
        return f"{Path(path).name} is not a fixtures result of this check"
    if document.get("head_sha") != head:
        return f"the fixtures result is for head {document.get('head_sha')}, not {head}"
    if document.get("tool") != {"name": TOOL_NAME, "version": TOOL_VERSION, "sha256": TOOL_SHA256}:
        return "the fixtures result was made with another scanner"
    if verdict != "passed":
        return f"the scanner fixtures did not pass ({verdict}: {reason})"
    return None


# --- commands ------------------------------------------------------------------------------------

def run_scan(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    out = Path(args.output).resolve()
    # The check judges expiry on today's date; only the unit tests pass a fixed --today.
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    event = args.event
    head = "unknown"  # until checked_head has accepted --head-sha
    commit: str | None = None
    bundles: list[Bundle] = []
    findings: list[dict] = []
    expired: list[str] = []
    soon: list[dict] = []
    changed_exceptions = False
    scope: dict = {"mode": "all", "base": None, "check_changed_in_this_change": False}
    description = "no bundle"

    def finish(verdict: str, reason: str, guidance: list[str]) -> int:
        warnings = expiry_warnings(soon)
        document = result_document(event=event, head=head, description=description, bundles=bundles,
                                   verdict=verdict, reason=reason, findings=findings, expired=expired,
                                   changed=changed_exceptions, scope=scope, commit=commit, soon=soon,
                                   warnings=warnings)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        for bundle in bundles:
            print(f"bundle {printable(bundle.name)}: {len(bundle.files)} files, {bundle.digest}")
        print_findings(findings)
        for warning in warnings:
            print(f"warning: {printable(warning)}")
        print(f"verdict: {verdict}: {printable(reason)}")
        for line in guidance:
            print(f"what to do: {printable(line)}")
        print(f"result: {printable(out)}")
        report_to_github(document, "Skill-bundle scan", guidance)
        return EXIT[verdict]

    try:
        # Read what the commit installs before any repository code runs: the packager
        # and sync_skill_assets.py are code a change can edit.
        snapshot = take_snapshot(root)
        commit = snapshot.commit
        head = checked_head(root, args.head_sha, commit)
        structure, unlisted = structure_problems(snapshot)
        names = [skill["name"] for skill in snapshot.collection]
        head_exceptions = snapshot.exceptions
        exceptions_text = head_exceptions
        notes = []
        if event == "pull_request":
            if not args.base:
                raise NotRun("a pull request scan needs --base, the base commit")
            changed = changed_paths(root, args.base, snapshot.commit)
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
        expired_entries = [entry for entry in head_entries if entry.id in expired]
        soon = expiring_soon(head_entries, today)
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
        findings = assemble(scans, sources) + agent_config_findings(snapshot)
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
        return finish("not_run", str(error), [GUIDANCE_NOT_RUN])
    for note in notes:
        print(f"note: {printable(note)}")
    fixtures = fixtures_problem(args.fixtures_result, event, head)
    reasons, guidance = [], []
    if problems:
        reasons.append("what the commit installs is not what was scanned: " + "; ".join(problems))
        guidance.append(GUIDANCE_STRUCTURE)
    if expired:
        reasons.append("expired exception(s): " + ", ".join(
            f"{entry.id} (expired after {entry.expires.isoformat()})" for entry in expired_entries))
        guidance.append(guidance_expired(expired_entries))
    agent = [r for r in gating(findings) if r["rule"] == AGENT_CONFIG_RULE]
    if agent:
        reasons.append("new or changed file(s) in a .claude/ folder, which Claude Code reads for everyone who "
                       "opens this repository with it: " + "; ".join(r["path"] for r in agent))
        guidance.append(GUIDANCE_AGENT_CONFIG)
    blocking = [r for r in gating(findings) if r["rule"] not in UNREAD_RULES and r not in agent]
    if blocking:
        reasons.append(f"{len(blocking)} new finding(s) at {' or '.join(GATE_SEVERITIES)}: " + "; ".join(
            f"{r['skill']} {r['path']} {r['rule']}" for r in blocking))
        guidance.append(GUIDANCE_FINDING)
    unread = [r for r in gating(findings) if r["rule"] in UNREAD_RULES]
    if unread:
        reasons.append("part of a bundle is an archive or a binary file, or the scanner could not read it, so it "
                       "was not all scanned: " + "; ".join(
            f"{r['skill']} {r['path']} {r['rule']}" for r in unread))
        guidance.append(GUIDANCE_UNREAD)
    if reasons:
        if fixtures:
            reasons.append(fixtures)
            guidance.append(GUIDANCE_FIXTURES)
        return finish("failed", " | ".join(reasons + notes), guidance)
    if fixtures:
        return finish("not_run", f"{fixtures}; a scanner that misses the planted problems proves nothing, so this "
                      "scan does not pass", [GUIDANCE_FIXTURES])
    lower = [r for r in findings if r["disposition"] == "new"]
    summary = (f"no new finding at {' or '.join(GATE_SEVERITIES)}; {len(lower)} new lower-severity finding(s) "
               "reported, not gated") if lower else "no new finding"
    return finish("passed", "; ".join([summary, *notes]), [])


# A placeholder `{U+XXXX}` in a fixture becomes that character, so that the committed files stay ASCII.
PLACEHOLDER = re.compile(r"\{U\+([0-9A-F]{4,6})\}")
ARCHIVE_SUFFIX = ".zip.fixture"


def materialize_text(data: bytes) -> bytes:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    return PLACEHOLDER.sub(lambda match: chr(int(match.group(1), 16)), text).encode("utf-8")


def materialize_fixture(source: Path, target: Path) -> None:
    """Copy a committed fixture, dropping the `.fixture` suffix that keeps it inert in the repository.

    A folder named `<name>.zip.fixture` becomes the archive `<name>.zip`, built here (deflated, so
    that its text is not readable without extracting it) rather than committed as a binary.
    """
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if any(part.endswith(ARCHIVE_SUFFIX) for part in relative.parts[:-1]):
            continue  # inside an archive folder: packed below
        destination = target / relative.as_posix().removesuffix(".fixture")
        if path.is_dir() and path.name.endswith(ARCHIVE_SUFFIX):
            destination.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
                for member in sorted(p for p in path.rglob("*") if p.is_file()):
                    name = member.relative_to(path).as_posix().removesuffix(".fixture")
                    archive.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), materialize_text(member.read_bytes()),
                                     zipfile.ZIP_DEFLATED)
        elif path.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(materialize_text(path.read_bytes()))


def run_fixtures(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    out = Path(args.output).resolve()
    base = root / FIXTURES
    expected = json.loads((base / "flagged" / "expected.json").read_text(encoding="utf-8"))
    head = "unknown"  # until checked_head has accepted --head-sha
    outcome: dict[str, dict] = {}
    try:
        commit = head_sha(root)
        if commit == "unknown":
            if args.head_sha:
                raise NotRun("--head-sha was given, but the folder is not a git checkout to check it against")
        else:
            head = checked_head(root, args.head_sha, commit)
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
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        print(f"verdict: not_run: {printable(error)}")
        report_to_github(document, "Skill-bundle scan fixtures", [GUIDANCE_NOT_RUN])
        return EXIT["not_run"]
    problems = []
    clean, flagged = outcome["clean"], outcome["flagged"]
    print(f"clean fixture {printable(clean['bundle'].name)}: {clean['verdict']}, {len(clean['records'])} finding(s)")
    print_findings(clean["records"])
    print(f"flagged fixture {printable(flagged['bundle'].name)}: {flagged['verdict']}")
    print_findings(flagged["records"])
    if clean["records"]:
        problems.append("the clean fixture has findings")
    if flagged["verdict"] != "failed":
        problems.append("the flagged fixture did not fail")
    if any(r["rule"] == "ARCHIVE_EXTRACTION_FAILED" for r in flagged["records"]):
        problems.append("the scanner could not extract the flagged fixture's archive (no usable temporary folder?)")
    for item in expected["findings"]:
        path = f"{FIXTURES}/flagged/{flagged['bundle'].name}/{item['path']}"
        hit = [r for r in flagged["records"] if r["path"].removesuffix(".fixture") == path and r["rule"] == item["rule"]
               and r["severity"] in GATE_SEVERITIES]
        if hit:
            print(f"detected as expected: {printable(path)} {printable(item['rule'])}")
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
    print(f"fixtures: {verdict}: {printable(reason)}")
    report_to_github(document, "Skill-bundle scan fixtures", [GUIDANCE_FIXTURES] if problems else [])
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
        command.add_argument("--head-sha", help="the commit to report as head: on a pull request, its head "
                             "(the checked-out merge commit's parent), not GitHub's merge commit")
        if name == "scan":
            command.add_argument("--base", help="base commit of a pull request")
            command.add_argument("--fixtures-result", help="the fixtures result for the same head; required "
                                 "except for --event local")
            # A fixed date, for the unit tests only; the check itself uses today's date.
            command.add_argument("--today", help=argparse.SUPPRESS)
    verify = commands.add_parser("verify")
    verify.add_argument("--result", required=True)
    verify.add_argument("--bundle", required=True, help="a bundle zip or extracted bundle folder")
    args = parser.parse_args(argv)
    return {"scan": run_scan, "fixtures": run_fixtures, "verify": run_verify}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
