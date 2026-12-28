#!/usr/bin/env python3
"""Compare two QGIS project archives, ignoring the analysis time in the credits header.

Usage: compare_qgis_project.py COMMITTED.qgz REGENERATED.qgz

`project.qgs` carries the credits header that `openmapstack/credits.py` writes:
`Analysis made: <runs.latest.completed_at> [clock:runs.latest.completed_at]`. That
time is new on every run, so a byte comparison of the archive can never pass on a
regenerated example. This compares every member of the two archives, with only that
time replaced in `.qgs` files, and prints the lines that differ. Exit status 0 means
the projects match, 1 that they differ, 2 that an archive cannot be read.
"""
from __future__ import annotations

import difflib
import re
import sys
import zipfile
from pathlib import Path

# The credits header names its clock; only a time followed by a known clock is replaced.
ANALYSIS_TIME = re.compile(
    r"(Analysis made: )\S+((?: \(project updated time; no canonical run yet\))?"
    r" \[clock:(?:runs\.latest\.completed_at|project\.updated_at)\])"
)


def normalised(name: str, data: bytes) -> bytes:
    if not name.endswith(".qgs"):
        return data
    return ANALYSIS_TIME.sub(r"\1<analysis time>\2", data.decode("utf-8")).encode("utf-8")


def members(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {name: normalised(name, archive.read(name)) for name in sorted(archive.namelist())}


def differences(committed: Path, regenerated: Path) -> list[str]:
    """The lines that differ, as a unified diff per member; empty when the projects match."""
    old, new = members(committed), members(regenerated)
    lines: list[str] = []
    for name in sorted(set(old) | set(new)):
        if name not in old or name not in new:
            lines.append(f"{name}: only in {'the regenerated' if name in new else 'the committed'} archive")
            continue
        if old[name] == new[name]:
            continue
        try:
            a, b = old[name].decode("utf-8").splitlines(), new[name].decode("utf-8").splitlines()
        except UnicodeDecodeError:
            lines.append(f"{name}: binary member differs")
            continue
        lines += difflib.unified_diff(a, b, f"committed/{name}", f"regenerated/{name}", lineterm="", n=1)
    return lines


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print(__doc__.splitlines()[2], file=sys.stderr)
        return 2
    try:
        lines = differences(Path(args[0]), Path(args[1]))
    except (OSError, zipfile.BadZipFile) as error:
        print(f"cannot read a QGIS project archive: {error}", file=sys.stderr)
        return 2
    if not lines:
        print("The QGIS projects match, apart from the analysis time in the credits header.")
        return 0
    print("\n".join(lines))
    return 1


if __name__ == "__main__":
    sys.exit(main())
