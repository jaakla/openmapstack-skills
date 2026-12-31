"""Custom Promptfoo Python provider driving OpenAI API models via OpenMapStack's
Bubblewrap-sandboxed tool-use agent loop (`evals/adapters/openai_compatible.py`).

Use this provider when you want to evaluate OpenAI (or OpenRouter / vLLM) models
directly over `/v1/chat/completions` inside Promptfoo — without requiring the
Codex CLI or `@openai/codex-sdk` npm package.

Environment variables:
  OPENAI_API_KEY (or OPENAI_COMPATIBLE_API_KEY)
  OPENAI_BASE_URL (default: https://api.openai.com/v1)
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.adapters.openai_compatible import OpenaiCompatibleAdapter  # noqa: E402
from openmapstack.collection import collection_skill_names  # noqa: E402


def skills_read(events: list[Any], root: Path = ROOT) -> list[str]:
    """Collection skills whose `SKILL.md` a recorded tool event names, in first-read order."""
    skills_used: list[str] = []
    names = collection_skill_names(root)
    for event in events:
        text = str(event)
        for skill_name in names:
            if f"{skill_name}/SKILL.md" in text and skill_name not in skills_used:
                skills_used.append(skill_name)
    return skills_used


def _resolve_working_dir(raw_path: str) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path
    # Resolve relative to evals/integrations/promptfoo/ first, then repo root.
    pf_dir = Path(__file__).resolve().parents[1]
    candidate = (pf_dir / path).resolve()
    if candidate.exists():
        return candidate
    return (ROOT / path).resolve()


def call_api(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    config = options.get("config") or {}
    vars_map = context.get("vars") or {}
    model = str(config.get("model") or os.environ.get("OPENAI_COMPATIBLE_MODEL") or "gpt-6.3-astra")
    base_url = str(
        config.get("base_url")
        or os.environ.get("OPENAI_BASE_URL")
        or os.environ.get("OPENAI_COMPATIBLE_BASE_URL")
        or "https://api.openai.com/v1"
    )
    api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("OPENAI_COMPATIBLE_API_KEY")
    if not api_key:
        return {"error": "Set OPENAI_API_KEY (or OPENAI_COMPATIBLE_API_KEY) before running."}

    arm = str(config.get("arm") or "with-skill")
    working_dir_raw = str(
        config.get("working_dir")
        or (vars_map.get("with_skill_dir") if arm == "with-skill" else vars_map.get("plain_dir"))
        or ""
    )
    if not working_dir_raw:
        return {"error": "Provider config requires working_dir (or test vars with_skill_dir/plain_dir)."}
    source_dir = _resolve_working_dir(working_dir_raw)
    if not source_dir.is_dir():
        return {
            "error": (
                f"Prepared workspace not found: {source_dir}. "
                "Run `python3 evals/integrations/promptfoo/prepare_workspaces.py` first."
            )
        }

    timeout_s = int(config.get("timeout_s") or 600)
    temp_root = Path(tempfile.mkdtemp(prefix=f"pf-oai-{arm}-"))
    workspace = temp_root / "project"
    shutil.copytree(source_dir, workspace)

    # If the staged workspace contains .agents/skills/, expose it via the
    # read-only benchmark-context directory that OpenaiCompatibleAdapter mounts.
    staged_skills = workspace / ".agents" / "skills"
    full_prompt = prompt
    if arm == "with-skill" and staged_skills.is_dir():
        guidance_dir = temp_root / "benchmark-context" / "openmapstack"
        shutil.copytree(staged_skills, guidance_dir)
        # Keep .agents/skills inside workspace as well so relative references work,
        # and direct the model to follow the staged OpenMapStack skills.
        full_prompt = (
            "You have OpenMapStack skills installed under `.agents/skills/` "
            "(and read-only in `benchmark-context/openmapstack/`). "
            "Read the relevant `SKILL.md` and referenced guides before planning or writing files, "
            "and follow their reproducibility, provenance, CRS, validation, and interactive dashboard rules.\n\n"
            + prompt
        )

    prev_env = {
        "OPENAI_COMPATIBLE_BASE_URL": os.environ.get("OPENAI_COMPATIBLE_BASE_URL"),
        "OPENAI_COMPATIBLE_API_KEY": os.environ.get("OPENAI_COMPATIBLE_API_KEY"),
        "OPENAI_COMPATIBLE_MODEL": os.environ.get("OPENAI_COMPATIBLE_MODEL"),
    }
    try:
        os.environ["OPENAI_COMPATIBLE_BASE_URL"] = base_url
        os.environ["OPENAI_COMPATIBLE_API_KEY"] = api_key
        os.environ["OPENAI_COMPATIBLE_MODEL"] = model
        adapter = OpenaiCompatibleAdapter()
        run = adapter.run(
            prompt=full_prompt,
            workspace=workspace,
            timeout_s=timeout_s,
            model=model,
        )
    finally:
        for key, value in prev_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    skills_used = skills_read(run.events or [])

    usage = run.usage or {}
    token_usage = {
        "prompt": int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0),
        "completion": int(usage.get("output_tokens") or usage.get("completion_tokens") or 0),
        "total": int(usage.get("total_tokens") or 0),
    }

    result: dict[str, Any] = {
        "output": run.final_message or run.stdout or "",
        "tokenUsage": token_usage,
        "metadata": {
            "workingDir": str(workspace),
            "tempRoot": str(temp_root),
            "arm": arm,
            "model": run.model or model,
            "baseUrl": base_url,
            "durationS": run.duration_s,
            "skillsUsed": skills_used,
            "agentSuccess": run.success,
            "cleanupAfterAssert": True,
            "providerMode": "openai_compatible_adapter",
        },
    }
    if not run.success:
        result["error"] = run.stderr or f"OpenaiCompatibleAdapter failed (rc={run.returncode})"
    return result
