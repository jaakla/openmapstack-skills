"""Plan Python dependency setup without changing the CLI's own environment."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name

from .project import ProjectError, get_in


NATIVE_SETUP = {
    "gdal": (
        "Install GDAL using your system package manager, Conda, or a container; "
        "verify gdalinfo --version and the drivers your pipeline needs. Python "
        "osgeo bindings also need a compatible libgdal and must be available to "
        "the pipeline interpreter; system Python bindings are not automatically "
        "visible inside uvx or the project virtualenv. Use runtime.implementation.command "
        "to run an already prepared GIS environment. A flat gdal entry, in any case, describes "
        "the native library; to have run install the Python bindings, declare their distribution "
        "under environment.packages. See https://gdal.org/en/stable/download.html"
    ),
    "proj": (
        "Install PROJ and its required data/grids through your system package manager "
        "or a GIS environment, or declare pyproj under environment.packages if that "
        "is the API the pipeline uses. Verify the actual transformations and grids "
        "in the pipeline runtime. See https://proj.org/en/stable/install.html"
    ),
    "qgis": (
        "Install QGIS with its matching Python bindings and use runtime.implementation.command "
        "to select that runtime. A uvx environment does not provide PyQGIS. "
        "See https://qgis.org/download/"
    ),
    "postgis": (
        "Install PostGIS on the PostgreSQL server hosting the target database (or use "
        "a PostGIS-enabled service/container). Have the database administrator enable "
        "CREATE EXTENSION postgis in that database, then verify with "
        "SELECT PostGIS_Full_Version(). Installing a Python client or local psql "
        "does not install the server extension. See https://postgis.net/documentation/getting_started/"
    ),
    "postgresql": (
        "Provision a PostgreSQL server or use an existing service; verify connectivity "
        "and the server version in the target database. Installing a Python client "
        "does not provision a database. See https://www.postgresql.org/download/"
    ),
}
NATIVE_SETUP["postgres"] = NATIVE_SETUP["postgresql"]

# `runtime.environment.tools` records tools that are not Python packages: a language runtime, a
# command-line program, a package of another ecosystem. `run` shows them and installs nothing.
TOOLS_KEY = "tools"

# Language runtimes and package managers of other ecosystems. A flat entry under one of these
# names is a tool, not a Python package pin: `run` does not pass it to the package installer and
# says where it belongs. Any other flat entry is still read as a Python package, because a name
# that is neither known here nor installed cannot be told apart offline.
OTHER_ECOSYSTEM_TOOLS = frozenset({"bun", "deno", "java", "node", "nodejs", "npm", "npx", "pnpm", "yarn"})


def descriptive_name(name: Any) -> str | None:
    """`python` or a native tool's key, for a flat entry written in any case or with spaces around it.

    These entries describe an external runtime; `run` never installs them. Their usual written
    names are capitalised (`Python`, `QGIS`, `PostGIS`), so the spelling must not decide.
    """
    key = str(name).strip().casefold()
    return key if key in {"python", *NATIVE_SETUP} else None


def descriptive_entries(environment: dict[str, Any], key: str) -> list[tuple[str, Any]]:
    """The entries of `environment` that spell the descriptive `key`, exact spelling first."""
    entries = [(str(name), value) for name, value in environment.items() if descriptive_name(name) == key]
    return sorted(entries, key=lambda entry: entry[0] != key)


def is_tools_mapping(name: Any, value: Any) -> bool:
    """Whether an entry is the `tools` mapping, which records tools and is never installed."""
    return name == TOOLS_KEY and isinstance(value, dict)


def flat_requirement_candidates(environment: dict[str, Any]) -> list[str]:
    """The flat entries of `runtime.environment` that are neither descriptive nor the tools mapping.

    These are what `run` would read as Python package pins, before the names of tools of other
    ecosystems are set aside.
    """
    return [
        str(name) for name, value in environment.items()
        if descriptive_name(name) is None and name != "packages" and not is_tools_mapping(name, value)
    ]


def tool_name(name: Any) -> str:
    """A flat entry's name as the list of known tools spells it.

    Surrounding spaces, extras and a version written into the key are dropped, and so are the
    separators that spellings of one tool differ by (`node.js`, `node_js`, `NodeJS`).
    """
    text = str(name).strip()
    try:
        text = Requirement(text).name
    except InvalidRequirement:
        pass
    return canonicalize_name(text).replace("-", "")


def is_other_ecosystem_tool(name: str) -> bool:
    """Whether a flat entry names a known tool that is not a Python package."""
    return tool_name(name) in OTHER_ECOSYSTEM_TOOLS


def is_package_pin(name: str, value: Any) -> bool:
    """Whether a flat entry of `runtime.environment` is a Python package pin that `run` installs."""
    return str(name) in flat_requirement_candidates({name: value}) and not is_other_ecosystem_tool(name)


def declared_tools(project: dict[str, Any]) -> dict[str, str]:
    """The tools that `runtime.environment.tools` records, by name, as written."""
    environment = get_in(project, "runtime", "environment", default={})
    tools = environment.get(TOOLS_KEY) if isinstance(environment, dict) else None
    if not isinstance(tools, dict):
        return {}
    return {str(name): str(version).strip() for name, version in tools.items()}


def runtime_warnings(project: dict[str, Any]) -> list[dict[str, str]]:
    """Non-blocking runtime advisories, separate from artifact validation.

    Native declarations do not tell us which binary, binding, container, or
    remote server the pipeline actually uses. Do not invent successful checks
    from a similarly named executable on the CLI's PATH.
    """
    environment = get_in(project, "runtime", "environment", default={})
    if not isinstance(environment, dict):
        return []
    warnings = []
    implementation = get_in(project, "runtime", "implementation", default={})
    pythons = descriptive_entries(environment, "python")
    requested = pythons[0][1] if pythons else None
    if len(pythons) > 1:
        # Every spelling is named, so that no declaration is dropped without a word.
        written = ", ".join(f"{name.strip()}: {str(value).strip()}" for name, value in pythons)
        warnings.append({"code": "runtime.python_declared_more_than_once", "message": (
            f"runtime.environment declares Python more than once ({written}); compared: "
            f"{pythons[0][0].strip()}. Keep one entry."
        )})
    uses_cli_python = implementation.get("command") is None and Path(
        implementation.get("pipeline", "")
    ).suffix.lower() == ".py"
    if requested is not None and uses_cli_python:
        requested = str(requested).strip()
        constraint = re.sub(r"(?<=\.)[xX]$", "*", requested)
        if re.fullmatch(r"\d+(?:\.\d+)?", constraint):
            constraint += ".*"
        if not constraint.startswith(("<", ">", "=", "!", "~")):
            constraint = f"=={constraint}"
        actual = platform.python_version()
        try:
            matches = SpecifierSet(constraint).contains(actual, prereleases=True)
        except InvalidSpecifier:
            warnings.append({"code": "runtime.python_unverified", "message": (
                f"Cannot compare runtime.environment.python={requested!r} with Python {actual}. "
                "Use a version such as '3.12' or a version constraint such as '>=3.12,<3.13'."
            )})
        else:
            if not matches:
                warnings.append({"code": "runtime.python_mismatch", "message": (
                    f"project.yaml requests Python {requested}; the pipeline will use Python {actual}. "
                    "Select a matching interpreter with uvx --python VERSION openmapstack run project.yaml, "
                    "or use runtime.implementation.command to select your prepared runtime."
                )})
    for name, instructions in NATIVE_SETUP.items():
        entries = [
            (written, str(value).strip()) for written, value in descriptive_entries(environment, name)
            # Bundled GDAL is not a request for a system libgdal installation.
            # The canonical pipeline remains responsible for loading spatial.
            if not (name == "gdal" and str(value).strip().casefold() == "duckdb spatial extension")
        ]
        if not entries:
            continue
        if len(entries) == 1 and entries[0][0] == name:
            declaration = entries[0][1]
        else:
            # Every spelling is named, so that no declaration is dropped without a word.
            declaration = ", ".join(f"{written.strip()}: {value}" for written, value in entries)
        warnings.append({"code": f"runtime.{name}_unverified", "message": (
            f"Native dependency {name} ({declaration}) is not installed or verified automatically. "
            + instructions
        )})
    for name in flat_requirement_candidates(environment):
        if is_other_ecosystem_tool(name):
            warnings.append({"code": f"runtime.{tool_name(name)}_not_a_python_package", "message": (
                f"A flat entry runtime.environment.{name} is read as the {tool_name(name)} tool of another "
                f"ecosystem, and run does not install it. Record the tool under runtime.environment.tools, "
                f"where it is shown and never installed; to install a Python distribution of this name, "
                f"declare it under runtime.environment.packages."
            )})
    return warnings


def pinned_requirement(name: str, version: Any) -> str:
    """A flat `name: version` declaration as a requirement: an exact pin, an `x` wildcard or a constraint."""
    version = str(version).strip()
    # The shipped contract historically uses pins such as 1.2.x.
    version = re.sub(r"(?<=\.)[xX](?=$)", "*", version)
    constraint = version if version.startswith(("<", ">", "=", "!", "~")) else f"=={version}"
    return f"{name}{constraint}"


def declared_package_pins(project: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The Python packages that `runtime.environment` pins, by canonical name.

    Each has `name` and `declared` as written, `always` (the versions every requirement without
    a marker allows, or None) and `conditional` (one specifier for each requirement with a
    marker, which applies only in some environments). What `run` does not install is left out,
    as in `python_requirements`: `python`, the native tools, the `tools` mapping and a flat
    entry that names a tool of another ecosystem. So are a placeholder, free text
    that is no version, a requirement without a version, and one given by address: there is
    nothing in them to compare a version with. A package that is pinned only under markers and
    is also declared without a version is left out too: where the unversioned requirement
    applies, any version is the declared one.
    """
    environment = get_in(project, "runtime", "environment", default={})
    if not isinstance(environment, dict):
        return {}
    declared: list[tuple[str, str]] = []
    for name, version in environment.items():
        if not is_package_pin(name, version):
            continue
        text = str(version).strip()
        if text.upper().startswith("TODO") or text in {"", "None"}:
            continue
        declared.append((pinned_requirement(str(name), text), text))
    packages = environment.get("packages", [])
    if isinstance(packages, list):
        declared.extend((item, "") for item in packages if isinstance(item, str))
    pins: dict[str, dict[str, Any]] = {}
    unversioned: set[str] = set()
    for value, written in declared:
        try:
            requirement = Requirement(value)
        except InvalidRequirement:
            continue
        if requirement.url or not requirement.specifier:
            unversioned.add(canonicalize_name(requirement.name))
            continue
        pin = pins.setdefault(canonicalize_name(requirement.name),
                              {"name": requirement.name, "declared": [], "always": None, "conditional": []})
        if requirement.marker is None:
            pin["declared"].append(written or str(requirement.specifier))
            pin["always"] = requirement.specifier if pin["always"] is None else pin["always"] & requirement.specifier
        else:
            pin["declared"].append(f"{requirement.specifier} ({requirement.marker})")
            pin["conditional"].append(requirement.specifier)
    for key in [key for key, pin in pins.items() if pin["always"] is None and key in unversioned]:
        del pins[key]
    for pin in pins.values():
        pin["declared"] = ", ".join(pin["declared"])
    return pins


def pin_allows(pin: dict[str, Any], version: Any) -> bool:
    """Whether a version is one the pin allows.

    It must be inside every requirement without a marker. A package that has only requirements
    with markers must be inside one of them: which one applied where the pipeline ran is not known.
    """
    if pin["always"] is not None:
        return pin["always"].contains(version, prereleases=True)
    return any(specifier.contains(version, prereleases=True) for specifier in pin["conditional"])


def python_requirements(project: dict[str, Any]) -> list[str]:
    """Translate flat version pins and explicit PEP 508 packages to requirements.

    Python, native GIS tools, the `tools` mapping and flat entries that name a
    tool of another ecosystem remain descriptive metadata. Their installers and
    version schemes are not interchangeable with Python distributions.
    """
    environment = get_in(project, "runtime", "environment", default={})
    if not isinstance(environment, dict):
        raise ProjectError("runtime.environment must be a mapping")
    packages = environment.get("packages", [])
    if not isinstance(packages, list) or not all(isinstance(item, str) for item in packages):
        raise ProjectError("runtime.environment.packages must be a list of Python requirements")
    requirements = list(packages)
    for name, version in environment.items():
        if str(name).strip().casefold() == TOOLS_KEY and not is_tools_mapping(name, version):
            example = "such as tools: {node: '24'}"
            if name != TOOLS_KEY and isinstance(version, (dict, list)):
                raise ProjectError(f"runtime.environment key {name!r}: write it as `tools`, which holds a mapping "
                                   f"of tool name to version, {example}")
            if isinstance(version, list):
                raise ProjectError(f"runtime.environment.tools holds a mapping of tool name to version, {example}, not a list")
            if version is None:
                raise ProjectError(f"runtime.environment.tools is empty: give a mapping of tool name to version, "
                                   f"{example}, or remove the key")
        if not is_package_pin(name, version):
            continue
        version = str(version).strip()
        if version.upper().startswith("TODO") or version in {"", "None"}:
            raise ProjectError(f"runtime.environment.{name} needs a Python package version")
        requirements.append(pinned_requirement(name, version))
    parsed = []
    for value in requirements:
        try:
            parsed.append(Requirement(value))
        except InvalidRequirement as exc:
            raise ProjectError(f"invalid Python requirement in runtime.environment: {value!r}") from exc
    # The canonical project scaffold reads and writes YAML. Keep that support
    # available when moving execution out of the CLI interpreter.
    if parsed and not any(canonicalize_name(req.name) == "pyyaml" for req in parsed):
        parsed.append(Requirement("PyYAML>=6,<7"))
    return sorted({str(req) for req in parsed})


@dataclass
class PythonEnvironment:
    directory: Path
    python: Path
    requirements: list[str]
    commands: list[list[str]]

    def to_dict(self) -> dict[str, Any]:
        return {"path": str(self.directory), "requirements": self.requirements, "commands": self.commands}

    def subprocess_environment(self) -> dict[str, str]:
        environment = dict(os.environ)
        environment["VIRTUAL_ENV"] = str(self.directory)
        environment["PATH"] = str(self.python.parent) + os.pathsep + environment.get("PATH", "")
        return environment


def _current_interpreter_satisfies(requirements: list[str]) -> bool:
    """True when every non-URL requirement is already satisfied in ``sys.executable``.

    Avoids creating a redundant project virtualenv and hitting package indexes
    when the active environment (e.g., a prebuilt container or project venv)
    already provides the declared versions.
    """
    for value in requirements:
        req = Requirement(value)
        if req.url or req.extras:
            return False
        if req.marker is not None and not req.marker.evaluate():
            continue
        try:
            installed = importlib.metadata.version(req.name)
        except importlib.metadata.PackageNotFoundError:
            return False
        if req.specifier and not req.specifier.contains(installed, prereleases=True):
            return False
    return True


def plan_python_environment(project_file: Path, project: dict[str, Any]) -> PythonEnvironment | None:
    implementation = get_in(project, "runtime", "implementation", default={})
    if implementation.get("command") is not None:
        return None
    if Path(implementation.get("pipeline", "")).suffix.lower() != ".py":
        return None
    requirements = python_requirements(project)
    if not requirements:
        return None
    if _current_interpreter_satisfies(requirements):
        return None
    # A changed dependency set or base interpreter gets a fresh environment,
    # rather than leaving obsolete dependencies available to the pipeline.
    identity = json.dumps([sys.executable, sys.version, requirements]).encode()
    key = hashlib.sha256(identity).hexdigest()[:16]
    directory = project_file.parent / ".openmapstack" / "venvs" / key
    python = directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    uv = shutil.which("uv")
    commands = []
    if not python.is_file():
        commands.append(
            [uv, "venv", "--python", sys.executable, str(directory)] if uv
            else [sys.executable, "-m", "venv", str(directory)]
        )
    if uv:
        commands.append([uv, "pip", "install", "--python", str(python), *requirements])
    else:
        # Also repairs an environment originally created by uv without pip.
        commands.append([str(python), "-m", "ensurepip", "--upgrade"])
        commands.append([str(python), "-m", "pip", "install", "--disable-pip-version-check", *requirements])
    return PythonEnvironment(directory, python, requirements, commands)
