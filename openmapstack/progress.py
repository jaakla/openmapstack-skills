"""Live progress for long CLI operations such as ``verify --rerun``.

A clean rerun can run a pipeline for many minutes with nothing to show. A
caller that cannot tell a slow pipeline from a hung one kills it, or waits
forever. ``Progress`` writes one line per phase change, one when the pipeline
names its active step, a heartbeat in a quiet phase, and a final status line.

Progress never goes to stdout: ``--json`` on stdout stays one parseable
document. It goes to stderr, or to a file a blocking caller reads, or nowhere.

A pipeline names its active step by writing a line ``openmapstack-step: <id>``
to stdout or stderr. When ``<id>`` is a ``processing.steps`` id the line also
gives its position in the manifest. The manifest alone cannot say which step is
running; without a marker the progress says that the pipeline reports no step.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Callable, Sequence, TextIO

# The longest silence a caller sees is HEARTBEAT_S + POLL_S: the ticker looks
# at the clock every POLL_S seconds and emits once HEARTBEAT_S have passed
# since the last line. Issue #139 requires a line at least every 30 seconds.
HEARTBEAT_S = 20.0
POLL_S = 1.0
MAX_SILENCE_S = 30.0

STEP_MARKER = re.compile(r"^\s*openmapstack-step:\s*(\S(?:.*\S)?)\s*$")


def step_from_line(line: str) -> str | None:
    """The step id a pipeline output line names, or ``None``."""
    match = STEP_MARKER.match(line)
    return match.group(1) if match else None


def _duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, secs = divmod(int(round(seconds)), 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m{secs:02d}s"


class Progress:
    """Phase, step, heartbeat and final-status lines for one command.

    ``stream=None`` is silent but still tracks the phase, so the final status
    can be computed the same way. ``clock``, ``heartbeat_s`` and ``poll_s`` are
    injectable so tests can drive the heartbeat without waiting.
    """

    def __init__(
        self,
        stream: TextIO | None = None,
        *,
        label: str = "verify",
        clock: Callable[[], float] = time.monotonic,
        heartbeat_s: float = HEARTBEAT_S,
        poll_s: float = POLL_S,
    ) -> None:
        self.stream = stream
        self.label = label
        self.clock = clock
        self.heartbeat_s = heartbeat_s
        self.poll_s = poll_s
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.started = clock()
        self._last_line = self.started
        self._phase_started = self.started
        self._last_output: float | None = None
        self.phase_name = "starting"
        self.step: str | None = None
        self.manifest_steps: list[str] = []
        self.failure: str | None = None
        self.ticks = 0
        self.lines: int = 0

    # -- output -----------------------------------------------------------
    def emit(self, text: str) -> None:
        with self._lock:
            now = self.clock()
            self._last_line = now
            if self.stream is None:
                return
            self.lines += 1
            try:
                self.stream.write(f"openmapstack {self.label} [{_duration(now - self.started)}] {text}\n")
                self.stream.flush()
            except (OSError, ValueError):
                # A closed or broken progress stream must never fail the command.
                self.stream = None

    # -- state changes ----------------------------------------------------
    def phase(self, name: str, detail: str | None = None) -> None:
        with self._lock:
            self.phase_name = name
            self.step = None
            self._phase_started = self.clock()
            self._last_output = None
            self.emit(f"{name}: {detail}" if detail else name)

    def set_manifest_steps(self, steps: Sequence[str]) -> None:
        with self._lock:
            self.manifest_steps = [step for step in steps if isinstance(step, str)]

    def _step_text(self, step: str) -> str:
        if step in self.manifest_steps:
            position = self.manifest_steps.index(step) + 1
            return (f"step {step} ({position} of {len(self.manifest_steps)} in processing.steps; "
                    "named by the pipeline)")
        return f"step {step} (named by the pipeline; not a processing.steps id)"

    def set_step(self, step: str) -> None:
        with self._lock:
            if step == self.step:
                return
            self.step = step
            self.emit(f"{self.phase_name}: {self._step_text(step)}")

    def output_seen(self) -> None:
        with self._lock:
            self._last_output = self.clock()

    def pipeline_line(self, line: str) -> None:
        """Record one line of pipeline output; a step marker names the step."""
        self.output_seen()
        step = step_from_line(line)
        if step is not None:
            self.set_step(step)

    def note_failure(self, text: str) -> None:
        with self._lock:
            if self.failure is None:
                self.failure = f"{text} (in phase {self.phase_name})"

    # -- heartbeat --------------------------------------------------------
    def tick(self) -> bool:
        """Emit a heartbeat when the phase has been quiet for ``heartbeat_s``."""
        with self._lock:
            self.ticks += 1
            now = self.clock()
            if now - self._last_line < self.heartbeat_s:
                return False
            parts = [f"still {self.phase_name}"]
            if self.step:
                parts.append(f"at {self._step_text(self.step)}")
            elif self.phase_name == "running pipeline":
                listed = f"; processing.steps lists {len(self.manifest_steps)}" if self.manifest_steps else ""
                parts.append(f"(the pipeline names no step{listed})")
            parts.append(f"for {_duration(now - self._phase_started)}")
            text = " ".join(parts)
            if self.phase_name == "running pipeline":
                if self._last_output is None:
                    text += "; no pipeline output yet"
                else:
                    text += f"; last pipeline output {_duration(now - self._last_output)} ago"
            self.emit(text)
            return True

    def _run_ticker(self) -> None:
        while not self._stop.wait(self.poll_s):
            self.tick()

    def start(self) -> "Progress":
        if self.stream is not None and self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run_ticker, name="openmapstack-progress", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(self.poll_s, 0.1) * 5)

    # -- final status -----------------------------------------------------
    def finish(self, outcome: str, *, exit_code: int | None = None, detail: str | None = None) -> str:
        """Stop the heartbeat and write the last phase, duration and outcome."""
        self.stop()
        with self._lock:
            duration = _duration(self.clock() - self.started)
            text = f"finished: {outcome}"
            if exit_code is not None:
                text += f" (exit {exit_code})"
            text += f"; last phase: {self.phase_name}"
            if self.step:
                text += f", {self.step}"
            text += f"; duration {duration}"
            if self.failure:
                text += f"; {self.failure}"
            if detail:
                text += f"; {detail}"
            self.emit(text)
            return text

    def __enter__(self) -> "Progress":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


class NullProgress(Progress):
    """Silent progress for callers that pass none (evals, library use)."""

    def __init__(self) -> None:
        super().__init__(None)


def ensure(progress: Progress | None) -> Progress:
    return progress if progress is not None else NullProgress()
