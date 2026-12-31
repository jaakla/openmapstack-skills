"""Live progress and a self-explaining final status for `verify --rerun` (#139).

Real child processes throughout: a silent one under a controlled clock (the
heartbeats are counted), a failing one, one that times out, one interrupted
with SIGINT, and a successful `--json` run whose progress arrives on stderr
while the pipeline is still blocked, so the ordering is proven rather than
assumed. The summary tests rebuild the shape of a real project's result
(91 passed, 0 warnings, 1 not testable, 0 failed) from synthetic checks.
"""

from __future__ import annotations

import io
import json
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import yaml

from openmapstack import progress as progress_mod
from openmapstack import rerun as rerun_mod
from openmapstack.api import validate_verify_result
from openmapstack.checks import failed, not_testable, passed, warning
from openmapstack.checks.project import duckdb_axis_order_explicit
from openmapstack.cli import _print_verify, main
from openmapstack.progress import Progress, step_from_line
from openmapstack.verify import AXIS_ORDER_CHECK, RUNTIME_COORDINATE_CHECK, CheckRun, VerifyResult
from tests.evals.helpers import make_workspace
from tests.test_verify_foreign import _crossings_project

REPO_ROOT = Path(__file__).resolve().parents[1]
WAIT_S = 20.0

# Prepended to the crossings project's pipeline: it names two steps, and when
# OMS_TEST_RELEASE is set it blocks until the test creates that file, so the
# test can see progress while the child is provably still running.
GATE = '''import os as _os, sys as _sys, time as _time
from pathlib import Path as _Path
print("openmapstack-step: load_trails", flush=True)
for _i in range(int(_os.environ.get("OMS_TEST_MARKERS", "0"))):
    print(f"openmapstack-step: marker_{_i}", flush=True)
if _os.environ.get("OMS_TEST_FAIL"):
    print("simulated failure", file=_sys.stderr, flush=True)
    _sys.exit(3)
_release = _os.environ.get("OMS_TEST_RELEASE")
if _release:
    _Path(_release + ".waiting").write_text(str(_os.getpid()))
    while not _Path(_release).exists():
        _time.sleep(0.02)
print("openmapstack-step: select_crossings", flush=True)
'''


def build_gated_project(root: Path) -> None:
    """The foreign-project fixture, made to pass a clean rerun, with GATE."""
    _crossings_project(root)
    pipeline = root / "pipeline.py"
    text = GATE + pipeline.read_text(encoding="utf-8")
    record = '"status": "passed", "inputs_hash": report["inputs_hash"]'
    assert text.count(record) == 1
    text = text.replace(record, '"status": "passed", "environment": {"python": "3.12"}, "inputs_hash": report["inputs_hash"]')
    pipeline.write_text(text, encoding="utf-8")
    subprocess.run([sys.executable, "pipeline.py"], cwd=root, check=True, capture_output=True)
    report = json.loads((root / "validation/latest-report.json").read_text(encoding="utf-8"))
    manifest = yaml.safe_load((root / "project.yaml").read_text(encoding="utf-8"))
    manifest["project"]["author"] = {"name": "Test Analyst", "email": "analyst@example.invalid"}
    manifest["project"]["generated_with"] = {"tool": "OpenMapStack", "url": "https://example.invalid/openmapstack"}
    manifest["presentation"]["provenance_ui"] = {"sources": True}
    manifest["runs"]["latest"]["inputs_hash"] = report["inputs_hash"]
    manifest["runs"]["latest"]["outputs_hash"] = report["outputs_hash"]
    (root / "project.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    (root / "README.md").write_text("# River crossings\n\nRun `python pipeline.py`.\n", encoding="utf-8")


class Recorder(io.TextIOBase):
    """A thread-safe progress stream the test can wait on."""

    def __init__(self) -> None:
        self._lines: list[str] = []
        self._cond = threading.Condition()

    def write(self, text: str) -> int:
        with self._cond:
            self._lines.extend(line for line in text.splitlines() if line)
            self._cond.notify_all()
        return len(text)

    def lines(self) -> list[str]:
        with self._cond:
            return list(self._lines)

    def wait_for(self, predicate, timeout: float = WAIT_S) -> list[str]:
        deadline = time.monotonic() + timeout
        with self._cond:
            while not predicate(self._lines):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError(f"progress never matched; got {self._lines}")
                self._cond.wait(remaining)
            return list(self._lines)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self.now

    def set(self, value: float) -> None:
        with self._lock:
            self.now = value


def heartbeats(lines: list[str]) -> list[str]:
    return [line for line in lines if "] still " in line]


def _child(code: str) -> list[str]:
    return [sys.executable, "-c", code]


class ProgressReporterTests(unittest.TestCase):
    def test_default_heartbeat_keeps_every_silence_within_30_seconds(self) -> None:
        # The ticker looks every POLL_S and emits once HEARTBEAT_S have passed.
        self.assertLessEqual(progress_mod.HEARTBEAT_S + progress_mod.POLL_S, progress_mod.MAX_SILENCE_S)
        self.assertEqual(progress_mod.MAX_SILENCE_S, 30.0)
        clock, stream = FakeClock(), Recorder()
        reporter = Progress(stream, clock=clock)
        reporter.phase("running pipeline")
        emitted = [0.0]
        t = 0.0
        while t < 600:
            t += progress_mod.POLL_S
            clock.set(t)
            if reporter.tick():
                emitted.append(t)
        gaps = [b - a for a, b in zip(emitted, emitted[1:])]
        self.assertGreater(len(gaps), 10)
        self.assertLessEqual(max(gaps), 30.0)

    def test_step_marker_names_the_step_and_its_manifest_position(self) -> None:
        self.assertEqual(step_from_line("openmapstack-step: load_trails"), "load_trails")
        self.assertEqual(step_from_line("  openmapstack-step:   select crossings  "), "select crossings")
        self.assertIsNone(step_from_line("INFO step load_trails"))
        stream = Recorder()
        reporter = Progress(stream, clock=FakeClock())
        reporter.set_manifest_steps(["load_trails", "load_river", "select_crossings"])
        reporter.phase("running pipeline")
        reporter.pipeline_line("openmapstack-step: select_crossings")
        reporter.pipeline_line("openmapstack-step: write_extra")
        self.assertTrue(reporter.flush())
        lines = stream.lines()
        self.assertIn("step select_crossings (3 of 3 in processing.steps; named by the pipeline)", lines[1])
        self.assertIn("step write_extra (named by the pipeline; not a processing.steps id)", lines[2])

    def test_quiet_progress_writes_nothing_but_still_tracks_the_phase(self) -> None:
        reporter = Progress(None, clock=FakeClock())
        reporter.phase("running pipeline")
        reporter.start()
        self.assertIsNone(reporter._thread)
        self.assertIn("last phase: running pipeline", reporter.finish("failed", exit_code=1))
        self.assertEqual(reporter.lines, 0)

    def test_final_line_names_outcome_last_phase_duration_and_failure(self) -> None:
        clock, stream = FakeClock(), Recorder()
        reporter = Progress(stream, clock=clock)
        reporter.phase("running pipeline")
        reporter.note_failure("the pipeline timed out after 5s")
        reporter.phase("comparing outputs")
        clock.set(75.0)
        reporter.finish("failed", exit_code=1)
        final = stream.lines()[-1]
        self.assertIn("finished: failed (exit 1); last phase: comparing outputs; duration 1m15s", final)
        self.assertIn("the pipeline timed out after 5s (in phase running pipeline)", final)


class ExecuteWithProgressTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="openmapstack-progress-test-")
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_silent_subprocess_under_a_controlled_clock_gets_counted_heartbeats(self) -> None:
        release = self.root / "release"
        clock, stream = FakeClock(), Recorder()
        reporter = Progress(stream, clock=clock, poll_s=0.01)  # default heartbeat interval
        reporter.phase("running pipeline")
        reporter.start()
        record: dict = {}
        child = _child(f"import pathlib, time\nwhile not pathlib.Path({str(release)!r}).exists(): time.sleep(0.02)\n")
        worker = threading.Thread(
            target=lambda: record.update(rerun_mod._execute_argv(child, self.root, 60, dict(os.environ), reporter))
        )
        worker.start()
        try:
            clock.set(30.0)
            stream.wait_for(lambda lines: len(heartbeats(lines)) == 1)
            clock.set(60.0)
            stream.wait_for(lambda lines: len(heartbeats(lines)) == 2)
            clock.set(65.0)  # 5 s after the last line: not yet due
            seen = reporter.ticks
            deadline = time.monotonic() + WAIT_S
            while reporter.ticks < seen + 20 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreaterEqual(reporter.ticks, seen + 20)
            self.assertTrue(reporter.flush())
            self.assertEqual(len(heartbeats(stream.lines())), 2)
            self.assertTrue(worker.is_alive(), "the child must still be running while heartbeats arrive")
        finally:
            release.write_text("go")
            worker.join(WAIT_S)
            reporter.stop()
        beats = heartbeats(stream.lines())
        self.assertIn("still running pipeline (the pipeline names no step) for 30.0s; no pipeline output yet", beats[0])
        self.assertEqual(record["returncode"], 0)
        self.assertFalse(record["timed_out"])

    def test_captured_output_is_identical_to_subprocess_run_for_a_failing_noisy_child(self) -> None:
        # >64 KiB on both pipes (a full pipe would deadlock an undrained
        # child), CRLF and lone CR (universal newlines), and non-ASCII text.
        code = (
            "import sys\n"
            "out, err = sys.stdout.buffer, sys.stderr.buffer\n"
            "out.write(b'openmapstack-step: load_trails\\r\\n')\n"
            "for i in range(6000):\n"
            "    out.write(('row %d \\u00e4\\u00f6 crlf\\r\\n' % i).encode('utf-8'))\n"
            "    err.write(('err %d lone cr\\r' % i).encode('utf-8'))\n"
            "out.write(b'tail without newline')\n"
            "sys.exit(3)\n"
        )
        env = dict(os.environ)
        expected = subprocess.run(_child(code), cwd=self.root, capture_output=True, text=True, env=env, timeout=60)
        stream = Recorder()
        reporter = Progress(stream, clock=FakeClock())
        reporter.phase("running pipeline")
        record = rerun_mod._execute_argv(_child(code), self.root, 60, env, reporter)
        self.assertGreater(len(expected.stdout), 65536)
        self.assertEqual(record["returncode"], 3)
        self.assertEqual(record["stdout"], expected.stdout)
        self.assertEqual(record["stderr"], expected.stderr)
        self.assertFalse(record["timed_out"])
        self.assertTrue(reporter.flush())
        self.assertIn("step load_trails", stream.lines()[1])
        self.assertEqual(reporter.failure, "the pipeline exited with status 3 (in phase running pipeline)")

    def test_timeout_keeps_the_partial_output_and_kills_the_child(self) -> None:
        pid_file = self.root / "pid"
        code = (
            "import os, sys, time, pathlib\n"
            f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
            "sys.stdout.write('partial \\u00e4\\r\\n'); sys.stdout.flush()\n"
            "time.sleep(60)\n"
        )
        env = dict(os.environ)
        try:
            subprocess.run(_child(code), cwd=self.root, capture_output=True, text=True, env=env, timeout=1.5)
            self.fail("expected a timeout")
        except subprocess.TimeoutExpired as exc:
            expected_stdout = rerun_mod._output_text(exc.stdout)
        reporter = Progress(Recorder(), clock=FakeClock())
        reporter.phase("running pipeline")
        started = time.monotonic()
        record = rerun_mod._execute_argv(_child(code), self.root, 1.5, env, reporter)
        self.assertLess(time.monotonic() - started, 15)
        self.assertTrue(record["timed_out"])
        self.assertIsNone(record["returncode"])
        self.assertEqual(record["timeout_s"], 1.5)
        self.assertEqual(record["stdout"], expected_stdout)
        self.assertEqual(record["stdout"], "partial \u00e4\r\n")  # undecoded newlines, as run() gave
        self.assertEqual(reporter.failure, "the pipeline timed out after 1.5s (in phase running pipeline)")
        _assert_gone(self, int(pid_file.read_text()))

    def test_an_unread_progress_stream_never_stalls_the_pipeline_or_the_timeout(self) -> None:
        # Review #139 finding 1: a progress write that blocks (a paused
        # terminal, a caller reading stdout to the end first) must not stop
        # the drains, the child or the timeout. Once armed, the stream blocks
        # every write until the test releases it.
        armed, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        class Stuck(io.TextIOBase):
            def write(self, text: str) -> int:
                if armed.is_set():
                    release.wait()
                return len(text)

        pid_file = self.root / "pid"
        code = (
            "import os, pathlib, sys, time\n"
            "for i in range(3000):\n"
            "    print(f'openmapstack-step: s{i}', flush=True)\n"
            f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
            "time.sleep(600)\n"
        )
        reporter = Progress(Stuck(), clock=FakeClock(), max_queued_lines=64, flush_timeout_s=0.5)
        reporter.phase("running pipeline")
        self.assertTrue(reporter.flush())
        armed.set()
        record: dict = {}
        worker = threading.Thread(
            target=lambda: record.update(rerun_mod._execute_argv(_child(code), self.root, 3, dict(os.environ), reporter)),
            daemon=True,
        )
        worker.start()
        worker.join(15)
        self.assertFalse(worker.is_alive(), "the timeout path waited on the progress stream")
        self.assertTrue(record["timed_out"])
        # Every marker reached the evidence: the drains never waited (3000
        # lines are more than a pipe holds).
        self.assertEqual(record["stdout"].count("openmapstack-step: s"), 3000)
        self.assertEqual(reporter.failure, "the pipeline timed out after 3s (in phase running pipeline)")
        self.assertGreater(reporter.dropped, 0)
        started = time.monotonic()
        reporter.finish("failed", exit_code=1)
        self.assertLess(time.monotonic() - started, 5)  # gives up on the reader after flush_timeout_s
        self.assertFalse(reporter.close(timeout=0.2))
        _assert_gone(self, int(pid_file.read_text()))

    def test_after_one_timed_out_flush_the_command_does_not_wait_again(self) -> None:
        # verify flushes progress before its report and again after the
        # final line; a reader that is gone costs flush_timeout_s once.
        release = threading.Event()
        self.addCleanup(release.set)

        class Stuck(io.TextIOBase):
            def write(self, text: str) -> int:
                release.wait()
                return len(text)

        reporter = Progress(Stuck(), clock=FakeClock(), flush_timeout_s=1.0)
        reporter.phase("comparing outputs")
        started = time.monotonic()
        self.assertFalse(reporter.flush())
        self.assertGreaterEqual(time.monotonic() - started, 1.0)
        started = time.monotonic()
        reporter.finish("passed", exit_code=0)
        self.assertFalse(reporter.close())
        self.assertLess(time.monotonic() - started, 0.5)
        release.set()  # a caller that asks for a wait still gets it
        self.assertTrue(reporter.flush(timeout=WAIT_S))

    def test_a_long_line_without_newlines_is_drained_in_linear_time(self) -> None:
        # Review #139 finding 4: 32 MB without a newline took 11 s when every
        # chunk re-copied the partial line. Only the start of a line can
        # make it a step marker, so only that much is kept.
        stream = Recorder()
        reporter = Progress(stream, clock=FakeClock())
        reporter.phase("running pipeline")
        read_fd, write_fd = os.pipe()
        payload = b"openmapstack-step: " + b"x" * (32 * 1024 * 1024) + b"\nopenmapstack-step: after_the_long_line\n"

        def feed() -> None:
            with os.fdopen(write_fd, "wb") as pipe:
                pipe.write(payload)

        with os.fdopen(read_fd, "rb") as pipe:
            drain = rerun_mod._Drain(pipe, reporter)
            feeder = threading.Thread(target=feed, daemon=True)
            started = time.monotonic()
            feeder.start()
            drain.start()
            drain.join(60)
            elapsed = time.monotonic() - started
            feeder.join(5)
        self.assertFalse(drain.is_alive())
        self.assertLess(elapsed, 5.0)
        self.assertTrue(drain.data() == payload, "the evidence must keep every byte")  # no 32 MB diff
        self.assertLessEqual(len(drain._partial), rerun_mod._MAX_LINE_SCAN)
        self.assertTrue(reporter.flush())
        steps = [line[:120] for line in stream.lines() if ": step " in line]
        # The over-long line is output, never a step; the next line is one.
        self.assertEqual(len(steps), 1, steps)
        self.assertIn("step after_the_long_line", steps[0])

    def test_unstartable_command_keeps_its_record(self) -> None:
        record = rerun_mod._execute_argv([str(self.root / "missing-binary")], self.root, 5, dict(os.environ))
        self.assertIsNone(record["returncode"])
        self.assertFalse(record["timed_out"])
        self.assertEqual(record["stdout"], "")
        self.assertTrue(record["stderr"].startswith("FileNotFoundError: "))


def _assert_gone(test: unittest.TestCase, pid: int) -> None:
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        # A killed but unreaped child is a zombie: gone for this purpose.
        # Without /proc (macOS) keep polling until the pid is reaped.
        try:
            state = Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0]
        except OSError:
            state = None
        if state == "Z":
            return
        time.sleep(0.05)
    test.fail(f"process {pid} is still running")


class _Cli:
    """`python -m openmapstack` as a real child, stderr read line by line."""

    def __init__(self, args: list[str], env: dict[str, str]) -> None:
        full_env = dict(os.environ)
        full_env.update(env)
        full_env["PYTHONPATH"] = str(REPO_ROOT)
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "openmapstack", *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=full_env,
        )
        self.stderr_lines: queue.Queue[str] = queue.Queue()
        self.stderr_seen: list[str] = []
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr_lines.put(line.rstrip("\n"))

    def wait_stderr(self, pattern: str) -> str:
        deadline = time.monotonic() + WAIT_S * 3
        while time.monotonic() < deadline:
            try:
                line = self.stderr_lines.get(timeout=0.1)
            except queue.Empty:
                if self.proc.poll() is not None and not self._reader.is_alive() and self.stderr_lines.empty():
                    break
                continue
            self.stderr_seen.append(line)
            if re.search(pattern, line):
                return line
        raise AssertionError(f"no stderr line matched {pattern!r}; saw {self.stderr_seen}")

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(WAIT_S)
        for pipe in (self.proc.stdout, self.proc.stderr):
            if pipe is not None and not pipe.closed:
                pipe.close()

    def finish(self) -> tuple[int, str, list[str]]:
        assert self.proc.stdout is not None
        stdout = self.proc.stdout.read()
        code = self.proc.wait(timeout=WAIT_S * 3)
        self._reader.join(WAIT_S)
        while not self.stderr_lines.empty():
            self.stderr_seen.append(self.stderr_lines.get())
        for pipe in (self.proc.stdout, self.proc.stderr):
            if pipe is not None:
                pipe.close()
        return code, stdout, self.stderr_seen


class VerifyCliProgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="openmapstack-progress-cli-")
        cls.base = Path(cls.tmp.name)
        cls.project = cls.base / "river-crossings"
        cls.project.mkdir()
        build_gated_project(cls.project)
        cls.manifest = str(cls.project / "project.yaml")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def setUp(self) -> None:
        self.case = Path(tempfile.mkdtemp(dir=self.base))

    def cli(self, args: list[str], env: dict[str, str]) -> _Cli:
        cli = _Cli(args, env)

        def stop() -> None:
            # A failed assertion must not leave a pipeline blocked on its
            # gate: open the gate, let verify finish and clean up, then kill.
            for name in ("release", "never-created"):
                (self.case / name).write_text("go")
            try:
                cli.proc.wait(WAIT_S)
            except subprocess.TimeoutExpired:
                pass
            cli.kill()

        self.addCleanup(stop)
        return cli

    def test_json_run_reports_progress_on_stderr_before_the_pipeline_exits(self) -> None:
        release = self.case / "release"
        cli = self.cli(["verify", self.manifest, "--rerun", "--json"], {"OMS_TEST_RELEASE": str(release)})
        cli.wait_stderr(r"\] running pipeline: .*pipeline\.py \(timeout 1800s\)")
        cli.wait_stderr(r"running pipeline: step load_trails \(1 of 3 in processing\.steps; named by the pipeline\)")
        deadline = time.monotonic() + WAIT_S
        while not (self.case / "release.waiting").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        # The pipeline is blocked on a file only the test creates, so every
        # line seen so far arrived before the child could exit.
        self.assertTrue((self.case / "release.waiting").exists())
        self.assertIsNone(cli.proc.poll())
        release.write_text("go")
        cli.wait_stderr(r"step select_crossings \(3 of 3")
        code, stdout, stderr = cli.finish()
        payload = json.loads(stdout)  # the whole of stdout is one JSON document
        self.assertEqual(validate_verify_result(payload), [])
        self.assertNotIn("openmapstack verify [", stdout)
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "passed")
        self.assertEqual(payload["clean_rerun"]["status"], "passed")
        self.assertIn("openmapstack-step: select_crossings", payload["clean_rerun"]["execution"]["stdout"])
        phases = [re.sub(r"^openmapstack verify \[[^]]*\] ", "", line).split(":")[0] for line in stderr]
        for phase in ("starting", "checking artifacts", "preparing workspace", "running pipeline",
                      "checking inputs", "validating rebuilt artifacts", "comparing outputs"):
            self.assertIn(phase, phases)
        self.assertRegex(stderr[-1], r"finished: passed \(exit 0\); last phase: comparing outputs; duration [0-9.]+s$")

    def test_progress_file_takes_progress_off_stderr_and_quiet_silences_it(self) -> None:
        progress_file = self.case / "logs" / "progress.txt"
        cli = self.cli(["verify", self.manifest, "--rerun", "--json", "--progress-file", str(progress_file)], {})
        code, stdout, stderr = cli.finish()
        self.assertEqual(code, 0)
        json.loads(stdout)
        self.assertEqual([line for line in stderr if line.startswith("openmapstack verify [")], [])
        lines = progress_file.read_text(encoding="utf-8").splitlines()
        self.assertIn("running pipeline: step load_trails", "\n".join(lines))
        self.assertIn("finished: passed (exit 0)", lines[-1])

        quiet = self.cli(["verify", self.manifest, "--rerun", "--quiet"], {})
        code, stdout, stderr = quiet.finish()
        self.assertEqual(code, 0)
        self.assertEqual([line for line in stderr if "openmapstack verify [" in line], [])
        self.assertNotIn("openmapstack verify [", stdout)
        self.assertIn("WHY   all ", stdout)

    def test_failing_pipeline_reports_where_it_failed_and_keeps_exit_code_and_evidence(self) -> None:
        cli = self.cli(["verify", self.manifest, "--rerun", "--json"], {"OMS_TEST_FAIL": "1"})
        code, stdout, stderr = cli.finish()
        payload = json.loads(stdout)
        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "failed")
        execution = payload["clean_rerun"]["execution"]
        self.assertEqual(execution["returncode"], 3)
        self.assertEqual(execution["stderr"], "simulated failure\n")
        self.assertEqual(execution["stdout"], "openmapstack-step: load_trails\n")
        self.assertTrue(payload["summary"]["reason"].startswith("2 checks failed: rerun.clean_execution_succeeded"),
                        payload["summary"]["reason"])
        self.assertRegex(
            stderr[-1],
            r"finished: failed \(exit 1\); last phase: recording the failed rerun; duration [0-9.]+s; "
            r"the pipeline exited with status 3 \(in phase running pipeline\)$",
        )

    def test_timeout_reports_the_phase_and_keeps_timeout_semantics(self) -> None:
        never = self.case / "never-created"
        cli = self.cli(["verify", self.manifest, "--rerun", "--json", "--rerun-timeout", "2"],
                   {"OMS_TEST_RELEASE": str(never)})
        code, stdout, stderr = cli.finish()
        payload = json.loads(stdout)
        self.assertEqual(code, 1)
        execution = payload["clean_rerun"]["execution"]
        self.assertTrue(execution["timed_out"])
        self.assertIsNone(execution["returncode"])
        self.assertEqual(execution["stdout"], "openmapstack-step: load_trails\n")
        self.assertEqual(payload["clean_rerun"]["error"], "canonical entrypoint timed out after 2.0s")
        self.assertRegex(stderr[-1], r"last phase: recording the failed rerun; duration [0-9.]+s; "
                                     r"the pipeline timed out after 2\.0s \(in phase running pipeline\)$")
        _assert_gone(self, int((self.case / "never-created.waiting").read_text()))

    def _signal_mid_pipeline(self, signum: int) -> tuple[int, str, list[str], int, Path]:
        never = self.case / "never-created"
        cli = self.cli(["verify", self.manifest, "--rerun", "--json"], {"OMS_TEST_RELEASE": str(never)})
        workspace = Path(re.search(r"preparing workspace: copying inputs into (.+)$",
                                   cli.wait_stderr(r"preparing workspace: ")).group(1))
        cli.wait_stderr(r"step load_trails")
        # The pipeline creates the file, then writes its pid: wait for both.
        waiting = self.case / "never-created.waiting"
        deadline = time.monotonic() + WAIT_S
        while time.monotonic() < deadline and not (waiting.exists() and waiting.read_text().strip()):
            time.sleep(0.02)
        child_pid = int(waiting.read_text())
        cli.proc.send_signal(signum)
        code, stdout, stderr = cli.finish()
        return code, stdout, stderr, child_pid, workspace

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_sigterm_reports_the_outcome_kills_the_pipeline_and_removes_the_workspace(self) -> None:
        # Review #139 finding 3: a tool timeout or `kill` sends SIGTERM; a
        # reader of the progress must still see how verify ended.
        code, stdout, stderr, child_pid, workspace = self._signal_mid_pipeline(signal.SIGTERM)
        self.assertEqual(code, 143)
        self.assertEqual(stdout, "")
        self.assertRegex(
            "\n".join(stderr),
            r"finished: terminated \(exit 143\); last phase: running pipeline, load_trails; "
            r"duration [0-9.]+s; SIGTERM",
        )
        self.assertEqual(stderr[-1], "openmapstack: terminated")
        _assert_gone(self, child_pid)
        self.assertFalse(workspace.exists(), workspace)

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_interrupt_reports_last_phase_kills_the_pipeline_and_exits_130(self) -> None:
        code, stdout, stderr, child_pid, workspace = self._signal_mid_pipeline(signal.SIGINT)
        self.assertEqual(code, 130)
        self.assertEqual(stdout, "")
        self.assertRegex(
            "\n".join(stderr),
            r"finished: interrupted \(exit 130\); last phase: running pipeline, load_trails; duration [0-9.]+s",
        )
        self.assertEqual(stderr[-1], "openmapstack: interrupted")
        _assert_gone(self, child_pid)
        self.assertFalse(workspace.exists(), workspace)

    def test_a_caller_reading_stdout_first_is_not_deadlocked_by_progress(self) -> None:
        # Review #139 finding 1, as a caller meets it: read stdout to EOF,
        # only then stderr, while the pipeline names 2000 steps (more progress
        # than a pipe holds). Before the fix this hung until the rerun timeout.
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT), OMS_TEST_MARKERS="2000")
        proc = subprocess.Popen(
            [sys.executable, "-m", "openmapstack", "verify", self.manifest, "--rerun", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        )
        self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait(WAIT_S),
                                 proc.stdout.close(), proc.stderr.close()))
        out: list[bytes] = []
        reader = threading.Thread(target=lambda: out.append(proc.stdout.read()), daemon=True)
        reader.start()
        reader.join(120)
        self.assertFalse(reader.is_alive(), "verify never closed stdout while its stderr was unread")
        self.assertEqual(proc.wait(WAIT_S), 0)
        payload = json.loads(out[0])
        self.assertEqual(payload["clean_rerun"]["status"], "passed")
        self.assertEqual(payload["clean_rerun"]["execution"]["stdout"].count("openmapstack-step: marker_"), 2000)
        self.assertIn(b"running pipeline: step load_trails", proc.stderr.read())

    def test_progress_file_errors_are_usage_errors(self) -> None:
        # Review #139 finding 6: an unwritable --progress-file is exit 2 with
        # a message, and --progress-file must not be the --output file.
        blocker = self.case / "a-file"
        blocker.write_text("not a directory")
        for extra, message in (
            (["--progress-file", str(blocker / "progress.txt")], "cannot write --progress-file"),
            (["--progress-file", str(self.case / "same.json"), "--output", str(self.case / "same.json")],
             "--progress-file and --output must be different files"),
            (["--progress-file", str(self.case / "same.json"), "--output", str(self.case / "x" / ".." / "same.json")],
             "--progress-file and --output must be different files"),
            # Review of the #346 push: the progress handle followed the
            # temporary file into --output and wrote its last line inside the JSON.
            (["--progress-file", str(self.case / ".same.json.partial"), "--output", str(self.case / "same.json")],
             "is the temporary file --output is written through; choose another path"),
        ):
            stderr, stdout = io.StringIO(), io.StringIO()
            with redirect_stderr(stderr), redirect_stdout(stdout):
                code = main(["verify", self.manifest, "--rerun", "--json", *extra])
            self.assertEqual(code, 2, extra)
            self.assertIn(message, stderr.getvalue())
            self.assertNotIn("Traceback", stderr.getvalue())
            self.assertEqual(stdout.getvalue(), "")

    def test_merged_streams_keep_the_report_whole_and_the_final_line_last(self) -> None:
        # Review #346 item 2: with 2>&1 the final progress line landed on the
        # JSON's last line (`}openmapstack verify [0.6s] finished: ...`).
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
        for mode in (["--json"], []):
            proc = subprocess.run([sys.executable, "-m", "openmapstack", "verify", self.manifest, "--rerun", *mode],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                                  timeout=WAIT_S * 3)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            lines = proc.stdout.splitlines()
            progress = [i for i, line in enumerate(lines) if line.startswith("openmapstack verify [")]
            report = [i for i in range(len(lines)) if i not in progress]
            self.assertEqual(report, list(range(report[0], report[-1] + 1)), mode)  # one unbroken block
            self.assertEqual([lines[i] for i in report if "openmapstack verify [" in lines[i]], [], mode)
            self.assertGreater(progress[-1], report[-1], mode)
            self.assertRegex(lines[-1], r"^openmapstack verify \[[0-9.]+s\] finished: passed \(exit 0\); ")
            if mode:
                self.assertEqual(validate_verify_result(json.loads("\n".join(lines[i] for i in report))), [])
            else:
                self.assertTrue(lines[report[-1]].startswith("  AXIS ") or lines[report[-1]].startswith("  WHY "),
                                lines[report[-1]])

    def test_no_heartbeat_lands_inside_the_report_on_merged_streams(self) -> None:
        # Review of the #346 push: the heartbeat kept running while a report
        # longer than the stdout buffer went out in several writes, so with
        # 2>&1 a heartbeat could cut the JSON. Here a heartbeat is due on every
        # poll, stdout writes in slow 512-character pieces, like a pipe, and a
        # progress write lands late, so a line queued before the report would
        # land inside it unless it is written first.
        class Merged(io.TextIOBase):
            def __init__(self) -> None:
                self.parts: list[str] = []
                self.lock = threading.Lock()

            def put(self, text: str) -> None:
                with self.lock:
                    self.parts.append(text)

            def write(self, text: str) -> int:
                time.sleep(0.003)
                self.put(text)
                return len(text)

        class SlowStdout(io.TextIOBase):
            def __init__(self, merged: Merged) -> None:
                self.merged = merged

            def write(self, text: str) -> int:
                for start in range(0, len(text), 512):
                    self.merged.put(text[start:start + 512])
                    time.sleep(0.002)
                return len(text)

        busy = lambda stream=None, **kw: Progress(stream, **dict(kw, heartbeat_s=0.0, poll_s=0.0005))
        for mode in (["--json"], []):
            merged = Merged()
            with mock.patch("openmapstack.cli.Progress", busy), \
                    redirect_stdout(SlowStdout(merged)), redirect_stderr(merged):
                code = main(["verify", self.manifest, "--rerun", *mode])
            self.assertEqual(code, 0, mode)
            lines = "".join(merged.parts).splitlines()
            self.assertGreater(sum("] still " in line for line in lines), 0, mode)  # the heartbeat did run
            progress = [i for i, line in enumerate(lines) if line.startswith("openmapstack verify [")]
            report = [i for i in range(len(lines)) if i not in progress]
            self.assertEqual(report, list(range(report[0], report[-1] + 1)), (mode, lines))
            self.assertEqual([lines[i] for i in report if "openmapstack verify [" in lines[i]], [], mode)
            self.assertEqual(progress[-1], len(lines) - 1, mode)
            self.assertRegex(lines[-1], r"finished: passed \(exit 0\)")
            if mode:
                json.loads("\n".join(lines[i] for i in report))

    def test_a_reader_that_closes_merged_output_early_keeps_the_exit_code(self) -> None:
        # Review #346 item 2: a reader that takes the first line of 2>&1 and
        # closes got exit 120 (the flush at exit failed), where verify
        # without progress exits with its own code. The gate keeps verify
        # running until the reader has closed; the timeout case fails (exit 1).
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
        for mode in ([], ["--json"]):
            for gate, extra, expected in (("release", [], 0), ("never-created", ["--rerun-timeout", "2"], 1)):
                case = Path(tempfile.mkdtemp(dir=self.case))
                proc = subprocess.Popen(
                    [sys.executable, "-m", "openmapstack", "verify", self.manifest, "--rerun", *mode, *extra],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    env=dict(env, OMS_TEST_RELEASE=str(case / gate)),
                )
                self.addCleanup(lambda p=proc, c=case: ((c / "release").write_text("go"),
                                                        (c / "never-created").write_text("go"),
                                                        p.poll() is None and p.kill(), p.wait(WAIT_S)))
                self.assertTrue(proc.stdout.readline().startswith(b"openmapstack verify ["))
                proc.stdout.close()
                if gate == "release":
                    (case / "release").write_text("go")
                self.assertEqual(proc.wait(WAIT_S * 3), expected, (mode, gate))

    def test_progress_file_is_readable_line_by_line_while_the_pipeline_runs(self) -> None:
        # Review #346 item 4: a caller polling the file sees whole lines
        # before verify exits, not one block written at the end.
        release = self.case / "release"
        progress_file = self.case / "progress.txt"
        cli = self.cli(["verify", self.manifest, "--rerun", "--json", "--progress-file", str(progress_file)],
                       {"OMS_TEST_RELEASE": str(release)})
        deadline = time.monotonic() + WAIT_S
        lines: list[str] = []
        while time.monotonic() < deadline:
            text = progress_file.read_text(encoding="utf-8") if progress_file.exists() else ""
            lines = text.splitlines()
            if ((self.case / "release.waiting").exists() and text.endswith("\n")
                    and any("step load_trails (1 of 3" in line for line in lines)):
                break
            time.sleep(0.02)
        self.assertIsNone(cli.proc.poll())  # the pipeline still waits on its gate
        self.assertTrue(text.endswith("\n"), text)
        self.assertTrue(all(line.startswith("openmapstack verify [") for line in lines), lines)
        self.assertRegex(lines[0], r"\] starting: ")
        self.assertRegex(lines[-1], r"running pipeline: step load_trails \(1 of 3 in processing\.steps")
        self.assertFalse(any("finished:" in line for line in lines), lines)
        release.write_text("go")
        code, stdout, _ = cli.finish()
        self.assertEqual(code, 0)
        json.loads(stdout)
        self.assertIn("finished: passed (exit 0)", progress_file.read_text(encoding="utf-8").splitlines()[-1])

    def test_a_second_run_replaces_its_progress_file(self) -> None:
        # Review #346 item 4: an earlier progress file is replaced, never
        # appended to (item 1 lets verify reuse only such a file).
        progress_file = self.case / "progress.txt"
        for run in range(2):
            cli = self.cli(["verify", self.manifest, "--json", "--progress-file", str(progress_file)], {})
            code, stdout, _ = cli.finish()
            self.assertEqual(code, 0, run)
            json.loads(stdout)
            lines = progress_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual([line for line in lines if "] starting: " in line], [lines[0]], (run, lines))
            self.assertEqual([line for line in lines if "] finished: " in line], [lines[-1]], (run, lines))

    def test_docs_say_merged_streams_are_not_json(self) -> None:
        # Review #346 item 3: the README and the skill's quickstart line say
        # that `2>&1` with `--json` is not JSON, and what to use instead.
        readme = " ".join((REPO_ROOT / "README.md").read_text(encoding="utf-8").split())
        self.assertIn("With `--json`, do not merge stderr into stdout (`2>&1`): the merged output is not JSON. "
                      "A caller that merges the streams passes `--progress-file` or `--quiet`.", readme)
        for skill in ("open-map-stack", "reproducible-gis-project"):
            quickstart = (REPO_ROOT / "skills" / skill / "references" / "quickstart.md").read_text(encoding="utf-8")
            self.assertIn("With `--json`, do not merge stderr into stdout (`2>&1`): the merged output is not JSON; "
                          "a caller that merges the streams passes `--progress-file <file>` or `--quiet`.", quickstart)

    def _refused(self, args: list[str], message: str, cwd: Path | None = None) -> None:
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
        proc = subprocess.run([sys.executable, "-m", "openmapstack", "verify", *args], cwd=cwd, env=env,
                              capture_output=True, text=True, timeout=WAIT_S * 3)
        self.assertEqual(proc.returncode, 2, (args, proc.stderr))
        self.assertIn(message, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_progress_file_never_truncates_the_manifest_or_another_existing_file(self) -> None:
        # Review #346 item 1: `--progress-file project.yaml` truncated the
        # manifest. The manifest is refused however it is named, and an
        # existing file is replaced only when it is an earlier progress file.
        manifest = Path(self.manifest)
        before = manifest.read_bytes()
        link = self.case / "link-to-manifest.yaml"
        link.symlink_to(manifest)
        is_manifest = "is the project manifest; choose another path"
        for args, cwd in (
            ([self.manifest, "--rerun", "--progress-file", self.manifest], None),
            ([str(self.project), "--rerun", "--json", "--progress-file", str(self.project / "data" / ".." / "project.yaml")], None),
            (["project.yaml", "--rerun", "--progress-file", "./project.yaml"], self.project),
            ([self.manifest, "--rerun", "--progress-file", str(link)], None),
            ([self.manifest, "--fast", "--progress-file", self.manifest], None),
        ):
            self._refused(args, is_manifest, cwd)
            self.assertEqual(manifest.read_bytes(), before, args)

        notes = self.case / "notes.txt"
        notes.write_bytes(b"keep me\n")
        dangling = self.case / "dangling.txt"
        dangling.symlink_to(self.case / "absent-target.txt")
        # A `2>&1` capture starts with a progress line but holds the report:
        # it can be the only record of a long run (review of the #346 push).
        capture = self.case / "capture.log"
        capture_bytes = (b"openmapstack verify [0.0s] starting: project.yaml\n{\n  \"status\": \"passed\"\n}\n"
                         b"openmapstack verify [0.6s] finished: passed (exit 0)\n")
        capture.write_bytes(capture_bytes)
        for path in (notes, dangling, capture):
            self._refused([self.manifest, "--rerun", "--progress-file", str(path)],
                          f"--progress-file {path} exists and is not a progress file of openmapstack verify; "
                          "it is left unchanged: remove it or choose a new path")
        self._refused([self.manifest, "--rerun", "--progress-file", str(self.case)],
                      f"cannot write --progress-file {self.case}: ")
        self.assertEqual(notes.read_bytes(), b"keep me\n")
        self.assertEqual(capture.read_bytes(), capture_bytes)
        self.assertFalse((self.case / "absent-target.txt").exists())
        self.assertEqual(manifest.read_bytes(), before)

    def test_progress_file_may_be_empty_or_an_earlier_one_with_a_multi_line_error(self) -> None:
        # An empty file (a caller's `mktemp`) loses nothing. An earlier run
        # that stopped on a YAML error wrote a multi-line detail; it is one
        # line, so the next run accepts the file it wrote itself.
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
        broken = self.case / "broken"
        broken.mkdir()
        (broken / "project.yaml").write_text("project:\n  bad: [1, 2\n", encoding="utf-8")
        progress_file = self.case / "progress.txt"
        progress_file.write_bytes(b"")
        for project, expected in ((self.manifest, 0), (str(broken / "project.yaml"), 2), (self.manifest, 0)):
            proc = subprocess.run([sys.executable, "-m", "openmapstack", "verify", project, "--json",
                                   "--progress-file", str(progress_file)],
                                  env=env, capture_output=True, text=True, timeout=WAIT_S * 3)
            self.assertEqual(proc.returncode, expected, proc.stderr)
            lines = progress_file.read_text(encoding="utf-8").splitlines()
            self.assertTrue(all(line.startswith("openmapstack verify [") for line in lines), lines)
            self.assertRegex(lines[-1], rf"finished: \w+ \(exit {expected}\)")
            if expected == 2:
                self.assertIn("while parsing a flow sequence", proc.stderr)  # stderr keeps the error as it is
                self.assertRegex(lines[-1], r"while parsing a flow sequence .*line 2")

    @unittest.skipIf(os.name == "nt", "POSIX named pipes and /dev/null")
    def test_progress_file_may_be_a_pipe_or_a_device_and_is_never_read(self) -> None:
        # Review of the #346 push: reading a FIFO to see whether it was an
        # earlier progress file blocked verify forever. Opening a pipe or a
        # device for writing truncates nothing, so verify writes it as it is.
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
        fifo = self.case / "progress.fifo"
        os.mkfifo(fifo)
        got: list[bytes] = []

        def read_fifo() -> None:
            with open(fifo, "rb") as reader:
                got.append(reader.read())

        reader = threading.Thread(target=read_fifo, daemon=True)
        reader.start()

        def release_reader() -> None:
            if reader.is_alive():  # verify never opened the pipe: let the reader see EOF
                try:
                    os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
                except OSError:
                    pass
                reader.join(WAIT_S)

        self.addCleanup(release_reader)
        for target in (str(fifo), os.devnull):
            proc = subprocess.run([sys.executable, "-m", "openmapstack", "verify", self.manifest, "--json",
                                   "--progress-file", target],
                                  env=env, capture_output=True, text=True, timeout=WAIT_S * 3)
            self.assertEqual(proc.returncode, 0, (target, proc.stderr))
            json.loads(proc.stdout)
        reader.join(WAIT_S)
        lines = got[0].decode("utf-8").splitlines()
        self.assertRegex(lines[0], r"^openmapstack verify \[[0-9.]+s\] starting: ")
        self.assertRegex(lines[-1], r"finished: \w+ \(exit 0\)")

    def test_static_verify_without_rerun_prints_no_progress_by_default(self) -> None:
        cli = self.cli(["verify", self.manifest, "--json"], {})
        code, stdout, stderr = cli.finish()
        self.assertEqual(code, 0)
        json.loads(stdout)
        self.assertEqual([line for line in stderr if "openmapstack verify [" in line], [])


def _axis_order_static_limit():
    """The real check's result on a DuckDB pipeline whose axis order it cannot prove."""
    workspace = make_workspace()
    (workspace / "pipeline.py").write_text(
        'from openmapstack.checks.spatial import require_spatial\n'
        'c = require_spatial()\nc.execute("SELECT ST_Transform(g,a,b)")', encoding="utf-8")
    result = duckdb_axis_order_explicit(workspace)
    assert (result.status, result.data["code"]) == ("not_testable", "axis_order_ambiguous"), result
    return result


def _real_shape_result() -> VerifyResult:
    """91 passed, 0 warnings, 1 not testable, 0 failed: the real project's counts."""
    result = VerifyResult(project_file=Path("/workspace/project.yaml"))
    for index in range(91):
        result.checks.append(CheckRun(f"synthetic.check_{index:02d}", passed("ok")))
    result.checks.insert(4, CheckRun(AXIS_ORDER_CHECK, _axis_order_static_limit(), {"pipeline_path": "pipeline.py"}))
    return result


# A sentence that says a runtime coordinate-order assertion passed, or that
# coordinate order is confirmed. The summary must never contain one unless a
# separate runtime check in the result reports it.
RUNTIME_PASS_CLAIM = re.compile(
    r"runtime[\w\s-]*(assertion|check|evidence)[^;\n]*\b(passed|held|holds|succeeded)\b"
    r"|coordinate order (is|was) (confirmed|verified|correct)",
    re.IGNORECASE,
)


# A sentence that presumes a runtime coordinate-order assertion exists ("the
# ... assertion is the guarantee") where the result may hold none.
RUNTIME_ASSERTION_PRESUMED = re.compile(r"\bthe runtime coordinate-order assertion\b|\bis the guarantee\b",
                                        re.IGNORECASE)


class SelfExplainingSummaryTests(unittest.TestCase):
    def test_warning_with_zero_warnings_says_why_and_names_the_check(self) -> None:
        result = _real_shape_result()
        self.assertEqual(result.counts, {"passed": 91, "warning": 0, "not_testable": 1, "failed": 0})
        self.assertEqual(result.status, "warning")
        summary = result.summary()
        self.assertEqual(
            summary["reason"],
            "no check warned or failed, but 1 of 92 applicable checks was not testable: "
            "project.duckdb_axis_order_explicit; a plan that did not execute every applicable check "
            "is reported as 'warning', never 'passed'",
        )
        self.assertEqual(summary["not_testable"], [{
            "check": AXIS_ORDER_CHECK, "code": "axis_order_ambiguous", "cause": "static_limit",
            "explanation": "static limit by design, not a missing dependency: reading the pipeline cannot "
                           "prove DuckDB axis order, so this check never reports passed and is not a runtime assertion",
        }])
        payload = result.to_dict()
        self.assertEqual(payload["summary"], summary)
        self.assertEqual(validate_verify_result(payload), [])

    def test_static_limit_is_kept_apart_from_absent_runtime_evidence(self) -> None:
        summary = _real_shape_result().summary()
        order = summary["coordinate_order"]
        self.assertEqual(order["static_status"], "not_testable")
        self.assertEqual(order["runtime_evidence"], [])
        self.assertIn("no runtime coordinate-order assertion", order["statement"])
        self.assertIn("nothing here confirms coordinate order", order["statement"])
        text = io.StringIO()
        _print_verify(_real_shape_result(), verbose=False, stream=text)
        lines = text.getvalue().splitlines()
        # Review #346 item 5: the per-check line said "the runtime
        # coordinate-order assertion is the guarantee" two lines above the
        # AXIS line saying this result holds none. It no longer names one.
        self.assertEqual(lines[0], "N/A  project.duckdb_axis_order_explicit: static analysis cannot prove axis order; "
                                   "only a separate runtime coordinate-order assertion can confirm it")
        self.assertTrue(lines[1].startswith("WARNING: /workspace/project.yaml (91 passed, 0 warnings, 1 not testable, 0 failed; 91/92"))
        self.assertTrue(lines[2].startswith("  WHY   no check warned or failed, but 1 of 92 applicable checks was not testable"))
        self.assertTrue(lines[3].startswith("  N/A   project.duckdb_axis_order_explicit: static limit by design"))
        self.assertTrue(lines[4].startswith("  AXIS  project.duckdb_axis_order_explicit is not_testable; "
                                            "this result holds no runtime coordinate-order assertion"))
        # The static limit is not a missing dependency: no install advice.
        self.assertNotIn("install openmapstack[geo]", text.getvalue())
        for line in [*lines, summary["reason"], order["statement"], order["static_limit"]]:
            self.assertIsNone(RUNTIME_PASS_CLAIM.search(line), line)
            self.assertIsNone(RUNTIME_ASSERTION_PRESUMED.search(line), line)

    def test_claim_detector_catches_a_runtime_pass_claim(self) -> None:
        # The guard above is only as good as this detector.
        for claim in ("the runtime coordinate-order assertion passed",
                      "runtime evidence on coordinate order: geodata.coordinate_pair_equals passed",
                      "coordinate order is confirmed"):
            self.assertIsNotNone(RUNTIME_PASS_CLAIM.search(claim), claim)

    def test_separate_runtime_evidence_is_reported_with_its_own_status(self) -> None:
        result = _real_shape_result()
        result.checks.append(CheckRun(
            "expectation.anchor-point",
            failed("coordinate pair mismatch", code="coordinate_pair_mismatch"),
            {"check": "geodata.coordinate_pair_equals", "path": "data/derived/anchor.json"},
            {"class": "attested"},
        ))
        order = result.summary()["coordinate_order"]
        self.assertEqual(order["runtime_evidence"],
                         [{"check": "expectation.anchor-point [data/derived/anchor.json]", "status": "failed"}])
        self.assertIn("expectation.anchor-point [data/derived/anchor.json] failed", order["statement"])
        self.assertIn(f"It is not the result of {AXIS_ORDER_CHECK}, whose static limit stands", order["statement"])
        self.assertIn("never reports passed", order["static_limit"])

    def test_only_an_executed_coordinate_pair_check_counts_as_runtime_evidence(self) -> None:
        # Review #139 finding 2: a suffix match on the run name, or a check
        # that never ran, must not become "runtime evidence ... passed".
        not_evidence = [
            CheckRun("expectation.trail_count_vs_coordinate_pair_equals", passed("ok"),
                     {"check": "geodata.row_count"}, {"class": "attested"}),
            CheckRun("expectation.anchor", failed("unsupported check", code="expectation_check_unsupported"),
                     {"check": RUNTIME_COORDINATE_CHECK}, {"class": "invalid"}),
            CheckRun("expectation.anchor-unattested", warning("not attested", code="expectation_unverified"),
                     {"check": RUNTIME_COORDINATE_CHECK}, {"class": "unverified"}),
            CheckRun("expectation.anchor-fast", not_testable("skipped", code="skipped_fast"),
                     {"check": RUNTIME_COORDINATE_CHECK}, {"class": "attested"}),
            CheckRun("custom.coordinate_pair_equals", passed("ok")),
            CheckRun(RUNTIME_COORDINATE_CHECK, not_testable("no reader", code="dependency_missing")),
        ]
        for run in not_evidence:
            result = _real_shape_result()
            result.checks.append(run)
            order = result.summary()["coordinate_order"]
            self.assertEqual(order["runtime_evidence"], [], run.name)
            self.assertIn("no runtime coordinate-order assertion", order["statement"])
            self.assertIsNone(RUNTIME_PASS_CLAIM.search(order["statement"]), run.name)
        result = _real_shape_result()
        result.checks.append(CheckRun(RUNTIME_COORDINATE_CHECK, passed("pair matches"), {"path": "out.geojson"}))
        self.assertEqual(result.summary()["coordinate_order"]["runtime_evidence"],
                         [{"check": f"{RUNTIME_COORDINATE_CHECK} [out.geojson]", "status": "passed"}])

    def test_a_result_of_only_a_static_limit_is_not_said_to_be_unable_to_execute(self) -> None:
        # Review #346 item 5: "none of the 1 applicable checks could execute
        # here" described a static limit as if the environment lacked something.
        result = VerifyResult(project_file=Path("p.yaml"))
        result.checks.append(CheckRun(AXIS_ORDER_CHECK, _axis_order_static_limit(), {"pipeline_path": "pipeline.py"}))
        self.assertEqual(result.status, "not_testable")
        reason = result.summary()["reason"]
        self.assertEqual(reason, "the only applicable check was not testable; static limit by design, "
                                 "not a missing dependency: project.duckdb_axis_order_explicit")
        self.assertNotIn("could", reason)
        self.assertNotIn("execute", reason)
        text = io.StringIO()
        _print_verify(result, verbose=False, stream=text)
        self.assertIn(f"  WHY   {reason}\n", text.getvalue())
        self.assertNotIn("install openmapstack[geo]", text.getvalue())

        result.checks.append(CheckRun("geodata.dataset_crs_is", not_testable("no EPSG", code="crs_undeclared"),
                                      {"path": "x.geojson"}))
        result.checks.append(CheckRun("presentation.browser_qa", not_testable("skipped", code="skipped_fast")))
        self.assertEqual(result.summary()["reason"],
                         "none of the 3 applicable checks was testable; static limit by design, not a missing "
                         "dependency: project.duckdb_axis_order_explicit; skipped by --fast: presentation.browser_qa; "
                         "could not run here: geodata.dataset_crs_is [x.geojson]")
        self.assertEqual(validate_verify_result(result.to_dict()), [])

    def test_unreadable_pipeline_is_not_called_a_static_limit(self) -> None:
        # Review #139 finding 5: only axis_order_ambiguous is the static
        # limit; a pipeline that could not be read keeps its own detail.
        result = VerifyResult(project_file=Path("p.yaml"))
        result.checks.append(CheckRun(AXIS_ORDER_CHECK, not_testable(
            "could not inspect pipeline.py: SyntaxError: invalid syntax; static analysis cannot prove axis order",
            code="axis_order_unreadable")))
        item = result.summary()["not_testable"][0]
        self.assertEqual(item["cause"], "not_run_here")
        self.assertEqual(item["explanation"], "could not run here: could not inspect pipeline.py: "
                         "SyntaxError: invalid syntax; static analysis cannot prove axis order")

    def test_every_status_has_a_reason(self) -> None:
        result = VerifyResult(project_file=Path("p.yaml"))
        self.assertEqual(result.summary()["reason"], "no check is applicable to this manifest")
        result.checks.append(CheckRun("a.one", passed("ok")))
        self.assertEqual(result.summary()["reason"], "all 1 applicable checks executed and passed")
        result.checks.append(CheckRun("geodata.dataset_crs_is", not_testable("no EPSG", code="crs_undeclared"), {"path": "x.geojson"}))
        summary = result.summary()
        self.assertEqual(summary["not_testable"][0]["cause"], "not_run_here")
        self.assertEqual(summary["not_testable"][0]["explanation"], "could not run here: no EPSG")
        self.assertNotIn("coordinate_order", summary)
        result.checks.append(CheckRun("a.two", failed("broken")))
        self.assertEqual(result.summary()["reason"], "1 check failed: a.two")
        text = io.StringIO()
        _print_verify(result, verbose=False, stream=text)
        self.assertIn("install openmapstack[geo]", text.getvalue())


class RunOutputParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="openmapstack-run-output-")
        cls.project = Path(cls.tmp.name) / "river-crossings"
        cls.project.mkdir()
        build_gated_project(cls.project)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def test_run_output_writes_the_same_document_json_prints(self) -> None:
        output = Path(self.tmp.name) / "dry-run" / "run.json"
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = main(["run", str(self.project / "project.yaml"), "--dry-run", "--json", "--output", str(output)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.read_text(encoding="utf-8")), json.loads(stdout.getvalue()))
        self.assertEqual(json.loads(stdout.getvalue())["phase"], "dry_run")
        self.assertEqual(list(output.parent.iterdir()), [output])  # no partial file left behind

    def test_run_output_without_json_writes_the_result_and_says_so(self) -> None:
        output = Path(self.tmp.name) / "text" / "run.json"
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = main(["run", str(self.project / "project.yaml"), "--output", str(output)])
        self.assertEqual(code, 0)
        payload = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema"], "openmapstack-run-result/v1")
        self.assertEqual(payload["phase"], "complete")
        self.assertIn(f"Wrote {output}", stdout.getvalue())

    def test_run_output_records_a_failing_pipeline(self) -> None:
        # Review #346 item 4: the failed-pipeline path writes --output too.
        for mode in (["--json"], []):
            output = Path(self.tmp.name) / "failed" / f"run{len(mode)}.json"
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"OMS_TEST_FAIL": "1"}), redirect_stdout(stdout), redirect_stderr(stderr):
                code = main(["run", str(self.project / "project.yaml"), *mode, "--output", str(output)])
            self.assertEqual(code, 1, mode)
            payload = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual((payload["status"], payload["phase"], payload["returncode"]), ("failed", "execute", 3))
            if mode:
                self.assertEqual(payload, json.loads(stdout.getvalue()))
                self.assertEqual(payload["stderr"], "simulated failure\n")
            else:
                self.assertIn("Pipeline failed with exit code 3.", stderr.getvalue())
                self.assertIn(f"Wrote {output}", stdout.getvalue())

    def test_run_output_records_a_preflight_failure(self) -> None:
        output = Path(self.tmp.name) / "preflight" / "run.json"
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = main(["run", str(Path(self.tmp.name) / "absent" / "project.yaml"), "--json", "--output", str(output)])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output.read_text(encoding="utf-8")), json.loads(stdout.getvalue()))


if __name__ == "__main__":
    unittest.main()
