"""A caller repository with its own layout, and a check that a skill's snippets keep it.

Record 0013's caller-layout rule: for a bounded request, a specialist skill writes
only the outputs the user asks for, at the path the user names or in one new
directory named in the answer. It never changes, moves or deletes an existing
file, never creates a project layout, and never edits dependency files,
lockfiles, `.gitignore` or CI. Tool caches stay inside the output directory or
outside the user's repository.

The caller repository is written at test time, not committed: its manifests
would otherwise count as this repository's dependency manifests. It is the only
entry of a new temporary directory, and every snapshot covers that whole
directory. A write that leaves the repository but stays inside that temporary
directory, through `../` or an absolute path, then shows as a new path that
starts with `../`. A write outside the temporary directory is not seen: for
example three levels up from the output directory, or an absolute path in the
system temporary directory. Such a file also stays behind on disk.

A runner sets HOME to a new, empty directory (`isolated_home`). While it is set,
every snapshot covers that directory too, and its paths start with `~/`. Only the
tool cache files in `HOME_CACHE_FILES`, and the directories on the way to them,
may appear there. Any other new path there, such as
an output written to `~/`, is a write outside the caller repository. The tree
that a runner records while the home directory is set shows such a path; a
snapshot taken after the runner returns does not, because the home directory is
gone by then.

The harness is shared, not automatic. The caller repository, the snapshots,
`layout_problems`, `RULE_PHRASES`, `FORBIDDING_SENTENCES` and
`caller_file_mentions` serve every skill. Nothing here finds a skill's snippets
or knows how to run them. `CALLER_LAYOUT_SKILLS` lists the skills that are
checked, and a skill without an entry is not checked. A new skill with
snippets that write files does three things:

* it adds an entry with its own runner. The runner runs the skill's shipped
  snippets in a new output directory and returns the tree states it took while
  the tool still held its caches, since a tool such as DuckDB removes its
  temporary files when it closes;
* the entry declares the skill's outputs, its cache directory and the rule
  phrases that each of its references states next to its snippets;
* its SKILL.md repeats `RULE_PHRASES` word for word, the forbidding sentences
  included.

The project-layout check is name-based: it knows the names in `LAYOUT_PARTS`
and the QGIS suffixes. A new file with any other name inside the output
directory is caught by the skill's declared outputs instead.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import hashlib
import os
from pathlib import Path
import re
import tempfile
from typing import Callable, Iterator, Mapping, NamedTuple
from unittest import mock

from openmapstack.checks.spatial import EXTENSION_DIR_ENV

ROOT = Path(__file__).resolve().parents[1]

# Each part matches whole path components, anywhere in a new path.
LAYOUT_PARTS = (
    "project.yaml",
    "data/source",
    "data/derived",
    "data/overrides",
    "runs",
    "validation",
    "dashboard",
    "dashboard.html",
)
LAYOUT_SUFFIXES = (".qgz", ".qgs")

# The only sentences that may name a caller-owned file or a project-layout part
# in a listed skill's installed text. Each SKILL.md states them word for word.
FORBIDDING_SENTENCES = (
    "Never create a project layout: `project.yaml`, `data/source/`, `data/derived/`, `data/overrides/`, "
    "`runs/`, `validation/`, a dashboard or a QGIS project.",
    "Never edit dependency files, lockfiles, `.gitignore` or CI configuration.",
)

# The phrases each listed SKILL.md must state, compared case-insensitively with
# whitespace normalized.
RULE_PHRASES = (
    "Write only the outputs the user asks for",
    "one new directory that you name in the answer",
    "Keep the provenance record there, with every input you download",
    "Read an input that already exists where it is, and record its path and SHA-256",
    "Run snippets with that directory as the working directory",
    "tool caches inside it or outside the user's repository",
    "Never change, move or delete an existing file",
    *FORBIDDING_SENTENCES,
)

# Caller-owned files and project-layout parts, by name or by a few common word forms
# ("ignore list", "requirements file", "Python requirements").
CALLER_OWNED = re.compile(
    r"(?<![\w.-])\.gitignore\b|\brequirements[\w.-]*\.txt\b|\bpyproject\.toml\b|\b[\w-]+\.lock\b"
    r"|(?i:\block ?files?\b|\bdependency files?\b|\bignore (?:list|file)s?\b"
    r"|\brequirements (?:list|file)s?\b|\bpython requirements\b)|\bpackage(?:-lock)?\.json\b|\bPipfile\b"
    r"|\benvironment\.ya?ml\b|\bsetup\.(?:py|cfg)\b|\.github/|\bCI\b"
    r"|(?<![\w.-])project\.yaml\b|(?<![\w./:-])(?:data/(?:source|derived|overrides)|runs|validation)/"
    r"|(?i:\bdashboards?\b|\bQGIS project\b)|\.qg[sz]\b"
)

CALLER_FILES = {
    "README.md": "# Caller app\n\nThis repository has its own layout.\n",
    "pyproject.toml": '[project]\nname = "caller-app"\nversion = "0.1.0"\n',
    "uv.lock": "version = 1\n",
    "requirements.txt": "# pinned by the caller\n",
    ".gitignore": "__pycache__/\n",
    ".github/workflows/ci.yml": "name: ci\non: [push]\njobs: {}\n",
    "src/app/__init__.py": '"""The caller\'s own package."""\n',
    "data/raw/stops.csv": "stop_id,name\n1,Central\n",
    # A tool default that writes to ./cache would land next to this file.
    "cache/README.md": "The caller's own cache folder.\n",
}


# The tool cache files that may appear under the patched home directory, as
# patterns relative to it; each `*` matches within one path component. Each
# entry is a file that a tool really writes there, in the tool's own layout:
#
# * `.duckdb/extensions/<version>/<platform>/<name>.duckdb_extension` and its
#   `.info` file: DuckDB's default extension directory, which `INSTALL` fills
#   when no extension directory is set. `isolated_home` pins one outside the
#   home directory, so a snippet that installs an extension writes here only if
#   it drops that setting.
#
# A directory is allowed only on the way to such a file. Any other path in the
# extension directory, such as `~/.duckdb/extensions/schools.parquet`, is
# reported. Not listed, so a new path there is reported: the rest of `~/.duckdb`
# (persistent secrets are not a cache), OSMnx's HTTP cache and logs (`./cache`
# and `./logs`, against the working directory, never the home directory), PROJ's
# user data directory `~/.local/share/proj` (written only with network grids,
# which no snippet enables), and pip or uv caches (no snippet installs a package).
HOME_CACHE_FILES = (
    ".duckdb/extensions/*/*/*.duckdb_extension",
    ".duckdb/extensions/*/*/*.duckdb_extension.info",
)
HOME_PREFIX = "~/"

# The patched home directories, innermost last; `isolated_home` maintains it.
_PATCHED_HOMES: list[Path] = []


class TreeState(NamedTuple):
    files: dict[str, str]
    dirs: frozenset[str]


def make_caller_repo(root: Path) -> Path:
    """Write the caller repository under ``root`` and return ``root``.

    ``root``'s parent is the snapshot scope of `caller_state`, so it must hold
    nothing else.
    """
    root = Path(root)
    if root.parent.exists() and any(root.parent.iterdir()):
        raise ValueError(f"the caller repository must be the only entry of its parent: {root.parent}")
    for relative, content in CALLER_FILES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def tree_state(root: Path) -> TreeState:
    """{relative path: sha256} for every file, plus the set of directories."""
    root = Path(root)
    files: dict[str, str] = {}
    dirs: set[str] = set()
    for current, dirnames, filenames in os.walk(root):
        base = Path(current)
        for name in dirnames:
            path = base / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                files[relative] = "symlink:" + os.readlink(path)
            else:
                dirs.add(relative)
        for name in filenames:
            path = base / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                files[relative] = "symlink:" + os.readlink(path)
            else:
                files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return TreeState(files, frozenset(dirs))


def caller_state(root: Path) -> TreeState:
    """The tree of ``root``'s parent, with each path relative to ``root``.

    Paths in the caller repository read as before; a path beside it starts with
    `../`. The repository directory itself is left out. While `isolated_home`
    is active, the patched home directory's tree is added, each path starting
    with `~/`.
    """
    root = Path(root)
    scope = tree_state(root.parent)
    prefix = root.name + "/"

    def relative(path: str) -> str:
        return path[len(prefix):] if path.startswith(prefix) else "../" + path

    files = {relative(path): digest for path, digest in scope.files.items()}
    dirs = {relative(path) for path in scope.dirs if path != root.name}
    for home in _PATCHED_HOMES[-1:]:
        if home.resolve().is_relative_to(root.parent.resolve()):
            raise AssertionError("the patched home directory lies inside the snapshot scope")
        home_tree = tree_state(home)
        files.update({HOME_PREFIX + path: digest for path, digest in home_tree.files.items()})
        dirs.update(HOME_PREFIX + path for path in home_tree.dirs)
    return TreeState(files, frozenset(dirs))


def caller_file_mentions(text: str) -> list[str]:
    """Each sentence of ``text`` that names a caller-owned file or a layout part.

    `FORBIDDING_SENTENCES` are removed first, with whitespace normalized. The
    check is lexical: a sentence that forbids a change in other words is
    reported too, and a rule that edits a caller file in words that
    `CALLER_OWNED` does not list passes.
    """
    flat = " ".join(text.split())
    for sentence in FORBIDDING_SENTENCES:
        flat = flat.replace(sentence, " ")
    return [sentence.strip() for sentence in re.split(r"(?<=[.!?:;])\s+", flat) if CALLER_OWNED.search(sentence)]


def _layout_prefix(path: str) -> str | None:
    """The leading part of ``path`` that forms a project layout, if any."""
    parts = path.split("/")
    for index in range(len(parts)):
        if parts[index].endswith(LAYOUT_SUFFIXES):
            return "/".join(parts[:index + 1])
        for layout in LAYOUT_PARTS:
            pattern = layout.split("/")
            if parts[index:index + len(pattern)] == pattern:
                return "/".join(parts[:index + len(pattern)])
    return None


def _parent(path: str) -> str:
    return path.rpartition("/")[0]


def _home_cache_paths(home: set[str], files: Mapping[str, str]) -> set[str]:
    """The paths in ``home`` that are `HOME_CACHE_FILES` files, or directories on the way to one."""
    patterns = [pattern.split("/") for pattern in HOME_CACHE_FILES]
    caches = set()
    for path in home & set(files):
        parts = path[len(HOME_PREFIX):].split("/")
        if any(len(parts) == len(pattern) and all(map(fnmatchcase, parts, pattern)) for pattern in patterns):
            caches.add(path)
    for path in list(caches):
        while (path := _parent(path)) in home:
            caches.add(path)
    return caches


def layout_problems(root: Path, before: TreeState, out_name: str, *, after: TreeState | None = None,
                    declared: Callable[[str], bool] | None = None) -> list[str]:
    """What changed around ``root`` since ``before``, against the caller-layout rule.

    ``before`` and ``after`` are `caller_state` snapshots; ``after`` defaults to
    the state now. ``declared(relative)`` says whether a path relative to the
    output directory is one the skill declares; every other new path inside it
    is reported. A new path under the patched home directory (`~/`) is reported
    unless it is a tool cache file in `HOME_CACHE_FILES`.
    """
    if after is None:
        after = caller_state(root)
    problems = []
    if out_name in before.files or out_name in before.dirs:
        problems.append(f"output directory already existed: {out_name}")
    for path, digest in sorted(before.files.items()):
        if path not in after.files:
            problems.append(f"deleted existing file: {path}")
        elif after.files[path] != digest:
            problems.append(f"changed existing file: {path}")
    old = set(before.files) | before.dirs
    new = (set(after.files) | after.dirs) - old
    inside = {path for path in new if path == out_name or path.startswith(out_name + "/")}
    home = {path for path in new if path.startswith(HOME_PREFIX)}
    for path in sorted(new - inside - home):
        if _parent(path) not in new:
            where = "the caller repository" if path.startswith("../") else "the output directory"
            problems.append(f"new path outside {where}: {path}")
    home_caches = _home_cache_paths(home, after.files)
    for path in sorted(home - home_caches):
        if _parent(path) not in home or _parent(path) in home_caches:
            problems.append(f"new path outside the caller repository, in the home directory and not a tool cache: "
                            f"{path}")
    if declared is not None:
        def is_declared(path: str) -> bool:
            return path == out_name or declared(path[len(out_name) + 1:])
        for path in sorted(inside):
            if not is_declared(path) and is_declared(_parent(path)):
                problems.append(f"undeclared path in the output directory: {path}")
    layouts = {prefix for path in new if (prefix := _layout_prefix(path)) and prefix in new}
    problems += [f"project layout created: {prefix}" for prefix in sorted(layouts)]
    return problems


@contextmanager
def isolated_home() -> Iterator[Path]:
    """Point HOME and XDG_CACHE_HOME at a new directory outside any caller repository.

    A tool default that writes under the home directory then lands outside the
    caller's repository, and `caller_state` shows it with a `~/` prefix until the
    context exits. DuckDB looks for extensions under HOME, so the current
    extension directory is pinned first.
    """
    with tempfile.TemporaryDirectory(prefix="caller-home-") as home:
        env = {"HOME": home, "XDG_CACHE_HOME": str(Path(home) / ".cache")}
        if not os.environ.get(EXTENSION_DIR_ENV):
            env[EXTENSION_DIR_ENV] = str(Path.home() / ".duckdb" / "extensions")
        _PATCHED_HOMES.append(Path(home))
        try:
            with mock.patch.dict(os.environ, env):
                yield Path(home)
        finally:
            _PATCHED_HOMES.pop()


def run_osm_data_analysis(root: Path, out_name: str, text: str | None = None,
                          from_root: bool = False) -> list[TreeState]:
    """Run the osm-data-analysis copy of osm-features.md in ``root/out_name``.

    The text says to run the statements with the output directory as the
    working directory; ``from_root`` runs them from the caller's root instead, a
    negative control. After the snippets, a sort forces DuckDB to spill into the
    temp directory the snippets set, and the tree is recorded before DuckDB
    removes those files. Returns that `caller_state`.
    """
    from tests.test_osm_features import (DEFAULT_SUBSTITUTIONS, force_spill, run_shipped_snippets,
                                         spatial_connection_or_skip, working_directory)

    if text is None:
        text = (ROOT / "skills/osm-data-analysis/references/osm-features.md").read_text(encoding="utf-8")
    # Skip before HOME moves when Spatial is absent and no extension directory is set.
    spatial_connection_or_skip().close()
    root = Path(root)
    out = root / out_name
    substitutions = dict(DEFAULT_SUBSTITUTIONS)
    if from_root:
        substitutions["'<pinned extract file>'"] = f"'{out_name}/schools.osm'"
    during: list[TreeState] = []

    def spill_and_record(connection) -> None:
        force_spill(connection)
        during.append(caller_state(root))

    with isolated_home() as home:
        if Path(home).resolve().is_relative_to(root.parent.resolve()):
            raise AssertionError("the patched home directory lies inside the snapshot scope")
        connection = run_shipped_snippets(out, text=text, substitutions=substitutions,
                                          working_dir=root if from_root else None,
                                          while_open=spill_and_record)
        # DuckDB resolves a relative temp directory against the working directory
        # when it closes, so close it where the statements ran.
        with working_directory(root if from_root else out):
            connection.close()
    return during


@dataclass(frozen=True)
class CallerLayoutSkill:
    # runner(root, out_name) runs the shipped snippets and returns the tree states
    # it took while the tool held its caches.
    runner: Callable[..., list[TreeState]]
    out_name: str
    # Every path, relative to the output directory, that the run leaves there.
    outputs: frozenset[str]
    # The cache directory inside the output directory; anything may appear under
    # it while the tool runs.
    cache: str = "cache"
    # The phrases of the rule that each reference, by its path in the skill,
    # states next to its snippets.
    reference_phrases: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def declared(self, relative: str) -> bool:
        return relative in self.outputs or relative.startswith(self.cache + "/")


CALLER_LAYOUT_SKILLS = {
    "osm-data-analysis": CallerLayoutSkill(
        runner=run_osm_data_analysis,
        out_name="osm-schools",
        outputs=frozenset({"schools.parquet", "provenance.json", "schools.osm",
                           "cache", "cache/raw-features.parquet"}),
        reference_phrases={"references/osm-features.md": (
            "Write only the outputs the user asks for",
            "or else in one new directory that you name in the answer",
            "Keep the provenance record there, with every input you download",
            "Read an input that already exists where it is, and record its path and SHA-256",
            "Make a `cache` directory inside the output directory",
            "run the statements below with the output directory as the working directory",
            "Never change, move or delete files around it",
        )},
    ),
}
