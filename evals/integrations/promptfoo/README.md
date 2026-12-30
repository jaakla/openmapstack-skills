# Promptfoo integration for OpenMapStack skills

Evaluate OpenMapStack skills on OpenAI models with [Promptfoo](https://www.promptfoo.dev/docs/guides/test-agent-skills/), grade each trial workspace with OpenMapStack's authoritative deterministic checks (`openmapstack-check-api/v1`), and inspect results either as:

- a **side-by-side interactive map comparison** (`compare/index.html`, with live MapLibre/Leaflet iframes and full-screen 2-up compare),
- a **zero-iframe full-text result matrix** (`compare/matrix.html`, hiding noisy path columns and showing full responses + failed check summaries), or
- Promptfoo's standard web UI (`npx promptfoo view`).

> **Boundary:** OpenMapStack's canonical contract/mutation/release-trial runner remains `evals/run.py`, and generic benchmark governance belongs to OpenMapBench ([docs/openmapbench-interop.md](../../../docs/openmapbench-interop.md)). This directory is an optional Promptfoo integration for interactive side-by-side skill experimentation and visual map comparison.

## Files

| File | Purpose |
|---|---|
| `prepare_workspaces.py` | Stages isolated `with-skill/` (`.agents/skills/` via `openmapstack skill-snapshot`) and `plain/` (no skill) workspaces, an isolated `codex-home/` (preserving `~/.codex/auth.json` via symlink for `codex login` without exposing `~/.codex/skills/`), an empty `isolated-home/` (preventing Codex from discovering global `~/.agents/skills/` in `plain` runs), independent reference dashboards, and `tests.yaml` with resolved absolute paths under `evals/results/promptfoo/workspaces/`. |
| `promptfooconfig.yaml` | Evaluates OpenAI models via Promptfoo's native **Codex SDK** provider (`openai:codex-sdk`, `copy_working_dir: copy`, `sandbox_mode: workspace-write`), comparing `OpenMapStack` vs `Plain (no skill)` arms across `gpt-6.3-astra` and `gpt-6.2-sol` (`model_reasoning_effort: medium`). |
| `promptfooconfig.openai-api.yaml` | Evaluates direct OpenAI API models (`/v1/chat/completions`, or OpenRouter via `OPENAI_BASE_URL`) through OpenMapStack's Bubblewrap-sandboxed tool-use loop (`providers/openai_agent_provider.py`), without `@openai/codex-sdk`. |
| `promptfooconfig.smoke.yaml` | Zero-cost local smoke config using `providers/fixture_provider.py` to test Promptfoo grading, artifact capture, and both comparison views offline. |
| `assert_openmapstack.py` | Promptfoo Python assertions: runs OpenMapStack's deterministic checks (`not_testable` is never counted as `passed`), checks interactive dashboard & basemap presence (raster and vector MapLibre/Leaflet), checks skill-routing telemetry, and captures `dashboard.html`, static web assets, `data/derived/*.geojson`, and `project.yaml` before `copy_working_dir` cleans up the temporary workspace. |
| `render_map_comparison.py` | Joins Promptfoo's `results.json` with captured workspaces and generates both `index.html` (interactive side-by-side maps + 2-up modal + GeoJSON tables) and `matrix.html` (lightweight no-map full-text matrix), with an optional `--serve` HTTP server. |

## Prerequisites

- **Python 3.10+** with OpenMapStack dev dependencies:
  ```bash
  python3 -m pip install -r evals/requirements.txt
  python3 -m pip install -e .
  ```
  If using a virtual environment such as `.venv`, pass both:
  - `PROMPTFOO_PYTHON="$PWD/.venv/bin/python3"` (so Promptfoo runs Python assertions/providers with DuckDB and `openmapstack`), and
  - `PATH="$PWD/.venv/bin:$PATH"` (so Codex shell commands find `.venv`'s `openmapstack` and `duckdb`).
- **Node.js 20+** and Promptfoo + Codex SDK:
  ```bash
  npm install --save-dev promptfoo @openai/codex-sdk
  ```
  (Note: `node_modules/` is gitignored; keep root `package.json`/`package-lock.json` uncommitted or install in a scratch directory if you prefer a clean working tree.)
- **Authentication (pick one):**
  - **ChatGPT sign-in (`codex login`):** Run `codex login` and ensure `OPENAI_API_KEY` / `CODEX_API_KEY` are unset. `prepare_workspaces.py` symlinks `~/.codex/auth.json` into the isolated `codex-home/` automatically.
  - **OpenAI API key:** `export OPENAI_API_KEY=sk-...` (billed separately from ChatGPT subscriptions).

## Quickstart 1: Zero-cost offline smoke test

Verify the Promptfoo config, OpenMapStack grading, and both HTML views (`index.html` + `matrix.html`) with zero API spend:

```bash
.venv/bin/python3 evals/integrations/promptfoo/prepare_workspaces.py --case 001-basic-spatial-analysis

PROMPTFOO_PYTHON="$PWD/.venv/bin/python3" \
OPENMAPSTACK_PF_RUN_ID=smoke-demo \
  npx promptfoo eval \
  -c evals/integrations/promptfoo/promptfooconfig.smoke.yaml \
  --no-cache -j 1 \
  -o evals/results/promptfoo/smoke-demo/results.json

.venv/bin/python3 evals/integrations/promptfoo/render_map_comparison.py \
  evals/results/promptfoo/smoke-demo/results.json \
  --captures evals/results/promptfoo/smoke-demo/captures \
  --workspaces evals/results/promptfoo/workspaces \
  --out evals/results/promptfoo/smoke-demo/compare \
  --serve
```

Open:
- `http://127.0.0.1:8787/` — side-by-side interactive maps (Reference vs Healthy vs Missing Basemap vs Scenario Road)
- `http://127.0.0.1:8787/matrix.html` — lightweight full-text result matrix (no iframes)

## Quickstart 2: OpenAI models via Codex SDK (`promptfooconfig.yaml`)

1. Stage isolated workspaces, reference dashboards, and `tests.yaml`:
   ```bash
   .venv/bin/python3 evals/integrations/promptfoo/prepare_workspaces.py
   ```
   Pass repeatable `--case <id>` flags to stage a different subset of live cases from `evals/cases/`.

2. Adjust models or `model_reasoning_effort` (`low`, `medium`, `high`, `xhigh`, `max`, `ultra`) in `promptfooconfig.yaml` if desired (defaults: `gpt-6.3-astra` and `gpt-6.2-sol` at `medium`).

3. Run the evaluation (use `--filter-providers` / `--filter-first-n` for smaller subsets):
   ```bash
   PATH="$PWD/.venv/bin:$PATH" \
   PROMPTFOO_PYTHON="$PWD/.venv/bin/python3" \
   OPENMAPSTACK_PF_RUN_ID=gpt63-matrix \
     npx promptfoo eval \
     -c evals/integrations/promptfoo/promptfooconfig.yaml \
     --no-cache -j 1 \
     -o evals/results/promptfoo/gpt63-matrix/results.json
   ```
   Example targeted subset (only `gpt-6.3-astra`, first case only):
   ```bash
   PATH="$PWD/.venv/bin:$PATH" \
   PROMPTFOO_PYTHON="$PWD/.venv/bin/python3" \
   OPENMAPSTACK_PF_RUN_ID=gpt63-astra-001 \
     npx promptfoo eval \
     -c evals/integrations/promptfoo/promptfooconfig.yaml \
     --filter-providers "gpt-6\.3-astra" \
     --filter-first-n 1 \
     --no-cache -j 1 \
     -o evals/results/promptfoo/gpt63-astra-001/results.json
   ```

4. Build and serve the visual map comparison + full-text matrix:
   ```bash
   .venv/bin/python3 evals/integrations/promptfoo/render_map_comparison.py \
     evals/results/promptfoo/gpt63-matrix/results.json \
     --captures evals/results/promptfoo/gpt63-matrix/captures \
     --workspaces evals/results/promptfoo/workspaces \
     --out evals/results/promptfoo/gpt63-matrix/compare \
     --serve
   ```
   - Interactive map grid: `http://127.0.0.1:8787/index.html`
   - Full-text no-map matrix: `http://127.0.0.1:8787/matrix.html`

5. Or inspect in Promptfoo's standard web UI (`http://localhost:15500`):
   ```bash
   npx promptfoo view
   ```
   Use **Columns** in the toolbar to hide `with_skill_dir`, `plain_dir`, `codex_home`, `isolated_home`, and `sessionId`, and **Table Settings → Rendering** to toggle Markdown rendering.

## Quickstart 3: Direct OpenAI API models (`promptfooconfig.openai-api.yaml`)

Evaluate plain OpenAI API models (or OpenRouter endpoints) inside OpenMapStack's Bubblewrap tool-use harness without `@openai/codex-sdk`:

```bash
export OPENAI_API_KEY=sk-...
# Optional: export OPENAI_BASE_URL=https://openrouter.ai/api/v1
.venv/bin/python3 evals/integrations/promptfoo/prepare_workspaces.py

PROMPTFOO_PYTHON="$PWD/.venv/bin/python3" \
OPENMAPSTACK_PF_RUN_ID=openai-api-run \
  npx promptfoo eval \
  -c evals/integrations/promptfoo/promptfooconfig.openai-api.yaml \
  --no-cache -j 1 \
  -o evals/results/promptfoo/openai-api-run/results.json
```

Then run `render_map_comparison.py` on `evals/results/promptfoo/openai-api-run/results.json` as above.

## Notes & Troubleshooting

- **`CODEX_HOME` and `HOME` isolation:** Promptfoo does not resolve relative paths inside `cli_env` when `copy_working_dir: copy` runs Codex in a temporary directory. Always run `prepare_workspaces.py` first so `evals/results/promptfoo/workspaces/tests.yaml` supplies absolute paths for `codex_home` and `isolated_home`.
- **Clean-rerun & PyQGIS checks:** Checks requiring OpenMapStack's separate clean-rerun sandbox (`$RERUN`) or missing optional runtimes (such as PyQGIS/Playwright) are recorded as `not_testable`, never `passed`. Use `evals/run.py` for full release-gate certification.
- **Unit tests:** Run `.venv/bin/python3 -m unittest tests/test_promptfoo_integration.py -v`.
