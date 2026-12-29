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

    def test_a_request_overrides_the_automated_and_trivial_stops_but_not_closed_or_draft(self):
        prompt = " ".join(self.inputs["prompt"].split())
        self.assertIn("because the pull request was opened by an App or is otherwise automated", prompt)
        self.assertIn("or because the change looks trivial or obviously correct", prompt)
        self.assertIn("Stop in step 1 only if the pull request is closed or a draft.", prompt)

    def test_the_prompt_says_to_launch_the_named_agents(self):
        # Test run 1 on #278: the main agent did the whole command itself.
        prompt = " ".join(self.inputs["prompt"].split())
        self.assertIn("launch every agent that a step names with the subagent tool and with the model that step names",
                      prompt)
        self.assertIn("do not do an agent's work in the main conversation", prompt)
        self.assertNotIn("--model", self.inputs["claude_args"])
        header = (WORKFLOWS / "claude-code-review.yml").read_text(encoding="utf-8")
        self.assertIn("remove the label\n# and add it again", header)

    def test_subagents_run_in_the_foreground(self):
        # Test run 2 on #278, without it: the main agent launched one agent, called ScheduleWakeup and ended
        # its turn, and nothing after step 1 ran. Run 3, with it, ran the command as written.
        settings = json.loads(self.inputs["settings"])
        self.assertEqual(settings, {"env": {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"}})

    def test_a_one_shot_review_is_not_offered_scheduling_background_or_write_tools(self):
        args = self.inputs["claude_args"]
        self.assertEqual(args.count("--disallowedTools"), 1)
        disallowed = set(args.split("--disallowedTools", 1)[1].split('"')[1].split(","))
        ruled = {"ScheduleWakeup", "Monitor", "CronCreate", "CronDelete", "CronList", "RemoteTrigger", "Workflow",
                 "PushNotification", "SendMessage"}
        self.assertLessEqual(ruled, disallowed)
        needed = {"Task", "Agent", "Bash", "Read", "Skill", "ToolSearch", "mcp__github_inline_comment__create_inline_comment"}
        self.assertFalse(disallowed & needed)
        # Every tool test run 2 was offered is either kept or disallowed.
        offered_in_run_2 = {"Bash", "CronCreate", "CronDelete", "CronList", "DesignSync", "Edit", "EnterWorktree",
                            "ExitWorktree", "ListAgents", "Monitor", "NotebookEdit", "PushNotification", "Read",
                            "RemoteTrigger", "ReportFindings", "ScheduleWakeup", "SendMessage", "Skill", "Task",
                            "TaskStop", "ToolSearch", "WebFetch", "WebSearch", "Workflow", "Write",
                            "mcp__github_inline_comment__create_inline_comment"}
        self.assertEqual(offered_in_run_2 - needed, disallowed)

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
    INLINE = "mcp__github_inline_comment__create_inline_comment"

    def execution(self, post=None, subagent="Agent", subtype="success", is_error=False, denied=(), failed=(),
                  parent=None):
        """A complete review; each argument takes one condition away."""
        post = post or {"id": "p1", "name": self.INLINE, "input": {"body": self.SECRET, "confirmed": True}}
        return [
            {"type": "system", "subtype": "init", "model": "claude-sonnet-5-5", "cwd": self.SECRET,
             "tools": ["Bash", "ToolSearch", "Agent", self.INLINE]},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": self.SECRET},
                {"type": "tool_use", "id": "t1", "name": subagent, "input": {"prompt": self.SECRET}},
                {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "gh pr diff 1 # " + self.SECRET}}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t2", "name": subagent, "input": {}}]}},
            {"type": "assistant", "parent_tool_use_id": parent, "message": {"content": [dict(post, type="tool_use")]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": i, "is_error": True, "content": self.SECRET} for i in failed]}},
            {"type": "result", "subtype": subtype, "is_error": is_error, "num_turns": 7, "duration_ms": 61000,
             "total_cost_usd": 0.91,
             "permission_denials": [{"tool_name": "WebFetch", "tool_use_id": "x", "tool_input": {"url": self.SECRET}}]
             + [{"tool_name": post["name"], "tool_use_id": i, "tool_input": {"x": self.SECRET}} for i in denied],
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
        self.assertEqual(code, 0, out)
        self.assertIn(f'tools_called: {{"Agent": 2, "Bash": 1, "{self.INLINE}": 1}}', out)
        self.assertIn("The review ran, launched subagents, used Opus and posted to the pull request.", out)
        self.assertIn(f'tools_offered: ["Agent", "Bash", "ToolSearch", "{self.INLINE}"]', out)
        self.assertIn("subagent_tool_offered: true", out)
        self.assertIn('tools_denied: {"WebFetch": 1}', out)
        self.assertIn('models: ["claude-opus-5-5", "claude-sonnet-5-5"]', out)
        self.assertIn("reported_cost_usd: 0.91", out)
        self.assertNotIn(self.SECRET, out)
        self.assertNotIn("gh pr diff", out)

    def test_one_message_per_line_is_read_too(self):
        code, out = self.run_script("\n".join(json.dumps(item) for item in self.execution()))
        self.assertEqual(code, 0, out)
        self.assertIn('"Agent": 2', out)

    def test_a_summary_comment_posted_with_gh_pr_comment_counts(self):
        for command in ("gh pr comment 276 --body " + self.SECRET, "gh pr comment owner/repo/pull/1 -F body.md",
                        "gh pr comment 1 --body-file=- "):
            with self.subTest(command=command[:20]):
                post = {"id": "c1", "name": "Bash", "input": {"command": command}}
                code, out = self.run_script(json.dumps(self.execution(post=post, subagent="Task")))
                self.assertEqual(code, 0, out)
                self.assertNotIn(self.SECRET, out)

    def assert_fails(self, condition, **change):
        code, out = self.run_script(json.dumps(self.execution(**change)))
        self.assertEqual(code, 1, out)
        self.assertIn(f"{condition} failed", out)
        self.assertNotIn(self.SECRET, out)
        return out

    def test_a_run_that_did_not_succeed_fails(self):
        self.assert_fails("run_succeeded", subtype="error_during_execution")
        self.assert_fails("run_succeeded", is_error=True)
        code, out = self.run_script(json.dumps(self.execution()[:-1]))
        self.assertEqual(code, 1)
        self.assertIn("run_succeeded failed", out)

    def test_a_run_without_an_opus_model_fails_and_says_so(self):
        items = self.execution()
        items[-1]["modelUsage"] = {"claude-sonnet-5-5": {"inputTokens": 2}}
        code, out = self.run_script(json.dumps(items))
        self.assertEqual(code, 1, out)
        self.assertIn("No Opus model was used, so the command's bug agents did not run.", out)
        self.assertIn("No complete review: opus_model_used failed.", out)

    def test_the_offered_tools_say_whether_the_subagent_tool_was_there(self):
        items = self.execution()
        items[0]["tools"] = ["Bash", "ToolSearch"]
        code, out = self.run_script(json.dumps(items))
        self.assertIn("subagent_tool_offered: false", out)
        del items[0]["tools"]
        code, out = self.run_script(json.dumps(items))
        self.assertIn("tools_offered: null", out)
        self.assertIn("subagent_tool_offered: null", out)

    def test_a_run_without_subagents_fails(self):
        out = self.assert_fails("subagents_launched", subagent="Read")
        self.assertNotIn("posted_to_pull_request failed", out)

    def test_a_refused_bash_call_names_its_program_and_nothing_after_it(self):
        items = self.execution()
        denials = items[-1]["permission_denials"]
        for command in ("git log --format=%H " + self.SECRET, "  git status", "cat " + self.SECRET,
                        "/usr/bin/" + self.SECRET.split()[0], "TOKEN=" + self.SECRET + " curl x",
                        "a" * 21 + " x", "", None):
            denials.append({"tool_name": "Bash", "tool_use_id": "d", "tool_input": {"command": command}})
        denials.append({"tool_name": "Bash", "tool_use_id": "e", "tool_input": self.SECRET})
        code, out = self.run_script(json.dumps(items))
        self.assertEqual(code, 0, out)
        self.assertIn('refused_bash_programs: {"cat": 1, "git": 2, "other": 6}', out)
        for word in (self.SECRET, "--format", "status", "log", "TOKEN", "/usr/bin", "a" * 21):
            self.assertNotIn(word, out)

    def test_program_name_takes_a_plain_first_word_only(self):
        name = summary_script().program_name
        self.assertEqual(name("gh pr view 1"), "gh")
        self.assertEqual(name("python3.12 -c x"), "python3.12")
        self.assertEqual(name("a" * 20), "a" * 20)
        for command in ("a" * 21, "./run.sh", "~/x", "$(id)", "x;y", "FOO=1 git", "", "   ", None, 5):
            self.assertEqual(name(command), "other", command)

    def test_a_run_that_posted_nothing_fails(self):
        self.assert_fails("posted_to_pull_request", post={"id": "v1", "name": "Bash", "input": {"command": "gh pr view 1"}})
        self.assert_fails("posted_to_pull_request", post={"id": "h1", "name": "Bash", "input": {"command": "gh pr comment --help"}})

    def test_an_inline_comment_counts_only_when_confirmed(self):
        # The action buffers a call without confirmed: true and never posts one with confirmed: false.
        for value in ({"body": self.SECRET, "confirmed": False}, {"body": self.SECRET}, {"confirmed": "true"}):
            with self.subTest(input=sorted(value)):
                self.assert_fails("posted_to_pull_request", post={"id": "p1", "name": self.INLINE, "input": value})

    def test_a_post_by_a_subagent_does_not_count(self):
        # Subagents inherit the inline-comment tool and probe it; the command posts from the main agent.
        self.assert_fails("posted_to_pull_request", parent="t1")
        post = {"id": "c1", "name": "Bash", "input": {"command": "gh pr comment 1 --body x"}}
        self.assert_fails("posted_to_pull_request", post=post, parent="t1")

    def test_a_denied_or_failed_post_does_not_count(self):
        self.assert_fails("posted_to_pull_request", denied=["p1"])
        self.assert_fails("posted_to_pull_request", failed=["p1"])

    def test_a_run_that_stops_at_step_one_fails(self):
        # Step 1 launches a Haiku agent, which decides to stop, perhaps after probing the
        # inline-comment tool; the main agent then posts nothing.
        stopped = [
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "a1", "name": "Agent", "input": {"prompt": self.SECRET}}]}},
            {"type": "assistant", "parent_tool_use_id": "a1", "message": {"content": [
                {"type": "tool_use", "id": "s1", "name": self.INLINE, "input": {"body": self.SECRET, "confirmed": True}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a1", "content": self.SECRET}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": self.SECRET}]}},
            {"type": "result", "subtype": "success", "is_error": False, "num_turns": 3,
             "modelUsage": {"claude-haiku-5-5": {}, "claude-opus-5-5": {}}},
        ]
        code, out = self.run_script(json.dumps(stopped))
        self.assertEqual(code, 1)
        self.assertIn("No complete review: posted_to_pull_request failed.", out)
        self.assertNotIn("subagents_launched failed", out)
        self.assertNotIn(self.SECRET, out)

    def test_a_run_without_any_tool_call_fails_subagents_and_post(self):
        stopped = [{"type": "assistant", "message": {"content": [{"type": "text", "text": self.SECRET}]}},
                   {"type": "result", "subtype": "success", "is_error": False, "num_turns": 2}]
        code, out = self.run_script(json.dumps(stopped))
        self.assertEqual(code, 1)
        self.assertIn("subagents_launched failed, opus_model_used failed, posted_to_pull_request failed", out)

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
