"""The Claude Code workflows admit the team's GitHub App and no other bot."""

from __future__ import annotations

from pathlib import Path
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout

import yaml


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
TEAM_BOT = "trigonaut-agentic-team"


def allowed_bots(value):
    """Normalise an allowed_bots input the way claude-code-action does."""
    return {bot.strip().lower().removesuffix("[bot]") for bot in str(value or "").split(",") if bot.strip()}


def claude_steps(workflows=WORKFLOWS):
    for path in sorted(workflows.glob("*.yml")):
        for job_name, job in (yaml.safe_load(path.read_text(encoding="utf-8")).get("jobs") or {}).items():
            for step in job.get("steps") or []:
                if str(step.get("uses", "")).startswith("anthropics/claude-code-action@"):
                    yield path.name, job_name, step.get("with") or {}


class ClaudeWorkflowBotTests(unittest.TestCase):
    def test_review_admits_the_team_bot_by_name(self):
        review = [w for name, job, w in claude_steps() if (name, job) == ("claude-code-review.yml", "claude-review")]
        self.assertEqual(len(review), 1)
        self.assertEqual(allowed_bots(review[0].get("allowed_bots")), {TEAM_BOT})

    def test_no_claude_workflow_admits_any_other_bot(self):
        steps = list(claude_steps())
        self.assertGreaterEqual(len(steps), 2, "claude.yml and claude-code-review.yml")
        for name, job, inputs in steps:
            with self.subTest(workflow=name, job=job):
                self.assertLessEqual(allowed_bots(inputs.get("allowed_bots")), {TEAM_BOT})

    def test_normalisation_matches_the_action(self):
        self.assertEqual(allowed_bots(" Trigonaut-Agentic-Team[bot] ,"), {TEAM_BOT})
        self.assertEqual(allowed_bots(""), set())
        self.assertFalse(allowed_bots("*") <= {TEAM_BOT})
        self.assertFalse(allowed_bots(f"{TEAM_BOT},dependabot") <= {TEAM_BOT})


# The plugin command's own allowed-tools (code-review@claude-code-plugins, commands/code-review.md).
COMMAND_TOOLS = {"Bash(gh issue view:*)", "Bash(gh search:*)", "Bash(gh issue list:*)", "Bash(gh pr comment:*)",
                 "Bash(gh pr diff:*)", "Bash(gh pr view:*)", "Bash(gh pr list:*)",
                 "mcp__github_inline_comment__create_inline_comment"}


def review_workflow():
    return yaml.safe_load((WORKFLOWS / "claude-code-review.yml").read_text(encoding="utf-8"))


class ReviewOnRequestTests(unittest.TestCase):
    """Owner's ruling on #211: a full review runs only when the claude-review label asks for it."""

    def setUp(self):
        self.workflow = review_workflow()
        self.job = self.workflow["jobs"]["claude-review"]
        self.inputs = next(w for name, job, w in claude_steps() if (name, job) == ("claude-code-review.yml", "claude-review"))

    def test_only_the_label_event_starts_it_and_no_push_does(self):
        # PyYAML reads the key `on` as True.
        triggers = self.workflow.get("on", self.workflow.get(True))
        self.assertEqual(triggers, {"pull_request": {"types": ["labeled"]}})
        condition = " ".join(self.job["if"].split())
        self.assertIn("github.event.label.name == 'claude-review'", condition)
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", condition)

    def test_the_command_runs_as_written_with_its_tools_and_subagents(self):
        prompt = " ".join(self.inputs["prompt"].split())
        self.assertTrue(prompt.startswith("/code-review:code-review --comment ${{ github.repository }}/pull/"))
        allowed = self.inputs["claude_args"].split('"')[1].split(",")
        self.assertEqual(set(allowed) - {"Task", "Agent"}, COMMAND_TOOLS)
        self.assertIn("Task", allowed)

    def test_a_second_request_is_not_stopped_by_an_earlier_comment(self):
        prompt = " ".join(self.inputs["prompt"].split())
        self.assertIn("do not stop because Claude has already commented on this pull request", prompt)
        header = (WORKFLOWS / "claude-code-review.yml").read_text(encoding="utf-8")
        self.assertIn("remove the label\n# and add it again", header)

    def test_the_workflow_token_only_reads(self):
        self.assertEqual(self.job["permissions"],
                         {"contents": "read", "pull-requests": "read", "issues": "read", "id-token": "write"})

    def test_the_log_step_runs_after_any_result_and_reads_the_execution_file(self):
        step = self.job["steps"][-1]
        self.assertEqual(step["if"], "always()")
        self.assertEqual(step["run"], 'python3 scripts/ci/review_summary.py "$EXECUTION_FILE"')
        self.assertIn("steps.claude-review.outputs.execution_file", step["env"]["EXECUTION_FILE"])


def summary_script():
    spec = importlib.util.spec_from_file_location("review_summary", WORKFLOWS.parents[1] / "scripts/ci/review_summary.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReviewSummaryTests(unittest.TestCase):
    SECRET = "token-like text the log must never show"

    def execution(self):
        return [
            {"type": "system", "subtype": "init", "model": "claude-sonnet-5-5"},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": self.SECRET},
                {"type": "tool_use", "name": "Task", "input": {"prompt": self.SECRET}},
                {"type": "tool_use", "name": "Bash", "input": {"command": "gh pr diff 1 # " + self.SECRET}}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Task", "input": {}}]}},
            {"type": "result", "subtype": "success", "num_turns": 7, "duration_ms": 61000, "total_cost_usd": 0.91,
             "permission_denials": [{"tool_name": "WebFetch", "tool_use_id": "x", "tool_input": {"url": self.SECRET}}],
             "modelUsage": {"claude-opus-5-5": {"inputTokens": 1}, "claude-sonnet-5-5": {"inputTokens": 2}}},
        ]

    def run_script(self, content):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "claude-execution-output.json"
            path.write_text(content, encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = summary_script().main([str(path)])
        return code, out.getvalue()

    def test_names_counts_models_and_cost_and_nothing_else(self):
        code, out = self.run_script(json.dumps(self.execution()))
        self.assertEqual(code, 0)
        self.assertIn('tools_called: {"Bash": 1, "Task": 2}', out)
        self.assertIn('tools_denied: {"WebFetch": 1}', out)
        self.assertIn('models: ["claude-opus-5-5", "claude-sonnet-5-5"]', out)
        self.assertIn("reported_cost_usd: 0.91", out)
        self.assertNotIn(self.SECRET, out)
        self.assertNotIn("gh pr diff", out)

    def test_one_message_per_line_is_read_too(self):
        code, out = self.run_script("\n".join(json.dumps(item) for item in self.execution()))
        self.assertEqual(code, 0)
        self.assertIn('"Task": 2', out)

    def test_no_execution_file_means_no_review_and_fails_the_check(self):
        # The action skips, and its own step passes, when the workflow file differs from
        # the default branch's; without this a skipped review would show as a green check.
        out = io.StringIO()
        with redirect_stdout(out):
            code = summary_script().main(["/nonexistent/claude-execution-output.json"])
        self.assertEqual(code, 1)
        self.assertIn("No review ran", out.getvalue())


if __name__ == "__main__":
    unittest.main()
