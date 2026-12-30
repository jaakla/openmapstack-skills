"""Zero-cost deterministic fixture provider for Promptfoo smoke tests.

Runs an OpenMapStack fixture generator (for example ``reference_pipeline/gen.py``)
into a fresh temporary workspace and returns its path in ``metadata.workingDir``
just like ``openai:codex-sdk`` with ``copy_working_dir: true``. This lets you
verify the Promptfoo config, OpenMapStack grader, and interactive map comparison
dashboard locally without making any paid API calls.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]


def call_api(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    config = options.get("config") or {}
    vars_map = context.get("vars") or {}
    case_id = str(config.get("case_id") or vars_map.get("case_id") or "001-basic-spatial-analysis")
    break_mode = config.get("break_mode")
    arm = str(config.get("arm") or "reference")
    simulate_skill = bool(config.get("simulate_skill_used", arm == "with-skill"))

    temp_root = Path(tempfile.mkdtemp(prefix=f"pf-fixture-{case_id}-"))
    workspace = temp_root / "project"

    gen_script = ROOT / "evals/fixtures/reference_pipeline/gen.py"
    cmd = [sys.executable, str(gen_script), str(workspace)]
    if break_mode:
        cmd.extend(["--break", str(break_mode)])
    if config.get("no_override"):
        cmd.append("--no-override")
    if config.get("scenario_road"):
        cmd.append("--scenario-road")

    proc = subprocess.run(
        cmd,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        shutil.rmtree(temp_root, ignore_errors=True)
        return {
            "error": f"Fixture generator failed (rc={proc.returncode}): {proc.stderr or proc.stdout}",
        }

    # Include synthetic tool-call metadata so skill-routing assertions can be
    # exercised in zero-cost smoke runs.
    tool_calls: list[dict[str, Any]] = []
    if simulate_skill:
        tool_calls.append(
            {
                "name": "Skill",
                "arguments": {"skill": "open-map-stack"},
            }
        )

    dashboard = workspace / "dashboard.html"
    summary_lines = [
        f"Generated deterministic fixture project for {case_id} (arm={arm}, break_mode={break_mode or 'none'}).",
        f"Workspace: {workspace}",
        f"Dashboard present: {dashboard.is_file()}",
    ]
    return {
        "output": "\n".join(summary_lines),
        "tokenUsage": {"total": 0, "prompt": 0, "completion": 0},
        "cost": 0.0,
        "metadata": {
            "workingDir": str(workspace),
            "tempRoot": str(temp_root),
            "arm": arm,
            "caseId": case_id,
            "breakMode": break_mode,
            "toolCalls": tool_calls,
            "skillsUsed": ["open-map-stack"] if simulate_skill else [],
            "cleanupAfterAssert": True,
            "providerMode": "fixture_smoke",
            "promptPreview": prompt[:160],
            "envRunId": os.environ.get("OPENMAPSTACK_PF_RUN_ID"),
        },
    }
