"""The static security check (#290): scope, coverage, gate, exceptions, copies and missing results.

These tests need neither Bandit nor zizmor: small stand-in executables play the tools. The real,
pinned tools run on the fixtures in .github/workflows/security-static.yml (`static.py scan` runs the
fixture self-test first); set OPENMAPSTACK_STATIC_TOOLS to the bin directory of that venv to run
them here too.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import shutil
import unittest
from unittest import mock

import yaml

# The offline eval image (evals/Dockerfile.offline) has no Git; the runner's
# unit-test step, which has Git, runs these tests.
needs_git = unittest.skipUnless(shutil.which("git"), "needs Git, which the offline eval image does not have")

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
TODAY = dt.date(2026, 12, 30)


def load_static():
    spec = importlib.util.spec_from_file_location("security_static", ROOT / "scripts/security/static.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


static = load_static()
SCOPE = static.parse_scope((ROOT / static.SCOPE_FILE).read_text(encoding="utf-8"), static.SCOPE_FILE)
PINNED = static.pinned_tools(ROOT)


def files_on_disk(*roots):
    out = []
    for root in roots:
        base = ROOT / root
        if base.is_dir():
            out += [p.relative_to(ROOT).as_posix() for p in base.rglob("*") if p.is_file()
                    and "__pycache__" not in p.parts]
    return sorted(out)


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})


def write(root: Path, files: dict):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


# Tracked Python that the check deliberately does not read; docs/maintainers/security-static.md
# names the same list. Anything else that is Python must be selected by security/static/scope.yaml.
PYTHON_NOT_IN_SCOPE = ("tests/", "evals/", "presentations/")

# The actions the new workflow uses. zizmor runs offline, so it cannot check that a SHA exists in
# the named repository or matches its version comment; each line was checked by hand with
# `git ls-remote https://github.com/<owner>/<repo> refs/tags/<version>`. Changing a pin means
# repeating that check and updating this list.
REVIEWED_ACTIONS = {
    "actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803 # v6.1.0",
    "actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1 # v6.3.0",
    "actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f # v6.0.0",
}

# Environment variables the tools must never see (a literal list, so that emptying the script's
# own list is caught).
TOKEN_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN", "ZIZMOR_GITHUB_TOKEN", "ZIZMOR_CONFIG", "GH_HOST")


def tracked_python(root: Path):
    """Tracked files and a reader of their first bytes, or None outside a git checkout."""
    done = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=False)
    if done.returncode != 0:
        return None

    def head(path):
        try:
            with open(root / path, "rb") as handle:
                return handle.read(256)
        except OSError:
            return b""
    return [p for p in done.stdout.decode("utf-8").split("\0") if p], head


SCOPE_YAML = textwrap.dedent("""\
    python: ["openmapstack/*.py", "scripts/*.py", "templates/*.py", "skills/*.py"]
    actions: [".github/workflows/*.yml", ".github/workflows/*.yaml"]
    """)


class WorkflowCoverageTests(unittest.TestCase):
    """Acceptance: a test fails when a workflow file is added that the check does not read."""

    @staticmethod
    def uncovered(candidates, scope):
        return sorted(set(candidates) - set(static.select(candidates, scope, None)[1]))

    def test_every_file_in_the_workflows_directory_and_every_action_is_analysed(self):
        candidates = files_on_disk(".github/workflows") + [
            f for f in files_on_disk(".github/actions") if Path(f).name in ("action.yml", "action.yaml")]
        self.assertGreaterEqual(len(candidates), 22)
        self.assertEqual(self.uncovered(candidates, SCOPE), [],
                         "add the file to security/static/scope.yaml, or move it out of .github/workflows")

    def test_a_workflow_the_scope_does_not_read_is_reported(self):
        # Mutation of the scope: without the .yaml pattern a new .yaml workflow is not analysed.
        narrowed = dict(SCOPE, actions=[p for p in SCOPE["actions"] if not p.endswith(".yaml")])
        candidates = [".github/workflows/evals.yml", ".github/workflows/new.yaml"]
        self.assertEqual(self.uncovered(candidates, narrowed), [".github/workflows/new.yaml"])
        self.assertEqual(self.uncovered(candidates, SCOPE), [])

    def test_every_maintained_helper_and_template_is_analysed(self):
        candidates = [f for f in files_on_disk("openmapstack", "scripts", "templates") if f.endswith(".py")]
        self.assertGreater(len(candidates), 50)
        selected = static.select(candidates, SCOPE, None)[0]
        self.assertEqual(sorted(set(candidates) - set(selected)), [])

    @staticmethod
    def unanalysed_python(candidates, scope, head):
        """Python files (by suffix or by a python shebang) outside PYTHON_NOT_IN_SCOPE that Bandit skips."""
        out = []
        for path in candidates:
            if path.startswith(PYTHON_NOT_IN_SCOPE):
                continue
            first = (head(path) or b"").split(b"\n", 1)[0]
            if path.endswith(".py") or (first.startswith(b"#!") and b"python" in first):
                if path not in static.select([path], scope, None)[0]:
                    out.append(path)
        return sorted(out)

    @needs_git
    def test_every_tracked_python_file_outside_the_stated_exclusions_is_analysed(self):
        tracked = tracked_python(ROOT)
        if tracked is None:
            self.skipTest("not a git checkout")
        files, head = tracked
        self.assertGreater(len([f for f in files if f.endswith(".py")]), 100)
        self.assertEqual(self.unanalysed_python(files, SCOPE, head), [],
                         "give a Python helper a .py suffix under a path in security/static/scope.yaml, "
                         "or add its path there")

    def test_a_python_helper_outside_the_scope_or_without_a_suffix_is_reported(self):
        heads = {"tools/new_helper.py": b"x = 1\n", "scripts/ci/noext_helper": b"#!/usr/bin/env python3\nx = 1\n",
                 "scripts/ci/run.sh": b"#!/bin/sh\n", "evals/adapters/new.py": b"", "scripts/ok.py": b"",
                 "tests/test_x.py": b""}
        self.assertEqual(self.unanalysed_python(list(heads), SCOPE, heads.get),
                         ["scripts/ci/noext_helper", "tools/new_helper.py"])

    @needs_git
    def test_the_check_reads_the_tracked_files_not_a_list_in_the_pull_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            git(root, "init", "-q")
            write(root, {"scripts/a.py": "x = 1\n", "scripts/untracked.py": "x = 2\n"})
            git(root, "add", "scripts/a.py")
            self.assertEqual(static.tracked_files(root), ["scripts/a.py"])


class PathFilterTests(unittest.TestCase):
    """Acceptance: a path filter in a pull request cannot take a helper or workflow out of the analysis."""

    def make_repo(self, root: Path, head_scope: str):
        write(root, {static.SCOPE_FILE: SCOPE_YAML, "scripts/helper.py": "x = 1\n",
                     ".github/workflows/ci.yml": "on: push\n", "openmapstack/cli.py": "x = 1\n"})
        git(root, "init", "-q")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "base")
        base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
        write(root, {static.SCOPE_FILE: head_scope})
        git(root, "commit", "-q", "--allow-empty", "-am", "narrow the scope")
        return base

    @needs_git
    def test_a_scope_narrowed_in_the_pull_request_still_analyses_the_base_scope(self):
        narrowed = 'python: ["openmapstack/*.py"]\nactions: [".github/workflows/none-*.yml"]\n'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base = self.make_repo(root, narrowed)
            files = static.tracked_files(root)
            head = static.parse_scope((root / static.SCOPE_FILE).read_text(), "head")
            base_scope = static.parse_scope(static.base_text(root, base, static.SCOPE_FILE), "base")
            py, actions, kept = static.select(files, head, base_scope)
            self.assertIn("scripts/helper.py", py)
            self.assertIn(".github/workflows/ci.yml", actions)
            self.assertIn("scripts/*.py", kept)
            # Mutation: without the base, the narrowed scope drops both files.
            py, actions, _ = static.select(files, head, None)
            self.assertNotIn("scripts/helper.py", py)
            self.assertEqual(actions, [])

    @needs_git
    def test_a_base_ref_that_is_not_in_the_checkout_is_not_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_repo(root, SCOPE_YAML)
            with self.assertRaisesRegex(static.NotRun, "not a commit"):
                static.base_text(root, "0" * 40, static.SCOPE_FILE)

    def test_the_workflow_has_no_path_or_branch_filter_on_pull_requests(self):
        workflow = yaml.safe_load((WORKFLOWS / "security-static.yml").read_text(encoding="utf-8"))
        triggers = workflow.get("on", workflow.get(True))
        self.assertIn("pull_request", triggers)
        self.assertIn(triggers["pull_request"], (None, {}))


class WorkflowHygieneTests(unittest.TestCase):
    """The new workflow is unprivileged and passes its own linters' rules."""

    def setUp(self):
        self.text = (WORKFLOWS / "security-static.yml").read_text(encoding="utf-8")
        self.workflow = yaml.safe_load(self.text)

    def test_read_only_token_no_secrets_no_privileged_trigger(self):
        triggers = self.workflow.get("on", self.workflow.get(True))
        self.assertNotIn("pull_request_target", triggers)
        self.assertNotIn("workflow_run", triggers)
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        for job in self.workflow["jobs"].values():
            self.assertNotIn("permissions", job)
        self.assertNotIn("secrets.", self.text)

    def test_actions_pinned_by_sha_and_checkout_keeps_no_credentials(self):
        steps = [s for job in self.workflow["jobs"].values() for s in job["steps"]]
        uses = [s for s in steps if "uses" in s]
        self.assertGreaterEqual(len(uses), 3)
        for step in uses:
            self.assertRegex(step["uses"], r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")
            self.assertRegex(self.text, re.escape(step["uses"]) + r" # v\d+\.\d+\.\d+\n")
        checkout = [s for s in uses if s["uses"].startswith("actions/checkout@")]
        self.assertEqual([s["with"]["persist-credentials"] for s in checkout], [False])

    def test_no_expression_inside_a_run_script(self):
        for job in self.workflow["jobs"].values():
            for step in job["steps"]:
                self.assertNotIn("${{", step.get("run", ""), step.get("name"))

    def test_runs_the_scan_with_its_fixtures_and_uploads_the_result(self):
        steps = self.workflow["jobs"]["static"]["steps"]
        runs = " ".join(s.get("run", "") for s in steps)
        self.assertIn("scripts/ci/install-static-tools.sh", runs)
        # `scan` runs the fixture self-test itself and records it in the result (ScanTests); a
        # separate self-test step would only repeat it.
        self.assertIn("static.py scan", runs)
        upload = self.workflow["jobs"]["static"]["steps"][-1]
        self.assertEqual(upload["with"]["name"], "security-static-result")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")

    def test_a_pull_request_scan_fetches_the_base_and_keeps_its_scope(self):
        steps = self.workflow["jobs"]["static"]["steps"]
        base_sha = "${{ github.event.pull_request.base.sha }}"
        scan = [i for i, s in enumerate(steps) if "static.py scan" in s.get("run", "")]
        fetch = [i for i, s in enumerate(steps) if "git fetch" in s.get("run", "")]
        self.assertEqual((len(scan), len(fetch)), (1, 1))
        scan_step, fetch_step = steps[scan[0]], steps[fetch[0]]
        self.assertLess(fetch[0], scan[0])
        self.assertEqual(fetch_step["if"], "github.event_name == 'pull_request'")
        self.assertEqual(fetch_step["env"]["BASE_SHA"], base_sha)
        self.assertIn('"$BASE_SHA"', fetch_step["run"])
        self.assertEqual(scan_step["env"]["BASE_SHA"], base_sha)
        self.assertIn('if [ -n "$BASE_SHA" ]; then set -- "$@" --base-ref "$BASE_SHA"; fi', scan_step["run"])

    def test_the_actions_are_the_hand_checked_pins(self):
        self.assertEqual(set(re.findall(r"uses: (\S+ # v\d+\.\d+\.\d+)$", self.text, re.M)), REVIEWED_ACTIONS)


class PinTests(unittest.TestCase):
    def test_every_requirement_is_pinned_with_a_hash(self):
        text = (ROOT / static.REQUIREMENTS_FILE).read_text(encoding="utf-8")
        requirements = re.findall(r"^([A-Za-z0-9_.-]+)==(\S+) \\\n\s+--hash=sha256:[0-9a-f]{64}$", text, re.M)
        names = {name.lower() for name, _ in requirements}
        self.assertEqual(names, {"bandit", "zizmor", "pyyaml", "stevedore", "rich", "markdown-it-py", "mdurl",
                                 "pygments"})
        self.assertEqual(len([line for line in text.splitlines() if re.match(r"^[A-Za-z]", line)]), len(names))
        self.assertEqual(PINNED["bandit"]["version"], "1.9.4")
        self.assertEqual(PINNED["zizmor"]["version"], "1.33.1")


def bandit_item(path, line, test_id, severity="MEDIUM", confidence="HIGH", code="SOURCE-TEXT-CANARY"):
    return {"filename": "./" + path, "line_number": line, "test_id": test_id, "test_name": "name",
            "issue_severity": severity, "issue_confidence": confidence, "code": code,
            "issue_text": "text"}


def zizmor_item(path, line, ident, severity="High", confidence="High", persona="Regular"):
    return {"ident": ident, "determinations": {"severity": severity, "confidence": confidence, "persona": persona},
            "locations": [{"symbolic": {"kind": "Primary", "key": {"Local": {"verbatim_path": path}}},
                           "concrete": {"location": {"start_point": {"row": line - 1}},
                                        "feature": "SOURCE-TEXT-CANARY"}}]}


class FakeTools:
    """Stand-in bandit and zizmor executables whose behaviour each test sets."""

    def __init__(self, directory: Path, bandit=None, zizmor=None, bandit_version=None, zizmor_version=None,
                 bandit_exit=None, zizmor_exit=None, bandit_raw=None, zizmor_raw=None, bandit_errors=(),
                 bandit_skip=(), missing=()):
        self.bin = directory / "bin"
        self.bin.mkdir()
        self.log = directory / "argv.log"
        self.env_log = directory / "env.log"
        spec = {
            "bandit": {"version": bandit_version or "bandit " + PINNED["bandit"]["version"],
                       "results": bandit or [], "exit": bandit_exit, "raw": bandit_raw,
                       "errors": list(bandit_errors), "skip": list(bandit_skip)},
            "zizmor": {"version": zizmor_version or "zizmor " + PINNED["zizmor"]["version"],
                       "results": zizmor or {}, "exit": zizmor_exit, "raw": zizmor_raw},
        }
        (directory / "spec.json").write_text(json.dumps(spec))
        for name in ("bandit", "zizmor"):
            if name in missing:
                continue
            script = self.bin / name
            script.write_text(textwrap.dedent(f"""\
                #!{sys.executable}
                import json, sys
                import os
                spec = json.load(open({str(directory / 'spec.json')!r}))[{name!r}]
                open({str(self.log)!r}, "a").write(json.dumps([{name!r}] + sys.argv[1:]) + "\\n")
                seen = [k for k in {list(TOKEN_VARIABLES)!r} if k in os.environ]
                open({str(self.env_log)!r}, "a").write(json.dumps([seen, os.environ.get("ZIZMOR_OFFLINE")]) + "\\n")
                if sys.argv[1:] == ["--version"]:
                    print(spec["version"]); sys.exit(0)
                if {name!r} == "bandit":
                    out = sys.argv[sys.argv.index("--output") + 1]
                    files = [a for a in sys.argv[1:] if a.endswith(".py")]
                    if spec["raw"] is not None:
                        open(out, "w").write(spec["raw"])
                    else:
                        results = [r for r in spec["results"] if r["filename"][2:] in files]
                        json.dump({{"results": results, "errors": spec["errors"],
                                   "metrics": {{"./" + f: {{}} for f in files if f not in spec["skip"]}}}}, open(out, "w"))
                    sys.exit(spec["exit"] if spec["exit"] is not None else (1 if results else 0))
                path = sys.argv[-1]
                if spec["raw"] is not None:
                    print(spec["raw"]); sys.exit(spec["exit"] or 0)
                items = spec["results"].get(path, [])
                print(json.dumps(items))
                sys.exit(spec["exit"] if spec["exit"] is not None else (14 if items else 0))
                """))
            script.chmod(0o755)

    def environments(self):
        return [json.loads(line) for line in self.env_log.read_text().splitlines()] if self.env_log.exists() else []

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []


EXCEPTIONS_HEADER = "exceptions:\n"


def exception_entry(ident, path, rule, count=1, expires="2027-03-01", kind="baseline"):
    return (f"  - id: {ident}\n    path: {path}\n    rule: \"{rule}\"\n    count: {count}\n    kind: {kind}\n"
            f"    reason: reviewed\n    expires: {expires}\n")


@needs_git
class ScanTests(unittest.TestCase):
    """The repository scan in a small git repository, with stand-in tools."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "repo"
        self.root.mkdir()
        write(self.root, {
            static.SCOPE_FILE: SCOPE_YAML,
            static.EXCEPTIONS_FILE: EXCEPTIONS_HEADER,
            "collection.json": json.dumps({"skills": [{"path": "skills/s", "project_assets": True}]}),
            "scripts/helper.py": "x = 1\n",
            "templates/pipeline.py": "y = 2\n",
            "skills/s/templates/pipeline.py": "y = 2\n",
            ".github/workflows/ci.yml": "on: push\n",
        })
        git(self.root, "init", "-q")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "base")

    def scan(self, tools, today=TODAY, base_ref=None):
        return static.scan_repository(self.root, tools.bin, base_ref, today, "local", None)

    def tools(self, **kwargs):
        directory = self.dir / f"tools{len(list(self.dir.glob('tools*')))}"
        directory.mkdir()
        return FakeTools(directory, **kwargs)

    def set_exceptions(self, *entries):
        write(self.root, {static.EXCEPTIONS_FILE: EXCEPTIONS_HEADER + "".join(entries)})

    # --- a clean result names what was scanned

    def test_a_clean_result_names_what_was_scanned(self):
        result = self.scan(self.tools())
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(result["scanned"]["paths"], 4)
        self.assertEqual((result["scanned"]["python"], result["scanned"]["actions"]), (3, 1))
        self.assertRegex(result["scanned"]["digest"], r"^sha256:[0-9a-f]{64}$")
        for key in ("schema", "check", "repository", "head_sha", "event", "scanned", "tool", "verdict", "reason",
                    "findings", "exceptions"):
            self.assertIn(key, result)
        self.assertEqual(result["check"], "static")
        self.assertEqual(result["tool"]["name"], "bandit+zizmor")
        self.assertRegex(result["tool"]["sha256"], r"^[0-9a-f]{64}$")

    def test_the_tools_get_no_config_no_inline_ignores_no_network_and_explicit_files(self):
        tools = self.tools()
        self.scan(tools)
        calls = [c for c in tools.calls() if c[1:] != ["--version"]]
        bandit = [c for c in calls if c[0] == "bandit"]
        zizmor = [c for c in calls if c[0] == "zizmor"]
        self.assertEqual(len(bandit), 1)
        self.assertIn("--ignore-nosec", bandit[0])
        self.assertFalse(any((self.root / a).is_dir() for a in bandit[0][1:] if not a.startswith("-")))
        self.assertEqual([c[-1] for c in zizmor], [".github/workflows/ci.yml"])
        for flag in ("--offline", "--no-config", "--no-ignores", "--strict-collection"):
            self.assertIn(flag, zizmor[0])
        self.assertEqual(zizmor[0][zizmor[0].index("--persona") + 1], "auditor")

    def test_the_tools_never_see_a_token_or_a_config_variable(self):
        planted = {name: "dummy-not-a-credential" for name in TOKEN_VARIABLES}
        tools = self.tools()
        with mock.patch.dict(os.environ, planted):
            self.assertEqual(self.scan(tools)["verdict"], "passed")
        seen = tools.environments()
        self.assertGreaterEqual(len(seen), 4)
        self.assertEqual({tuple(names) for names, _ in seen}, {()})
        self.assertEqual({offline for _, offline in seen}, {"true"})

    # --- a path filter in the pull request cannot take a helper out

    def test_a_scope_narrowed_in_the_pull_request_cannot_hide_a_flagged_helper(self):
        base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, capture_output=True,
                              text=True).stdout.strip()
        write(self.root, {static.SCOPE_FILE: 'python: ["templates/*.py", "skills/*.py"]\n'
                                             'actions: [".github/workflows/*.yml"]\n',
                          "scripts/new_helper.py": "x = 3\n"})
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "narrow the scope and add a helper")
        tools = self.tools(bandit=[bandit_item("scripts/new_helper.py", 1, "B602", "HIGH")])
        result = self.scan(tools, base_ref=base)
        self.assertEqual(result["verdict"], "failed", result["reason"])
        self.assertIn(("scripts/new_helper.py", "bandit:B602", "new"),
                      {(f["path"], f["rule"], f["disposition"]) for f in result["findings"]})
        self.assertIn("scripts/*.py", result["scope"]["patterns_kept_from_base"])
        # What the base protects against: read without the base, the narrowed scope hides the helper.
        self.assertEqual(self.scan(tools)["verdict"], "passed")

    # --- the gate and the dispositions

    def test_a_new_finding_fails_with_its_path_and_rule_and_no_source_text(self):
        tools = self.tools(bandit=[bandit_item("scripts/helper.py", 1, "B602", "HIGH")],
                           zizmor={".github/workflows/ci.yml": [zizmor_item(".github/workflows/ci.yml", 1,
                                                                            "unpinned-uses")]})
        result = self.scan(tools)
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual({(f["path"], f["rule"], f["disposition"]) for f in result["findings"]},
                         {("scripts/helper.py", "bandit:B602", "new"),
                          (".github/workflows/ci.yml", "zizmor:unpinned-uses", "new")})
        self.assertNotIn("SOURCE-TEXT-CANARY", json.dumps(result))

    def test_below_the_gate_is_counted_not_failed(self):
        tools = self.tools(bandit=[bandit_item("scripts/helper.py", 1, "B603", "LOW"),
                                   bandit_item("scripts/helper.py", 2, "B608", "MEDIUM", "MEDIUM")],
                           zizmor={".github/workflows/ci.yml": [zizmor_item(".github/workflows/ci.yml", 1,
                                                                            "concurrency-limits", "Low",
                                                                            "High", "Pedantic")]})
        result = self.scan(tools)
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(result["below_gate"], {"bandit:B603": 1, "bandit:B608": 1, "zizmor:concurrency-limits": 1})

    def test_the_five_named_workflow_risks_are_gated_at_any_persona_and_confidence(self):
        for ident in sorted(static.ZIZMOR_NAMED):
            self.assertTrue(static.gated({"tool": "zizmor", "name": ident, "severity": "Informational",
                                          "confidence": "Low", "persona": "Pedantic"}), ident)
        self.assertFalse(static.gated({"tool": "zizmor", "name": "self-repository", "severity": "Low",
                                       "confidence": "High", "persona": "Regular"}))
        self.assertTrue(static.gated({"tool": "zizmor", "name": "cache-poisoning", "severity": "High",
                                      "confidence": "High", "persona": "Regular"}))
        self.assertFalse(static.gated({"tool": "zizmor", "name": "cache-poisoning", "severity": "High",
                                       "confidence": "High", "persona": "Auditor"}))

    def test_a_baseline_exception_covers_its_count_and_no_more(self):
        self.set_exceptions(exception_entry("helper-b310", "scripts/helper.py", "bandit:B310", count=1))
        one = [bandit_item("scripts/helper.py", 3, "B310")]
        result = self.scan(self.tools(bandit=one))
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual(result["findings"][0]["disposition"], "baseline")
        self.assertEqual(result["findings"][0]["exception_id"], "helper-b310")
        # Mutation: a second finding of the same rule in the same file is new.
        two = one + [bandit_item("scripts/helper.py", 9, "B310")]
        result = self.scan(self.tools(bandit=two))
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual([f["disposition"] for f in result["findings"]], ["baseline", "new"])

    def test_an_exception_that_matches_nothing_is_reported_as_unused(self):
        self.set_exceptions(exception_entry("stale", "scripts/helper.py", "bandit:B310"))
        result = self.scan(self.tools())
        self.assertEqual(result["exceptions"]["unused"], ["stale"])

    # --- exceptions expire

    def test_an_expired_exception_fails_the_check(self):
        self.set_exceptions(exception_entry("helper-b310", "scripts/helper.py", "bandit:B310", expires="2026-12-29"))
        tools = self.tools(bandit=[bandit_item("scripts/helper.py", 3, "B310")])
        result = self.scan(tools)
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual(result["exceptions"]["expired"], ["helper-b310"])
        self.assertIn("expired on 2026-12-29", result["reason"])
        # The day it expires it still holds.
        self.assertEqual(self.scan(tools, today=dt.date(2026, 12, 29))["verdict"], "passed")

    def test_an_exception_further_ahead_than_six_months_fails(self):
        self.set_exceptions(exception_entry("far", "scripts/helper.py", "bandit:B310", expires="2027-12-31"))
        result = self.scan(self.tools(bandit=[bandit_item("scripts/helper.py", 3, "B310")]))
        self.assertEqual(result["verdict"], "failed")
        self.assertIn("more than 186 days ahead", result["reason"])

    def test_a_malformed_exception_fails(self):
        write(self.root, {static.EXCEPTIONS_FILE: "exceptions:\n  - id: x\n    path: scripts/helper.py\n"})
        result = self.scan(self.tools())
        self.assertEqual(result["verdict"], "failed")
        self.assertIn("needs exactly the keys", result["reason"])

    def test_the_committed_exceptions_are_well_formed(self):
        entries, problems = static.parse_exceptions(
            (ROOT / static.EXCEPTIONS_FILE).read_text(encoding="utf-8"), TODAY)
        self.assertEqual([p for p in problems if "expired on" not in p and "days ahead" not in p], [])
        self.assertGreater(len(entries), 0)
        for entry in entries:
            self.assertFalse(entry["path"].startswith("skills/"), "copies are reported at their source")
            self.assertGreaterEqual(len(entry["reason"]), 40, entry["id"])

    def test_exceptions_changed_against_the_base_are_reported(self):
        base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, capture_output=True,
                              text=True).stdout.strip()
        self.set_exceptions(exception_entry("added-here", "scripts/helper.py", "bandit:B310"))
        git(self.root, "commit", "-qam", "add an exception")
        result = self.scan(self.tools(bandit=[bandit_item("scripts/helper.py", 3, "B310")]), base_ref=base)
        self.assertEqual(result["verdict"], "passed")
        self.assertTrue(result["exceptions"]["changed_in_this_change"])
        self.assertEqual(result["exceptions"]["changed_ids"], ["added-here"])
        self.assertEqual(result["scope"]["base_scope"], "read")

    # --- generated copies are reported once

    def test_a_byte_identical_copy_is_reported_at_its_source(self):
        same = [bandit_item("templates/pipeline.py", 1, "B310"), bandit_item("skills/s/templates/pipeline.py", 1, "B310")]
        self.set_exceptions(exception_entry("template-b310", "templates/pipeline.py", "bandit:B310"))
        result = self.scan(self.tools(bandit=same))
        self.assertEqual(result["verdict"], "passed", result["reason"])
        self.assertEqual({f["path"]: f["disposition"] for f in result["findings"]},
                         {"templates/pipeline.py": "baseline",
                          "skills/s/templates/pipeline.py": "copy-of:templates/pipeline.py"})
        self.assertEqual(result["scanned"]["copies"], 1)

    def test_a_copy_that_drifted_from_its_source_is_analysed_as_itself(self):
        write(self.root, {"skills/s/templates/pipeline.py": "y = 3\n"})
        git(self.root, "commit", "-qam", "drift")
        same = [bandit_item("templates/pipeline.py", 1, "B310"), bandit_item("skills/s/templates/pipeline.py", 1, "B310")]
        self.set_exceptions(exception_entry("template-b310", "templates/pipeline.py", "bandit:B310"))
        result = self.scan(self.tools(bandit=same))
        self.assertEqual(result["verdict"], "failed")
        self.assertEqual({f["path"]: f["disposition"] for f in result["findings"]},
                         {"templates/pipeline.py": "baseline", "skills/s/templates/pipeline.py": "new"})

    # --- a missing result is not a pass

    def assertNotRun(self, result, text):
        self.assertEqual(result["verdict"], "not_run")
        self.assertIn(text, result["reason"])

    def test_a_missing_tool_is_not_run(self):
        self.assertNotRun(self.scan(self.tools(missing=("zizmor",))), "zizmor is not installed")

    def test_a_tool_of_another_version_is_not_run(self):
        self.assertNotRun(self.scan(self.tools(bandit_version="bandit 1.0.0")), "expected 'bandit 1.9.4'")

    def test_a_crashed_bandit_is_not_run(self):
        self.assertNotRun(self.scan(self.tools(bandit_exit=2)), "bandit exited with status 2")

    def test_an_unreadable_bandit_report_is_not_run(self):
        self.assertNotRun(self.scan(self.tools(bandit_raw="not json")), "bandit wrote no readable JSON")

    def test_a_python_file_bandit_could_not_parse_is_not_run(self):
        tools = self.tools(bandit_errors=[{"filename": "./scripts/helper.py", "reason": "syntax error"}])
        self.assertNotRun(self.scan(tools), "could not analyse 1 file(s): scripts/helper.py")

    def test_a_file_bandit_did_not_report_on_is_not_run(self):
        self.assertNotRun(self.scan(self.tools(bandit_skip=["scripts/helper.py"])),
                          "did not report on 1 file(s): scripts/helper.py")

    def test_a_workflow_zizmor_could_not_audit_is_not_run(self):
        self.assertNotRun(self.scan(self.tools(zizmor_exit=1)), "could not audit .github/workflows/ci.yml")

    def test_unreadable_zizmor_output_is_not_run(self):
        self.assertNotRun(self.scan(self.tools(zizmor_raw="oops", zizmor_exit=0)), "no readable JSON")

    def test_zero_files_scanned_is_not_run(self):
        write(self.root, {static.SCOPE_FILE: 'python: ["nothing/*.py"]\nactions: [".github/workflows/*.yml"]\n'})
        self.assertNotRun(self.scan(self.tools()), "0 Python files")

    def test_a_tracked_file_missing_from_the_checkout_is_not_run(self):
        (self.root / ".github/workflows/ci.yml").unlink()
        self.assertNotRun(self.scan(self.tools()), "could not read")

    # --- the fixture self-test is part of the result

    def fixture_tools(self, drop=()):
        """Stand-in tools that report every expected flagged-fixture finding except those in drop."""
        expected = yaml.safe_load((ROOT / static.FIXTURES / "expected.yaml").read_text(encoding="utf-8"))
        bandit, zizmor = [], {}
        for number, entry in enumerate(expected["flagged"], 1):
            if entry["rule"] in drop:
                continue
            tool, ident = entry["rule"].split(":")
            if tool == "bandit":
                bandit.append(bandit_item(entry["path"], number, ident, "HIGH"))
            else:
                zizmor.setdefault(entry["path"], []).append(zizmor_item(entry["path"], number, ident))
        return self.tools(bandit=bandit, zizmor=zizmor)

    def main_scan(self, tools):
        output = self.dir / "out" / "security-result.json"
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            code = static.main(["scan", "--root", str(self.root), "--tools-bin", str(tools.bin), "--output",
                                str(output), "--today", TODAY.isoformat()])
        return code, json.loads(output.read_text()), printed.getvalue()

    def test_the_result_records_a_fixture_self_test_that_held(self):
        code, result, printed = self.main_scan(self.fixture_tools())
        self.assertEqual((code, result["verdict"]), (0, "passed"), result["reason"])
        self.assertEqual(result["self_test"]["verdict"], "passed")
        self.assertEqual((result["self_test"]["clean"], result["self_test"]["flagged"]), ("passed", "failed"))
        self.assertEqual(result["self_test"]["missing"], [])
        self.assertIn("Fixture self-test: passed", printed)

    def test_a_scanner_that_stops_detecting_makes_the_result_not_run(self):
        code, result, _ = self.main_scan(self.fixture_tools(drop=("zizmor:template-injection",)))
        self.assertEqual((code, result["verdict"]), (2, "not_run"))
        self.assertEqual(result["self_test"]["verdict"], "failed")
        self.assertEqual(result["self_test"]["missing"],
                         [{"path": "flagged/workflow.yml", "rule": "zizmor:template-injection"}])
        self.assertIn("fixture self-test did not hold", result["reason"])
        self.assertIn("the repository scan alone was passed", result["reason"])

    def test_a_clean_fixture_that_is_flagged_makes_the_result_not_run(self):
        tools = self.fixture_tools()
        spec = json.loads((tools.bin.parent / "spec.json").read_text())
        spec["bandit"]["results"].append(bandit_item("clean/helper.py", 1, "B602", "HIGH"))
        (tools.bin.parent / "spec.json").write_text(json.dumps(spec))
        code, result, _ = self.main_scan(tools)
        self.assertEqual((code, result["verdict"]), (2, "not_run"))
        self.assertEqual(result["self_test"]["clean"], "failed")

    def test_not_run_exits_2_and_still_writes_the_result(self):
        tools = self.tools(missing=("bandit",))
        output = self.dir / "out" / "security-result.json"
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            code = static.main(["scan", "--root", str(self.root), "--tools-bin", str(tools.bin), "--output",
                                str(output), "--today", TODAY.isoformat()])
        self.assertIn("not_run", printed.getvalue())
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output.read_text())["verdict"], "not_run")


@unittest.skipUnless(os.environ.get("OPENMAPSTACK_STATIC_TOOLS"), "set OPENMAPSTACK_STATIC_TOOLS to the tools' bin")
class RealToolFixtureTests(unittest.TestCase):
    def test_the_clean_fixture_passes_and_the_flagged_fixture_fails_with_each_rule(self):
        code, lines = static.self_test(Path(os.environ["OPENMAPSTACK_STATIC_TOOLS"]))
        self.assertEqual(code, 0, "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
