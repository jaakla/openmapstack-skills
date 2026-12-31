"""Console entry point for OpenMapStack project operations."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import threading
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import yaml

from pathlib import Path
from typing import Any

from . import __version__
from .environment import declared_tools, plan_python_environment, runtime_warnings
from .project import ProjectError, get_in, load_json, load_project, project_path, resolve_project_file, step_outputs
from . import delivery
from .sampling import Sample, SamplingError, declared_sample, resolve_sample, run_mode, run_record_errors
from .progress import Progress, Terminated
from .validation import ValidationResult, validate_project
from .verify import VerifyResult, verify_project

STATUS_MARKS = {
    "passed": "PASS",
    "warning": "WARN",
    "not_testable": "N/A ",
    "failed": "FAIL",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="openmapstack",
        description="Validate, run, and inspect reproducible OpenMapStack projects.",
    )
    parser.add_argument("--version", action="version", version=f"openmapstack {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_parser = subparsers.add_parser("validate", help="validate a project manifest and its artifacts")
    validate_parser.add_argument("project", nargs="?", default="project.yaml", help="project.yaml or its directory")
    validate_parser.add_argument("--preflight", action="store_true", help="skip generated output, report, and run-record checks")
    validate_parser.add_argument("--strict", action="store_true", help="return failure when warnings or not-testable checks exist")
    validate_parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    validate_parser.add_argument("--output", type=Path, help="also write the JSON result to this path")
    validate_parser.add_argument("--verbose", action="store_true", help="show passed checks in text output")
    validate_parser.set_defaults(handler=_cmd_validate)

    run_parser = subparsers.add_parser("run", help="run the canonical pipeline and validate its artifacts")
    run_parser.add_argument("project", nargs="?", default="project.yaml", help="project.yaml or its directory")
    run_parser.add_argument("--dry-run", action="store_true", help="validate preflight and print the command without executing it")
    run_parser.add_argument("--strict", action="store_true", help="return failure when post-run validation has warnings")
    run_parser.add_argument("--json", action="store_true", help="capture pipeline output and emit machine-readable JSON")
    run_parser.add_argument("--output", type=Path, help="also write the JSON result to this path")
    run_parser.add_argument(
        "--pipeline-arg",
        action="append",
        default=[],
        dest="pipeline_args",
        metavar="ARG",
        help="pass one argument to the pipeline; repeat as needed (use --pipeline-arg=--flag for flags)",
    )
    sample_group = run_parser.add_argument_group(
        "sampled runs",
        "Run the same pipeline over a deliberately smaller slice so a late failure "
        "arrives in minutes. A sampled run proves the pipeline executes; it never "
        "establishes the analysis result and can never become the canonical run.",
    )
    sample_group.add_argument(
        "--sample",
        action="store_true",
        help="sampled run using every sampling parameter's declared `sample:` value",
    )
    sample_group.add_argument(
        "--sample-area",
        metavar="BBOX",
        help="sampled run over this test AOI (binds the role: sample_area parameter)",
    )
    sample_group.add_argument(
        "--sample-rows",
        type=int,
        metavar="N",
        help="sampled run capped at N rows (binds the role: sample_rows parameter)",
    )
    sample_group.add_argument(
        "--sample-fraction",
        type=float,
        metavar="PERCENT",
        help="sampled run over PERCENT of rows (binds the role: sample_fraction parameter)",
    )
    run_parser.set_defaults(handler=_cmd_run)

    verify_parser = subparsers.add_parser(
        "verify",
        help="check produced artifacts without requiring a golden answer",
    )
    verify_parser.add_argument("project", nargs="?", default="project.yaml", help="project.yaml or its directory")
    verify_parser.add_argument(
        "--rerun",
        action="store_true",
        help="also rebuild the project from source in a clean workspace and compare",
    )
    verify_parser.add_argument(
        "--rerun-timeout",
        type=float,
        default=1800.0,
        help="seconds allowed for the clean rerun's canonical entrypoint (default: 1800)",
    )
    verify_parser.add_argument(
        "--metamorphic",
        action="store_true",
        help="also execute every declared validation.metamorphic relation in an isolated variant workspace",
    )
    verify_parser.add_argument(
        "--fast",
        action="store_true",
        help="run only sub-second static pre-checks (manifest, provenance, credits, dashboard DOM hooks); marks runtime/browser checks not_testable",
    )
    verify_parser.add_argument("--strict", action="store_true", help="return failure when warnings or not-testable checks exist")
    verify_parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    verify_parser.add_argument("--output", type=Path, help="also write the JSON result to this path")
    verify_parser.add_argument("--verbose", action="store_true", help="show passed checks in text output")
    progress_group = verify_parser.add_mutually_exclusive_group()
    progress_group.add_argument(
        "--quiet",
        action="store_true",
        help="no progress lines (default with --rerun or --metamorphic: progress on stderr)",
    )
    progress_group.add_argument(
        "--progress-file",
        type=Path,
        metavar="PATH",
        help="write progress lines to PATH instead of stderr, for a caller that blocks and reads it afterwards; "
        "an existing file is replaced only when it is empty or an earlier progress file",
    )
    verify_parser.set_defaults(handler=_cmd_verify)

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="probe host resources and heavy geospatial/QA tools in seconds without installing anything",
    )
    doctor_parser.add_argument("path", nargs="?", default=".", help="directory whose free disk space to report (default: .)")
    doctor_parser.add_argument(
        "--no-browser-probe",
        action="store_true",
        help="check whether playwright is importable without launching headless Chromium",
    )
    doctor_parser.add_argument("--json", action="store_true", help="emit machine-readable openmapstack-doctor/v1 JSON")
    doctor_parser.set_defaults(handler=_cmd_doctor)

    source_parser = subparsers.add_parser(
        "source",
        help="read-only discovery and approval-gated snapshots of a warehouse source",
    )
    source_commands = source_parser.add_subparsers(dest="source_command", required=True)
    discover_parser = source_commands.add_parser("discover", help="list tables/files, geometry columns, SRIDs, and row estimates")
    discover_parser.add_argument("project", help="project.yaml or its directory")
    discover_parser.add_argument("--source", required=True, help="key under sources.* declaring warehouse.backend")
    discover_parser.add_argument("--timeout", type=float, default=60.0, help="statement timeout in seconds (default: 60)")
    discover_parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    discover_parser.set_defaults(handler=_cmd_source_discover)
    snapshot_parser = source_commands.add_parser(
        "snapshot",
        help="plan a query snapshot under data/source/; materialise only with --approve",
    )
    snapshot_parser.add_argument("project", help="project.yaml or its directory")
    snapshot_parser.add_argument("--source", required=True, help="key under sources.* declaring warehouse.backend")
    query_group = snapshot_parser.add_mutually_exclusive_group(required=True)
    query_group.add_argument("--query", help="one read-only SELECT statement")
    query_group.add_argument("--query-file", type=Path, help="file containing one read-only SELECT statement")
    snapshot_parser.add_argument("--destination", required=True, help="project-relative .parquet path under data/source/")
    snapshot_parser.add_argument("--approve", action="store_true", help="actually write the snapshot (default is a dry run)")
    snapshot_parser.add_argument("--write-manifest", action="store_true", help="after a materialised snapshot, record the pin and warehouse metadata in project.yaml (rewrites the file; YAML comments are not preserved)")
    snapshot_parser.add_argument("--timeout", type=float, default=60.0, help="statement timeout in seconds (default: 60)")
    snapshot_parser.add_argument("--max-rows", type=int, default=100_000, help="refuse queries returning more rows (default: 100000)")
    snapshot_parser.add_argument("--max-bytes", type=int, default=256 * 1024 * 1024, help="refuse snapshots larger than this (default: 256 MiB)")
    snapshot_parser.add_argument("--max-scan-bytes", type=int, default=1024 * 1024 * 1024, help="for backends that bill by bytes scanned, refuse a query whose dry run estimates more (default: 1 GiB)")
    snapshot_parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    snapshot_parser.set_defaults(handler=_cmd_source_snapshot)

    checks_parser = subparsers.add_parser("checks", help="list the versioned check catalogue (openmapstack-check-api/v1)")
    checks_parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    checks_parser.set_defaults(handler=_cmd_checks)

    check_parser = subparsers.add_parser("check", help="run one named check against a project workspace")
    check_parser.add_argument("name", help="check name, e.g. geodata.geometry_all_valid")
    check_parser.add_argument("workspace", nargs="?", default=".", help="project directory (default: .)")
    check_parser.add_argument(
        "--arg",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="check argument; VALUE is parsed as JSON when it is valid JSON, else used as a string",
    )
    check_parser.add_argument("--json", action="store_true", help="emit the openmapstack-check-result/v1 record")
    check_parser.set_defaults(handler=_cmd_check)

    api_parser = subparsers.add_parser("api-info", help="report API, schema, and package versions for consumers")
    api_parser.add_argument("--require-api", help="check API the consumer was built for")
    api_parser.add_argument("--min-version", help="oldest package version the consumer was tested against")
    api_parser.add_argument("--require-check", action="append", default=[], help="a check the consumer needs; repeatable")
    api_parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    api_parser.set_defaults(handler=_cmd_api_info)

    snapshot_parser = subparsers.add_parser(
        "skill-snapshot",
        help="create or inspect a legacy skill (v1) or complete collection/subset snapshot (v2)",
    )
    snapshot_mode = snapshot_parser.add_mutually_exclusive_group(required=True)
    snapshot_mode.add_argument("--out", type=Path, help="destination directory (must be empty or absent)")
    snapshot_mode.add_argument("--inspect", type=Path, metavar="DIR", help="re-verify an existing snapshot instead of creating one")
    snapshot_parser.add_argument("--source", type=Path, help="skill root holding SKILL.md (default: nearest ancestor of the current directory)")
    snapshot_parser.add_argument("--format", choices=("v1", "v2"), help="default: v2 for a collection source; v1 for a legacy skill root")
    snapshot_parser.add_argument("--skill", action="append", help="select a skill for v2; repeat for a subset")
    snapshot_parser.add_argument("--json", action="store_true", help="emit the snapshot manifest or inspection as JSON")
    snapshot_parser.set_defaults(handler=_cmd_skill_snapshot)

    inspect_parser = subparsers.add_parser("inspect", help="summarize a project for audit and review")
    inspect_parser.add_argument("project", nargs="?", default="project.yaml", help="project.yaml or its directory")
    inspect_parser.add_argument("--json", action="store_true", help="emit the full summary as JSON")
    inspect_parser.add_argument("--checks", action="store_true", help="include passed validation checks in text output")
    inspect_parser.set_defaults(handler=_cmd_inspect)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except Terminated:
        print("openmapstack: terminated", file=sys.stderr)
        return 143
    except KeyboardInterrupt:
        print("openmapstack: interrupted", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return 0


def _partial_path(path: Path) -> Path:
    """The temporary file ``--output`` is written through, then renamed."""
    return path.with_name(f".{path.name}.partial")


def _write_output(path: Path, payload: dict[str, Any]) -> None:
    """Write the JSON result whole: a reader never sees half a document."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = _partial_path(path)
    partial.write_text(_json(payload) + "\n", encoding="utf-8")
    os.replace(partial, path)


def _cmd_validate(args: argparse.Namespace) -> int:
    result = validate_project(args.project, artifacts=not args.preflight)
    payload = result.to_dict()
    if args.json:
        print(_json(payload))
    else:
        _print_validation(result, verbose=args.verbose)
    if args.output:
        _write_output(args.output, payload)
        if not args.json:
            print(f"Wrote {args.output}")
    return 0 if result.ok(strict=args.strict) else 1


# Every progress line, and so the first line of every progress file, starts so.
PROGRESS_FILE_MARKER = b"openmapstack verify ["
# A progress file holds only progress lines and the writer's dropped-lines notice.
PROGRESS_FILE_LINE = re.compile(rb"openmapstack verify (?:\[|: [0-9]+ progress lines? dropped; )")


def _is_progress_file(existing: Any) -> bool:
    """Whether an open binary file holds only lines that verify's progress writes."""
    if existing.read(len(PROGRESS_FILE_MARKER)) != PROGRESS_FILE_MARKER:
        return False
    existing.seek(0)
    return all(PROGRESS_FILE_LINE.match(line) for line in existing)


def _progress_file_refusal(path: Path, project: str) -> str | None:
    """Why ``--progress-file PATH`` must not be written, or ``None``.

    The file is opened for writing, which truncates a regular file, so it is
    never the manifest, and an existing regular file is replaced only when it
    is empty or an earlier progress file of this command (every line a
    progress line; a ``2>&1`` capture is not one). A dangling link is refused:
    writing would create its target. A pipe, terminal or device such as
    ``/dev/null`` loses nothing when opened for writing and is never read
    here, since reading it could block.
    """
    try:
        manifest = resolve_project_file(project)
    except (OSError, RuntimeError):
        manifest = None
    if manifest is not None and _same_file(path, manifest):
        return f"--progress-file {path} is the project manifest; choose another path"
    if not os.path.lexists(path):
        return None
    not_progress = (f"--progress-file {path} exists and is not a progress file of openmapstack verify; "
                    "it is left unchanged: remove it or choose a new path")
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return not_progress  # a dangling link
    except OSError as exc:
        return f"cannot write --progress-file {path}: {exc}"
    if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
        return None  # a directory fails when opened for writing
    try:
        with path.open("rb") as existing:
            is_progress = _is_progress_file(existing)
    except OSError as exc:
        return f"cannot write --progress-file {path}: {exc}"
    return None if is_progress else not_progress


def _verify_progress(args: argparse.Namespace) -> tuple[Progress, Any]:
    """Progress for this verify: a file, stderr, or silent.

    By default only a plan that runs the pipeline (``--rerun``,
    ``--metamorphic``) reports progress; ``--progress-file`` always does.
    Never stdout, so ``--json`` stays one document. An unusable
    ``--progress-file`` raises ``OSError``; the caller has already refused a
    path that ``_progress_file_refusal`` rejects.
    """
    if args.quiet:
        return Progress(None), None
    if args.progress_file is not None:
        args.progress_file.parent.mkdir(parents=True, exist_ok=True)
        handle = args.progress_file.open("w", encoding="utf-8")
        return Progress(handle), handle
    if args.rerun or args.metamorphic:
        return Progress(sys.stderr), None
    return Progress(None), None


def _same_file(first: Path, second: Path) -> bool:
    return os.path.abspath(first) == os.path.abspath(second) or (
        first.exists() and second.exists() and os.path.samefile(first, second)
    )


def _print_flushed(write: Callable[[], Any]) -> None:
    """Run ``write`` and flush stdout; a reader that closed early ends nothing.

    When the reader of stdout has gone, the rest of stdout goes to the null
    device, so the command still writes ``--output`` and its final progress
    line and keeps its exit code; a failed flush at exit would make it 120.
    """
    try:
        write()
        sys.stdout.flush()
    except BrokenPipeError:
        try:
            fd = sys.stdout.fileno()
        except (AttributeError, OSError, ValueError):
            return
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, fd)
        finally:
            os.close(devnull)


class _TerminateOnSigterm:
    """Turn the first SIGTERM into ``Terminated`` while verify runs.

    SIGTERM is what a tool timeout or ``kill`` sends. Raised in the main
    thread, it takes the same path as Ctrl-C: the pipeline child is killed,
    the rerun workspace is removed and the final progress line is written.
    Only the main thread can install a handler; elsewhere this does nothing.
    """

    def __init__(self) -> None:
        self._previous: Any = None
        self._installed = False
        self._fired = False

    def _handle(self, signum: int, frame: Any) -> None:
        if not self._fired:
            self._fired = True
            raise Terminated()

    def install(self) -> None:
        if hasattr(signal, "SIGTERM") and threading.current_thread() is threading.main_thread():
            self._previous = signal.signal(signal.SIGTERM, self._handle)
            self._installed = True

    def restore(self) -> None:
        if self._installed:
            signal.signal(signal.SIGTERM, self._previous)
            self._installed = False


def _cmd_verify(args: argparse.Namespace) -> int:
    if args.fast and (args.rerun or args.metamorphic):
        print("openmapstack verify: --fast cannot be combined with --rerun or --metamorphic", file=sys.stderr)
        return 2
    if args.progress_file is not None and args.output is not None and _same_file(args.progress_file, args.output):
        print("openmapstack verify: --progress-file and --output must be different files", file=sys.stderr)
        return 2
    if (args.progress_file is not None and args.output is not None
            and _same_file(args.progress_file, _partial_path(args.output))):
        # The progress handle would follow that file into --output when it is renamed.
        print(f"openmapstack verify: --progress-file {args.progress_file} is the temporary file "
              "--output is written through; choose another path", file=sys.stderr)
        return 2
    if args.progress_file is not None:
        refusal = _progress_file_refusal(args.progress_file, args.project)
        if refusal is not None:
            print(f"openmapstack verify: {refusal}", file=sys.stderr)
            return 2
    try:
        progress, handle = _verify_progress(args)
    except OSError as exc:
        print(f"openmapstack verify: cannot write --progress-file {args.progress_file}: {exc}", file=sys.stderr)
        return 2
    sigterm = _TerminateOnSigterm()
    try:
        sigterm.install()
        progress.start()
        plan = ", ".join(
            name for name, on in (("rerun", args.rerun), ("metamorphic", args.metamorphic), ("fast", args.fast)) if on
        )
        progress.phase("starting", f"{args.project}" + (f" ({plan})" if plan else ""))
        try:
            result = verify_project(
                args.project,
                rerun=args.rerun,
                rerun_timeout_s=args.rerun_timeout,
                metamorphic=args.metamorphic,
                fast=args.fast,
                progress=progress,
            )
        except ProjectError as exc:
            print(f"openmapstack: {exc}", file=sys.stderr)
            progress.finish("error", exit_code=2, detail=str(exc))
            return 2
        except Terminated:
            progress.finish("terminated", exit_code=143, detail="SIGTERM")
            raise
        except KeyboardInterrupt:
            progress.finish("interrupted", exit_code=130)
            raise
        payload = result.to_dict()
        code = 0 if result.ok(strict=args.strict) else 1
        # With 2>&1 stdout and progress share one stream, and no progress
        # line may cut the report: the heartbeat stops and every queued line
        # is written first, and each print is flushed before the final line.
        progress.stop()
        progress.flush()
        _print_flushed(lambda: print(_json(payload)) if args.json
                       else _print_verify(result, verbose=args.verbose, fast=args.fast))
        if args.output:
            _write_output(args.output, payload)
            if not args.json:
                _print_flushed(lambda: print(f"Wrote {args.output}"))
        progress.finish(result.status + (" (strict)" if args.strict else ""), exit_code=code)
        return code
    finally:
        sigterm.restore()
        # A writer still stuck on an unread stream keeps its handle open
        # until exit rather than writing into a reused descriptor.
        if progress.close() and handle is not None:
            handle.close()


def _cmd_doctor(args: argparse.Namespace) -> int:
    from .doctor import run_doctor

    report = run_doctor(probe_browser=not args.no_browser_probe, path=args.path)
    if args.json:
        print(_json(report))
        return 0
    host = report["host"]
    print(
        f"openmapstack doctor ({report['package_version']}, {report['duration_ms']:.0f} ms): "
        f"{host.get('cpu_count') or '?'} CPU, {host.get('memory_gb') or '?'} GiB RAM, "
        f"{host.get('disk_free_gb') or '?'} GiB free, Python {host.get('python_version')}"
    )
    for name, info in report["tools"].items():
        mark = {"available": "OK  ", "unavailable": "MISS", "broken": "FAIL"}.get(info["status"], info["status"].upper())
        print(f"  {mark} {name:20s} ({info['duration_ms']:6.0f} ms)  {info['detail']}")
    print("Recommendations:")
    for key, value in report["recommendations"].items():
        print(f"  - {key}: {value}")
    return 0


def _print_verify(result: VerifyResult, *, verbose: bool, fast: bool = False, stream: Any = None) -> None:
    out = stream or sys.stdout
    for run in result.checks:
        if run.result.status == "passed" and not verbose:
            continue
        mark = STATUS_MARKS.get(run.result.status, run.result.status.upper())
        target = run.args.get("path")
        label = f"{run.name} [{target}]" if target else run.name
        print(f"{mark} {label}: {run.result.detail}", file=out)
    counts = result.counts
    coverage = result.coverage
    print(
        f"{result.status.upper()}: {result.project_file} "
        f"({counts['passed']} passed, {counts['warning']} warnings, "
        f"{counts['not_testable']} not testable, {counts['failed']} failed; "
        f"{coverage['executed']}/{coverage['applicable']} applicable checks executed)",
        file=out,
    )
    summary = result.summary()
    print(f"  WHY   {summary['reason']}", file=out)
    for item in summary["not_testable"]:
        if item["cause"] != "skipped_fast":
            print(f"  N/A   {item['check']}: {item['explanation']}", file=out)
    coordinate_order = summary.get("coordinate_order")
    if coordinate_order:
        print(f"  AXIS  {coordinate_order['static_check']} is {coordinate_order['static_status']}; "
              f"{coordinate_order['statement']}", file=out)
    if fast:
        print(
            "  NOTE  --fast runs static pre-checks only; run full `openmapstack verify` "
            "(and `--rerun`) before delivery.",
            file=out,
        )
    elif any(item["cause"] == "not_run_here" for item in summary["not_testable"]):
        print(
            "  NOTE  some checks could not run here; install openmapstack[geo] "
            "for geodata checks, openmapstack[visual] plus `python -m playwright install chromium` "
            "for browser checks, QGIS for the .qgz checks",
            file=out,
        )


def _tool_list(tools: dict[str, str]) -> str:
    return ", ".join(f"{_shown(name)} {_shown(version)}" for name, version in tools.items())


def _with_tools(payload: dict[str, Any], tools: dict[str, str]) -> dict[str, Any]:
    """Every run result names the declared tools that run shows and never installs."""
    if tools:
        payload["tools"] = tools
    return payload


def _emit_run(args: argparse.Namespace, payload: dict[str, Any]) -> None:
    """Print the run result with --json, and write it with --output (as verify does)."""
    if args.json:
        print(_json(payload))
    output = getattr(args, "output", None)
    if output:
        _write_output(output, payload)
        if not args.json:
            print(f"Wrote {output}")


def _cmd_run(args: argparse.Namespace) -> int:
    preflight = validate_project(args.project, artifacts=False)
    if not preflight.ok():
        _emit_run(args, {"schema": "openmapstack-run-result/v1", "status": "failed", "phase": "preflight", "validation": preflight.to_dict()})
        if not args.json:
            print("Preflight validation failed.", file=sys.stderr)
            _print_validation(preflight, verbose=False, stream=sys.stderr)
        return 1

    try:
        project_file, project = load_project(args.project)
        sample = _requested_sample(args, project)
        command = _pipeline_command(project_file, project, args.pipeline_args)
        python_environment = plan_python_environment(project_file, project)
        if python_environment is not None:
            command[0] = str(python_environment.python)
        if sample is not None:
            command = command + sample.argv
    except (ProjectError, SamplingError) as exc:
        if not args.json:
            print(f"openmapstack run: {_shown(exc)}", file=sys.stderr)
        _emit_run(args, {"schema": "openmapstack-run-result/v1", "status": "failed", "phase": "preflight", "error": str(exc)})
        return 2

    mode = "sampled" if sample is not None else "canonical"
    warnings = runtime_warnings(project)
    tools = declared_tools(project)
    if not args.json:
        for warning in warnings:
            print(f"WARN  {_shown(warning['code'])}: {_shown(warning['message'])}", file=sys.stderr)
    display_command = shlex.join(command)
    if args.dry_run:
        payload = {
            "schema": "openmapstack-run-result/v1",
            "status": preflight.status,
            "phase": "dry_run",
            "mode": mode,
            "project_file": str(project_file),
            "cwd": str(project_file.parent),
            "command": command,
            "validation": preflight.to_dict(),
            "warnings": warnings,
        }
        if sample is not None:
            payload["sample"] = sample.to_dict()
        if python_environment is not None:
            payload["environment"] = python_environment.to_dict()
        if not args.json:
            print(f"Preflight: {preflight.status}")
            if python_environment is not None:
                for setup_command in python_environment.commands:
                    print(f"Would prepare environment: {shlex.join(setup_command)}")
            if tools:
                print(f"Tools (recorded, not installed or verified): {_tool_list(tools)}")
            print(f"Would run ({mode}): {display_command}")
        _emit_run(args, _with_tools(payload, tools))
        return 0

    if python_environment is not None:
        if not args.json:
            print(f"Preparing Python environment: {python_environment.directory}", flush=True)
        for setup_command in python_environment.commands:
            try:
                setup = subprocess.run(
                    setup_command, cwd=project_file.parent, check=False,
                    text=True, capture_output=True,
                )
            except OSError as exc:
                setup = subprocess.CompletedProcess(setup_command, 1, "", str(exc))
            if setup.returncode:
                payload = {
                    "schema": "openmapstack-run-result/v1", "status": "failed",
                    "phase": "environment", "command": setup_command,
                    "returncode": setup.returncode, "stdout": setup.stdout, "stderr": setup.stderr,
                    "environment": python_environment.to_dict(),
                    "warnings": warnings,
                }
                if not args.json:
                    print("Python dependency setup failed; pipeline was not started.", file=sys.stderr)
                    print(setup.stdout + setup.stderr, file=sys.stderr)
                _emit_run(args, _with_tools(payload, tools))
                return 1

    environment = python_environment.subprocess_environment() if python_environment is not None else None
    if sample is not None:
        environment = environment if environment is not None else dict(os.environ)
        environment.update(sample.environment)
        environment["OPENMAPSTACK_RUN_MODE"] = "sampled"

    # A sampled run may overwrite the declared outputs or rewrite the canonical
    # run record in place. Fingerprint both first, so either is reported here
    # rather than surfacing later as an unexplained hash mismatch -- or, worse,
    # not at all.
    baseline = _SampledRunBaseline.capture(project_file.parent, project) if sample is not None else None

    if not args.json:
        print(f"Preflight: {preflight.status}")
        if tools:
            print(f"Tools (recorded, not installed or verified): {_tool_list(tools)}")
        print(f"Running ({mode}): {display_command}")
    try:
        completed = subprocess.run(
            command,
            cwd=project_file.parent,
            check=False,
            text=True,
            capture_output=args.json,
            env=environment,
        )
    except OSError as exc:
        if not args.json:
            print(f"openmapstack run: could not start pipeline: {exc}", file=sys.stderr)
        _emit_run(args, _with_tools({"schema": "openmapstack-run-result/v1", "status": "failed", "phase": "execute", "command": command, "error": str(exc), "warnings": warnings}, tools))
        return 2


    if completed.returncode != 0:
        payload = {
            "schema": "openmapstack-run-result/v1",
            "status": "failed",
            "phase": "execute",
            "mode": mode,
            "project_file": str(project_file),
            "command": command,
            "returncode": completed.returncode,
            "warnings": warnings,
        }
        if args.json:
            payload["stdout"] = completed.stdout
            payload["stderr"] = completed.stderr
        else:
            print(f"Pipeline failed with exit code {completed.returncode}.", file=sys.stderr)
        _emit_run(args, _with_tools(payload, tools))
        return 1

    if sample is not None:
        assert baseline is not None
        return _report_sampled_run(args, project_file, command, completed, sample, baseline, preflight, warnings, tools)

    validation = validate_project(project_file, artifacts=True)
    payload = {
        "schema": "openmapstack-run-result/v1",
        "status": validation.status,
        "phase": "complete",
        "mode": mode,
        "project_file": str(project_file),
        "command": command,
        "returncode": completed.returncode,
        "validation": validation.to_dict(),
        "warnings": warnings,
    }
    _with_tools(payload, tools)
    if args.json:
        payload["stdout"] = completed.stdout
        payload["stderr"] = completed.stderr
    else:
        _print_validation(validation, verbose=False)
    _emit_run(args, payload)
    return 0 if validation.ok(strict=args.strict) else 1


def _requested_sample(args: argparse.Namespace, project: dict[str, Any]) -> Sample | None:
    """The sampled run the command line asked for, or ``None`` for a canonical run."""
    explicit: dict[str, Any] = {}
    for role, value in (
        ("sample_area", args.sample_area),
        ("sample_rows", args.sample_rows),
        ("sample_fraction", args.sample_fraction),
    ):
        if value is not None:
            explicit[role] = value
    if not explicit and not args.sample:
        return None
    requested: dict[str, Any] = dict(declared_sample(project)) if args.sample else {}
    requested.update(explicit)
    if not requested:
        raise SamplingError(
            "--sample needs a runtime.implementation.parameters entry with a sampling "
            "role and a `sample:` value, or an explicit --sample-area/--sample-rows/"
            "--sample-fraction"
        )
    return resolve_sample(project, requested)


def _declared_output_digests(root: Path, project: dict[str, Any]) -> dict[str, str]:
    """SHA-256 of every declared output that exists right now."""
    from .integrity import declared_output_paths, sha256_file

    digests: dict[str, str] = {}
    for relative in declared_output_paths(project):
        target = root / relative
        if target.is_file():
            digests[relative] = sha256_file(target)
    return digests


def _canonical_record_path(project: dict[str, Any], latest_id: Any) -> str | None:
    """Where ``runs.latest``'s record lives: declared if stated, else by convention."""
    declared = get_in(project, "runs", "latest", "record", "path")
    if isinstance(declared, str) and declared:
        return declared
    return f"runs/{latest_id}.json" if latest_id else None


def _run_record_digests(root: Path, *also: str | None) -> dict[str, str]:
    """SHA-256 of the run records present right now, keyed by relative path.

    ``also`` names records to include even when they sit outside ``runs/``, so
    a manifest pointing ``runs.latest.record.path`` elsewhere is fingerprinted
    too.
    """
    from .integrity import sha256_file

    runs_dir = root / "runs"
    paths = sorted(runs_dir.glob("*.json")) if runs_dir.is_dir() else []
    digests = {path.relative_to(root).as_posix(): sha256_file(path) for path in paths}
    for relative in also:
        if relative and relative not in digests and (root / relative).is_file():
            digests[relative] = sha256_file(root / relative)
    return digests


@dataclass(frozen=True)
class _SampledRunBaseline:
    """What a sampled run must leave alone, fingerprinted before it starts.

    Comparing ``runs.latest.id`` across the run is not enough on its own: a
    pipeline can rewrite the record that id already points at, leaving the
    manifest untouched while ``runs.latest`` comes to resolve to sampled
    evidence. So the record's bytes are part of the baseline, not just its name.
    """

    latest_id: Any
    canonical_record: str | None
    outputs: dict[str, str]
    records: dict[str, str]

    @classmethod
    def capture(cls, root: Path, project: dict[str, Any]) -> "_SampledRunBaseline":
        latest_id = get_in(project, "runs", "latest", "id")
        canonical_record = _canonical_record_path(project, latest_id)
        return cls(
            latest_id=latest_id,
            canonical_record=canonical_record,
            outputs=_declared_output_digests(root, project),
            records=_run_record_digests(root, canonical_record),
        )


def _report_sampled_run(
    args: argparse.Namespace,
    project_file: Path,
    command: list[str],
    completed: subprocess.CompletedProcess,
    sample: Sample,
    baseline: _SampledRunBaseline,
    preflight: ValidationResult,
    warnings: list[dict[str, str]],
    tools: dict[str, str] | None = None,
) -> int:
    """Report a sampled run, refusing to let it stand in for the canonical one.

    The artifacts now describe a slice, so re-auditing them as the finished
    analysis would be asking the wrong question -- the reported validation is
    the pre-run one, which is the last point at which the tree described the
    canonical project. What a sampled run is graded on instead is narrow: the
    pipeline must not have promoted itself into ``runs.latest`` by any route,
    it must have left evidence that it sampled at all, and any record it wrote
    must state what it realized.
    """
    root = project_file.parent
    validation = preflight
    status = "passed"
    problems: list[str] = []

    try:
        _, after = load_project(project_file)
    except ProjectError as exc:
        after = {}
        problems.append(f"project.yaml is unreadable after the sampled run: {exc}")
    latest_after = get_in(after, "runs", "latest", "id") if after else None
    if after and latest_after != baseline.latest_id:
        problems.append(
            f"the sampled run moved runs.latest from {baseline.latest_id!r} to {latest_after!r}; "
            f"a sampled run cannot become the canonical run of record"
        )

    # Moving runs.latest is the loud promotion. The quiet one is rewriting the
    # record that id already names: the manifest never changes, so comparing
    # ids alone reports success while runs.latest now resolves to sampled
    # evidence. Compare the record's bytes, and treat deleting it as the same
    # offence -- it destroys the canonical run of record either way.
    canonical_after = _canonical_record_path(after, latest_after) if after else None
    records_after = _run_record_digests(root, baseline.canonical_record, canonical_after)
    canonical_record = baseline.canonical_record
    if canonical_after:
        try:
            record = load_json(root / canonical_after) if (root / canonical_after).is_file() else None
        except ProjectError:
            record = None
        if isinstance(record, dict) and run_mode(record) == "sampled":
            problems.append(
                f"runs.latest now resolves to sampled run record {canonical_after}; "
                f"the canonical run of record cannot be a sampled one"
            )
    if canonical_record and canonical_record in baseline.records:
        if canonical_record not in records_after:
            problems.append(
                f"the sampled run deleted the canonical run record {canonical_record}; "
                f"a sampled run cannot replace the canonical run of record"
            )
        elif records_after[canonical_record] != baseline.records[canonical_record]:
            problems.append(
                f"the sampled run rewrote the canonical run record {canonical_record} in place; "
                f"runs.latest must keep resolving to the record the canonical run wrote"
            )

    # Any run record the pipeline just wrote must declare its realized sample;
    # reuse the shipped check so the CLI and the check API cannot drift. At
    # least one of them must declare `mode: sampled`, because a pipeline that
    # ignored the sampling arguments leaves nothing behind that says this run
    # sampled anything -- and an unmarked run is a canonical-looking one.
    sampled_evidence: list[str] = []
    for record_path in sorted((root / "runs").glob("*.json")) if (root / "runs").is_dir() else []:
        relative = record_path.relative_to(root).as_posix()
        try:
            record = load_json(record_path)
        except ProjectError:
            continue
        if not isinstance(record, dict):
            continue
        problems.extend(f"{relative}: {problem}" for problem in run_record_errors(record))
        written = baseline.records.get(relative) != records_after.get(relative)
        if written and run_mode(record) == "sampled":
            sampled_evidence.append(relative)
    if not sampled_evidence:
        problems.append(
            "the sampled run wrote no run record declaring `mode: sampled`; without one "
            "nothing records that this run sampled, or what it realized"
        )

    # Iterate the baseline, not the tree afterwards: an output the sampled run
    # deleted is as destructive to the canonical result as one it rewrote, and
    # only the baseline still knows it was there.
    outputs_after = _declared_output_digests(root, after or {})
    overwritten = sorted(
        path for path, digest in baseline.outputs.items() if outputs_after.get(path) != digest
    )
    if problems:
        status = "failed"

    payload = {
        "schema": "openmapstack-run-result/v1",
        "status": status,
        "phase": "complete",
        "mode": "sampled",
        "project_file": str(project_file),
        "command": command,
        "returncode": completed.returncode,
        "sample": sample.to_dict(),
        "canonical_outputs_overwritten": overwritten,
        "promotion_problems": problems,
        "validation": validation.to_dict(),
        "validation_phase": "preflight",
        "warnings": warnings,
    }
    _with_tools(payload, tools or {})
    if args.json:
        payload["stdout"] = completed.stdout
        payload["stderr"] = completed.stderr
    _emit_run(args, payload)
    if not args.json:
        for problem in problems:
            print(f"FAIL runs.sample_isolation: {problem}", file=sys.stderr)
        if not problems:
            print(
                "Sampled run complete. It proves the pipeline executes; it does not "
                "establish the analysis result."
            )
        if overwritten:
            print(
                "WARN  the sampled run overwrote or removed declared canonical outputs: "
                f"{', '.join(overwritten)}. Re-run without --sample before validating.",
                file=sys.stderr,
            )
    if problems:
        return 1
    return 1 if (overwritten and args.strict) else 0


def _cmd_skill_snapshot(args: argparse.Namespace) -> int:
    from .snapshot import SnapshotError, create_skill_snapshot, find_skill_root, inspect_skill_snapshot
    from .collection import create_collection_snapshot, find_collection_root

    try:
        if args.inspect is not None:
            report = inspect_skill_snapshot(args.inspect)
            if args.json:
                print(_json(report))
            else:
                state = "intact" if report["intact"] else "TAMPERED"
                print(f"{state}: {report['snapshot']} ({report['file_count']} files, {report['content_sha256']})")
                for problem in report["problems"]:
                    print(f"  {problem}")
            return 0 if report["intact"] else 1
        source = args.source or find_collection_root() or find_skill_root()
        if source is None:
            raise SnapshotError("no skill root found; pass --source DIR holding SKILL.md, references/, and templates/")
        version = args.format or ("v2" if args.skill or (source / "collection.json").is_file() else "v1")
        if version == "v1" and args.skill:
            raise SnapshotError("--skill requires snapshot v2")
        manifest = create_collection_snapshot(source, args.out, selected=args.skill) if version == "v2" else create_skill_snapshot(source, args.out)
    except SnapshotError as exc:
        if args.json:
            print(_json({"schema": "openmapstack-skill-snapshot-error/v1", "error": str(exc)}))
        else:
            print(f"openmapstack skill-snapshot: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(_json(manifest))
    else:
        print(f"Wrote {args.out} ({manifest['file_count']} files, {manifest['content_sha256']})")
    return 0


def _cmd_checks(args: argparse.Namespace) -> int:
    from .api import CHECK_API_VERSION, list_checks

    descriptors = list_checks()
    if args.json:
        print(_json({"schema": "openmapstack-check-catalogue/v1", "api_version": CHECK_API_VERSION,
                     "package_version": __version__, "checks": [d.to_dict() for d in descriptors]}))
        return 0
    print(f"{CHECK_API_VERSION} ({len(descriptors)} checks, openmapstack {__version__})")
    for descriptor in descriptors:
        required = [p.name for p in descriptor.parameters if p.required]
        optional = [p.name for p in descriptor.parameters if not p.required]
        oracle = "" if descriptor.oracle_free else "  [known-answer]"
        print(f"  {descriptor.name:48s} {descriptor.dimension}{oracle}")
        if required or optional:
            print(f"      args: required={required} optional={optional}")
    return 0


def _parse_check_args(pairs: Sequence[str]) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    for pair in pairs:
        key, separator, value = pair.partition("=")
        if not separator or not key.strip():
            raise ValueError(f"--arg expects KEY=VALUE, got {pair!r}")
        try:
            parsed[key.strip()] = json.loads(value)
        except json.JSONDecodeError:
            parsed[key.strip()] = value
    return parsed


def _cmd_check(args: argparse.Namespace) -> int:
    from .api import CheckAPIError, run_check

    try:
        record = run_check(args.name, args.workspace, _parse_check_args(args.arg))
    except (CheckAPIError, ValueError) as exc:
        if args.json:
            print(_json({"schema": "openmapstack-check-result/v1", "status": "not_testable", "code": "consumer_error", "error": str(exc)}))
        else:
            print(f"openmapstack check: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(_json(record))
    else:
        mark = STATUS_MARKS.get(record["status"], record["status"].upper())
        code = f" [{record['code']}]" if record.get("code") else ""
        print(f"{mark} {record['check']}{code}: {record['detail']}")
    return 0 if record["status"] != "failed" else 1


def _cmd_api_info(args: argparse.Namespace) -> int:
    from .api import CHECK_API_VERSION, CheckAPIError, api_info, negotiate

    info = api_info()
    negotiation = None
    if args.require_api or args.min_version or args.require_check:
        try:
            negotiation = negotiate(
                required_api=args.require_api or CHECK_API_VERSION,
                min_package_version=args.min_version,
                required_checks=list(args.require_check),
            )
        except CheckAPIError as exc:
            print(f"openmapstack api-info: {exc}", file=sys.stderr)
            return 2
        info["negotiation"] = negotiation
    if args.json:
        print(_json(info))
    else:
        print(f"openmapstack {info['package_version']}: {info['check_api_version']}, {info['checks']} checks "
              f"({info['oracle_free_checks']} oracle-free), project schema {info['project_schema']}")
        if negotiation is not None:
            print("compatible" if negotiation["compatible"] else "INCOMPATIBLE: " + "; ".join(negotiation["problems"]))
    if negotiation is not None and not negotiation["compatible"]:
        return 1
    return 0


def _cmd_source_discover(args: argparse.Namespace) -> int:
    from .connectors import ConnectorError, ConnectorLimits, discover_source

    try:
        project_file, project = load_project(args.project)
        discovery = discover_source(
            project, args.source, project_root=project_file.parent, limits=ConnectorLimits(timeout_s=args.timeout)
        )
    except (ProjectError, ConnectorError) as exc:
        return _source_error(exc, args.json)
    payload = discovery.to_dict()
    if args.json:
        print(_json(payload))
        return 0
    print(f"{discovery.backend} source {args.source!r}: {len(discovery.tables)} table(s)/file(s); read-only session: {discovery.read_only}")
    for table in discovery.tables:
        location = _shown(f"{table.schema}.{table.name}" if table.schema else table.name)
        srid = f"EPSG:{table.srid}" if table.srid else "srid unknown"
        rows = f"~{table.row_estimate} rows" if table.row_estimate is not None else "rows unknown"
        print(f"  {location} [{table.kind}] geometry={_shown(table.geometry_column or '-')} {srid} {rows}")
    for note in discovery.notes:
        print(f"  NOTE  {_shown(note)}")
    return 0


def _cmd_source_snapshot(args: argparse.Namespace) -> int:
    from .connectors import ConnectorError, ConnectorLimits, apply_snapshot_to_manifest, snapshot_source

    query = args.query
    if args.query_file is not None:
        try:
            query = args.query_file.read_text(encoding="utf-8")
        except OSError as exc:
            return _source_error(exc, args.json)
    try:
        project_file, project = load_project(args.project)
        record = snapshot_source(
            project,
            args.source,
            query,
            args.destination,
            project_root=project_file.parent,
            approve=args.approve,
            limits=ConnectorLimits(
                timeout_s=args.timeout,
                max_rows=args.max_rows,
                max_bytes=args.max_bytes,
                max_scan_bytes=args.max_scan_bytes,
            ),
        )
        if args.write_manifest and record.get("materialized"):
            updated = apply_snapshot_to_manifest(project, args.source, record)
            project_file.write_text(yaml.safe_dump(updated, sort_keys=False, allow_unicode=True), encoding="utf-8")
            record["manifest_written"] = str(project_file)
    except (ProjectError, ConnectorError) as exc:
        return _source_error(exc, args.json)
    if args.json:
        print(_json(record))
        return 0
    plan = record["plan"]
    print(f"{record['backend']} source {args.source!r}: query {plan['query_sha256']} returns {plan['row_count']} row(s), {len(plan['columns'])} column(s)")
    if plan.get("scan_bytes") is not None:
        print(f"  backend dry run estimates {plan['scan_bytes']} scanned byte(s), within --max-scan-bytes")
    elif plan.get("scan_estimated") is False:
        print(
            "  WARNING  the backend gave no dry-run byte estimate, so --max-scan-bytes could not be "
            "checked before execution; the executed job's billing cap is what bounds the cost"
        )
    if not record["materialized"]:
        print(f"DRY RUN: nothing written to {args.destination}; re-run with --approve to materialise")
        return 0
    print(f"Wrote {args.destination} ({record['rows']} rows, {record['bytes']} bytes, {record['sha256']})")
    if record.get("manifest_written"):
        print(f"Updated {record['manifest_written']}")
    else:
        print("Add to project.yaml under sources.%s:" % args.source)
        print(yaml.safe_dump({"pin": record["pin"], "warehouse": record["warehouse"]}, sort_keys=False).rstrip())
    return 0


def _source_error(exc: Exception, as_json: bool) -> int:
    code = getattr(exc, "code", type(exc).__name__)
    if as_json:
        print(_json({"schema": "openmapstack-source-error/v1", "status": "failed", "code": code, "error": str(exc)}))
    else:
        print(f"openmapstack source: {_shown(exc)} [{code}]", file=sys.stderr)
    return 2


def _cmd_inspect(args: argparse.Namespace) -> int:
    try:
        project_file, project = load_project(args.project)
    except ProjectError as exc:
        if args.json:
            print(_json({"schema": "openmapstack-inspection/v1", "status": "failed", "error": str(exc)}))
        else:
            print(f"openmapstack inspect: {exc}", file=sys.stderr)
        return 2

    validation = validate_project(project_file, artifacts=True)
    summary = _inspection(project_file, project, validation)
    if args.json:
        print(_json(summary))
    else:
        _print_inspection(summary, validation, show_checks=args.checks)
    return 0


def _pipeline_command(project_file: Path, project: dict[str, Any], pipeline_args: Sequence[str]) -> list[str]:
    implementation = get_in(project, "runtime", "implementation")
    if not isinstance(implementation, dict):
        raise ProjectError("runtime.implementation is missing")
    declared_command = implementation.get("command")
    if declared_command is not None:
        if isinstance(declared_command, str):
            command = shlex.split(declared_command)
        elif isinstance(declared_command, list) and all(isinstance(item, str) and item for item in declared_command):
            command = list(declared_command)
        else:
            raise ProjectError("runtime.implementation.command must be a string or list of strings")
        if not command:
            raise ProjectError("runtime.implementation.command is empty")
    else:
        pipeline = implementation.get("pipeline")
        target = project_path(project_file.parent, pipeline)
        if target is None:
            raise ProjectError("runtime.implementation.pipeline must be a safe project-relative path")
        if not target.is_file():
            raise ProjectError(f"pipeline does not exist: {pipeline}")
        relative = str(target.relative_to(project_file.parent))
        if target.suffix.lower() == ".py":
            command = [sys.executable, relative]
        elif target.stat().st_mode & 0o111:
            command = [relative if relative.startswith("./") else f"./{relative}"]
        else:
            raise ProjectError("non-Python pipelines need an executable file or runtime.implementation.command")
    return command + list(pipeline_args)


def _inspection(project_file: Path, project: dict[str, Any], validation: ValidationResult) -> dict[str, Any]:
    root = project_file.parent
    metadata = project.get("project") or {}
    sources = project.get("sources") or {}
    overrides = project.get("overrides") or []
    steps = get_in(project, "processing", "steps", default=[]) or []
    outputs = project.get("outputs") or {}
    source_items = []
    for key, source in sources.items() if isinstance(sources, dict) else []:
        source = source if isinstance(source, dict) else {}
        source_items.append(
            {
                "key": key,
                "provider": source.get("provider"),
                "dataset": source.get("dataset"),
                "retrieved_at": get_in(source, "access", "retrieved_at") or get_in(source, "access", "downloaded_at"),
                "version": get_in(source, "version", "identifier") or get_in(source, "version", "published_at"),
                "license": get_in(source, "license", "name"),
                "source_url": source.get("source_url"),
            }
        )
    override_items = []
    for override in overrides if isinstance(overrides, list) else []:
        if isinstance(override, dict):
            override_items.append(
                {
                    "id": override.get("id"),
                    "action": override.get("action"),
                    "created_by": override.get("created_by"),
                    "geometry_file": get_in(override, "geometry_file", "path"),
                }
            )
    step_items = []
    for index, step in enumerate(steps if isinstance(steps, list) else []):
        if isinstance(step, dict):
            step_items.append(
                {
                    "order": index + 1,
                    "id": step.get("id"),
                    "operation": step.get("operation"),
                    "outputs": step_outputs(step),
                }
            )
    output_items = []
    for key, output in outputs.items() if isinstance(outputs, dict) else []:
        output = output if isinstance(output, dict) else {}
        target = project_path(root, output.get("path"))
        output_items.append(
            {
                "key": key,
                "path": output.get("path"),
                "format": output.get("format"),
                "generated_by": output.get("generated_by"),
                "exists": bool(target and target.exists()),
            }
        )
    warnings = project.get("warnings") if isinstance(project.get("warnings"), list) else []
    return {
        "schema": "openmapstack-inspection/v1",
        "project_file": str(project_file),
        "project": {
            "schema": project.get("schema"),
            "id": metadata.get("id"),
            "title": metadata.get("title"),
            "question": metadata.get("question"),
            "status": metadata.get("status"),
            "updated_at": metadata.get("updated_at"),
        },
        "crs": {
            "analysis": get_in(project, "processing", "analysis_crs"),
            "storage": get_in(project, "processing", "storage_crs"),
        },
        "sources": source_items,
        "overrides": override_items,
        "steps": step_items,
        "outputs": output_items,
        "delivery": delivery.inspection(project),
        "integrations": project.get("integrations"),
        "warnings": warnings,
        "latest_run": get_in(project, "runs", "latest"),
        "validation": validation.to_dict(),
    }


def _print_validation(result: ValidationResult, *, verbose: bool, stream: Any = None) -> None:
    stream = stream or sys.stdout
    for check in result.checks:
        if not verbose and check.status == "passed":
            continue
        location = f" [{check.path}]" if check.path else ""
        print(f"{STATUS_MARKS.get(check.status, check.status.upper()):4s} {check.id}{location}: {check.message}", file=stream)
    counts = result.counts
    print(
        f"{result.status.upper()}: {result.project_file} "
        f"({counts['passed']} passed, {counts['warning']} warnings, "
        f"{counts['not_testable']} not testable, {counts['failed']} failed)",
        file=stream,
    )


def _print_inspection(summary: dict[str, Any], validation: ValidationResult, *, show_checks: bool) -> None:
    project = summary["project"]
    print(f"{project.get('title') or '(untitled project)'}")
    print(f"  id: {project.get('id')}  schema: {project.get('schema')}  declared status: {project.get('status')}")
    print(f"  manifest: {summary['project_file']}")
    print(f"  CRS: analysis={summary['crs']['analysis']}  storage={summary['crs']['storage']}")
    print(f"  sources: {len(summary['sources'])}  overrides: {len(summary['overrides'])}  steps: {len(summary['steps'])}  outputs: {len(summary['outputs'])}")
    selection = summary["delivery"]
    print(f"  delivery: {selection['mode']} " + ", ".join(
        f"{target.get('id')} ({target.get('kind')})" for target in selection["targets"]))
    for source in summary["sources"]:
        print(f"    source {_shown(source['key'])}: {_shown(source.get('provider'))} / "
              f"{_shown(source.get('dataset'))} ({_shown(source.get('version'))})")
    for override in summary["overrides"]:
        print(f"    override {override.get('id')}: {override.get('action')} by {override.get('created_by')}")
    missing_outputs = [item["path"] for item in summary["outputs"] if not item["exists"]]
    if missing_outputs:
        print(f"  missing outputs: {', '.join(str(item) for item in missing_outputs)}")
    latest = summary.get("latest_run") or {}
    print(f"  latest run: {latest.get('id')} ({latest.get('status')})")
    _print_validation(validation, verbose=show_checks)


# Characters that move or reorder what a terminal shows: control characters, the line and
# paragraph separators, and the bidirectional embedding, override and isolate controls.
_HIDDEN_LAYOUT = {"\u2028", "\u2029", *map(chr, range(0x202A, 0x202F)), *map(chr, range(0x2066, 0x206A))}


def _shown(value: object) -> str:
    """Manifest or source text for a terminal line: control characters are escaped, the rest kept.

    Names, notes, provider fields and runtime versions come from files the CLI reads. A newline,
    a terminal escape or a bidirectional override in one must not start a line of its own, or
    reorder one, that reads like our output. Joiners and no-break spaces stay, so emoji and
    words in any script stay readable.
    """
    return "".join(
        ch.encode("unicode_escape").decode("ascii") if unicodedata.category(ch) == "Cc" or ch in _HIDDEN_LAYOUT else ch
        for ch in str(value)
    )


def _json(value: object) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


if __name__ == "__main__":
    raise SystemExit(main())
