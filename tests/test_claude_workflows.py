"""The Claude Code workflows admit the team's GitHub App and no other bot."""

from __future__ import annotations

from pathlib import Path
import unittest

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


if __name__ == "__main__":
    unittest.main()
