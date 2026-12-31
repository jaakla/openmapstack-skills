#!/usr/bin/env python3
"""Install the collection with the `skills` CLI in throwaway directories and check the result.

Two documented choices are checked for each agent: all skills (`--skill '*'`)
and one skill (`--skill open-map-stack`). Each install runs in a new project
directory with its own HOME, and the CLI's telemetry is off. A pre-existing,
unrelated skill is placed in every skills directory the agents use first.
The check passes only when:

* the installed skill directories are exactly the expected names, and each is a
  byte-for-byte copy of `skills/<name>/` in the checkout;
* nothing else is added apart from the installer's `skills-lock.json`, and no
  pre-existing file is changed or removed;
* with skills installed first (`preinstalled`), they stay byte-identical and the
  lock file records them next to the new one;
* running the same command again leaves an identical tree.

The installer is fetched with `npx`, so the first run needs network access to
the npm registry. The source is a local checkout, so no GitHub access is needed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
# The `skills` CLI version that the README and homepage commands use.
SKILLS_CLI_VERSION = "1.5.26"
AGENTS = ("codex", "cursor", "claude-code")
ONE_SKILL = "open-map-stack"
LOCK_FILE = "skills-lock.json"
# Installer bookkeeping files that may be added beside the skills.
LOCK_NAMES = (LOCK_FILE, ".skill-lock.json")
# Skills directories the supported agents read, relative to the project and to HOME.
SEEDED_DIRECTORIES = (".agents/skills", ".claude/skills", ".cursor/skills", ".codex/skills")
SENTINEL = "existing-unrelated-skill"


class SmokeFailure(AssertionError):
    """An install produced something other than the expected skills."""


def collection_names(checkout: Path = ROOT) -> list[str]:
    manifest = json.loads((checkout / "collection.json").read_text(encoding="utf-8"))
    return [skill["name"] for skill in manifest["skills"]]


def _without_times(value):
    if isinstance(value, dict):
        return {key: _without_times(item) for key, item in value.items()
                if key not in ("installedAt", "updatedAt")}
    if isinstance(value, list):
        return [_without_times(item) for item in value]
    return value


def snapshot(root: Path) -> dict[str, str]:
    """Map every path under root to a content hash, link target or directory marker.

    Installer lock files are hashed without their install and update times, which a
    repeat install refreshes; every other field, such as the skill hashes, counts.
    """
    entries = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            entries[relative] = "link:" + os.readlink(path)
        elif path.is_dir():
            entries[relative] = "dir"
        else:
            data = path.read_bytes()
            if path.name in LOCK_NAMES:
                data = json.dumps(_without_times(json.loads(data)), sort_keys=True).encode()
            entries[relative] = "sha256:" + hashlib.sha256(data).hexdigest()
    return entries


def _seed(sandbox: Path) -> None:
    for base in ("project", "home"):
        for directory in SEEDED_DIRECTORIES:
            skill = sandbox / base / directory / SENTINEL
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                f"---\nname: {SENTINEL}\ndescription: Must survive the install unchanged.\n---\n",
                encoding="utf-8")


def _environment(sandbox: Path) -> dict[str, str]:
    npm_cache = os.environ.get("npm_config_cache") or str(Path.home() / ".npm")
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(sandbox / "home"),
        "DISABLE_TELEMETRY": "1",
        "DO_NOT_TRACK": "1",
        "npm_config_cache": npm_cache,
        "npm_config_update_notifier": "false",
        "NO_COLOR": "1",
    }
    if os.environ.get("CI"):
        environment["CI"] = os.environ["CI"]
    return environment


def _run(command: list[str], sandbox: Path) -> str:
    result = subprocess.run(command, cwd=sandbox / "project", env=_environment(sandbox),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            timeout=600)
    if result.returncode:
        raise SmokeFailure(f"{' '.join(command)} exited {result.returncode}:\n{result.stdout}")
    return result.stdout


def check_install(sandbox: Path, before: dict[str, str], after: dict[str, str],
                  expected: list[str], checkout: Path) -> list[str]:
    """Return the installed skill directories, or raise SmokeFailure.

    A lock file that existed before may change: its content is checked separately.
    """
    changed = sorted(path for path, value in before.items() if after.get(path) != value
                     and not (path.rsplit("/", 1)[-1] in LOCK_NAMES and path in after))
    if changed:
        raise SmokeFailure(f"pre-existing paths changed or removed: {changed}")
    added = sorted(set(after) - set(before))
    # An installed skill is <base>/.../skills/<name>/SKILL.md; deeper SKILL.md files
    # inside a skill's own folders do not count as separate installs.
    installed = sorted(path.removesuffix("/SKILL.md") for path in added
                       if path.endswith("/SKILL.md") and path.split("/")[-3:-2] == ["skills"])
    names = sorted({path.rsplit("/", 1)[1] for path in installed})
    if names != sorted(expected):
        raise SmokeFailure(f"installed skills {names}, expected {sorted(expected)}")
    for directory in installed:
        name = directory.rsplit("/", 1)[1]
        source = snapshot(checkout / "skills" / name)
        copy = {path[len(directory) + 1:]: value for path, value in after.items()
                if path.startswith(directory + "/")}
        if copy != source:
            missing = sorted(set(source) - set(copy))
            extra = sorted(set(copy) - set(source))
            different = sorted(path for path in set(source) & set(copy) if source[path] != copy[path])
            raise SmokeFailure(f"{directory} differs from skills/{name}: missing {missing[:5]}, "
                               f"extra {extra[:5]}, different {different[:5]}")
    allowed = {path for path in added if path.rsplit("/", 1)[-1] in LOCK_NAMES}
    for directory in installed:
        allowed.add(directory)
        allowed.update(path for path in added if path.startswith(directory + "/"))
    parents = set()
    for directory in installed:
        parts = directory.split("/")
        parents.update("/".join(parts[:index]) for index in range(1, len(parts)))
    unexpected = sorted(path for path in added if path not in allowed and path not in parents)
    if unexpected:
        raise SmokeFailure(f"unexpected paths added: {unexpected[:10]}")
    return installed


def smoke(agent: str, selection: str, *, version: str = SKILLS_CLI_VERSION, checkout: Path = ROOT,
          installer: list[str] | None = None, copy: bool = False, global_: bool = False,
          preinstalled: tuple[str, ...] = ()) -> dict:
    """Install one documented choice for one agent twice and check both results.

    ``preinstalled`` skills are installed first with the same command, so the
    check covers an install next to them.
    """
    expected = collection_names(checkout) if selection == "*" else [selection]

    def add(skill: str) -> list[str]:
        command = list(installer or ["npx", "-y", f"skills@{version}"])
        command += ["add", str(checkout), "--skill", skill, "-a", agent, "-y"]
        if copy:
            command.append("--copy")
        if global_:
            command.append("-g")
        return command

    command = add(selection)
    with tempfile.TemporaryDirectory(prefix="oms-install-smoke-") as temporary:
        sandbox = Path(temporary)
        _seed(sandbox)
        for skill in preinstalled:
            _run(add(skill), sandbox)
        before = snapshot(sandbox)
        output = _run(command, sandbox)
        after = snapshot(sandbox)
        installed = check_install(sandbox, before, after, expected, checkout)
        locks = [sandbox / path for path in after if path.rsplit("/", 1)[-1] in LOCK_NAMES]
        if not global_ and sandbox / "project" / LOCK_FILE not in locks:
            raise SmokeFailure(f"a project install wrote no {LOCK_FILE}")
        for lock_path in locks:
            recorded = sorted(json.loads(lock_path.read_text(encoding="utf-8")).get("skills", {}))
            if recorded != sorted(set(expected) | set(preinstalled)):
                raise SmokeFailure(f"{lock_path.relative_to(sandbox)} records {recorded}")
        if any(path.startswith("project/") for path in installed) == global_:
            raise SmokeFailure(f"{'global' if global_ else 'project'} install went to {installed}")
        _run(command, sandbox)
        again = snapshot(sandbox)
        if again != after:
            difference = sorted(path for path in set(after) | set(again) if after.get(path) != again.get(path))
            raise SmokeFailure(f"repeat install changed {difference[:10]}")
    return {"agent": agent, "selection": selection, "preinstalled": list(preinstalled), "installed": installed,
            "command": " ".join("'*'" if part == "*" else part for part in command),
            "output_tail": output.strip().splitlines()[-1:] if output.strip() else []}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--skills-version", default=SKILLS_CLI_VERSION,
                        help=f"skills CLI version for npx (default {SKILLS_CLI_VERSION})")
    parser.add_argument("--agent", action="append", choices=AGENTS,
                        help="agent to install for; repeat for several (default: all)")
    parser.add_argument("--copy", action="store_true", help="add --copy to every install")
    parser.add_argument("--global", dest="global_", action="store_true",
                        help="add -g: install into the throwaway HOME instead of the project")
    args = parser.parse_args(argv)
    if not shutil.which("npx"):
        print("npx not found: install Node.js with npm", file=sys.stderr)
        return 2
    failures = 0
    for agent in args.agent or AGENTS:
        for selection in ("*", ONE_SKILL):
            try:
                result = smoke(agent, selection, version=args.skills_version, copy=args.copy,
                               global_=args.global_)
                print(f"PASS {result['command']}: {', '.join(result['installed'])}; "
                      "repeat install identical")
            except SmokeFailure as error:
                failures += 1
                print(f"FAIL skills@{args.skills_version} -a {agent} --skill {selection!r}: {error}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
