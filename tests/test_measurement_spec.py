"""docs/measurement-spec.md (#343 step 1) keeps its privacy rules, and no collecting code exists yet.

What this checks:
- the forbidden field names, name parts and substrings are exactly the pinned lists;
- the default (no collection, opt-in only), the four rules, the consent mechanics, the fail-closed
  state file, the repeat-use definition, decision 7 (what counts as a success), the operator's
  privacy duties, the step-2 gate and that merging is not the approval are stated word for word;
- the success definition and the exclusion row for unsuccessful runs are exactly the pinned text;
- decision 7 proposes the same option in the definitions and in the list of owner decisions, and
  that option agrees with the field table, the success definition, the exclusion of unsuccessful
  runs, the consent text and its decision, the collector's enum check and the step-2 acceptance;
- the event-field table holds exactly the seven pinned fields and types, none forbidden by name,
  part or substring, and each enum example is one of its type's values;
- the reserved names are pinned and absent from openmapstack/, evals/ and scripts/;
- openmapstack/ imports exactly the pinned network-capable modules (as imports or as attributes of an
  imported package), loads no module dynamically outside openmapstack.*, calls no exec, eval or
  compile builtin, and names no curl or wget command;
- no file in skills/, templates/ or examples/ mentions the opt-in command.

What it does not check: network access through other libraries (DuckDB extensions, GDAL's /vsicurl/
and other virtual file systems, pandas, geopandas or fsspec reading a URL, the browser of the visual
checks, QGIS), other subprocesses, deliberately obfuscated code (a command name assembled from
pieces), a measurement subcommand under a name other than the reserved ones, code outside the
scanned directories, a sentence added elsewhere that contradicts a pinned one, or whether the
specification's wording is right.
"""

from __future__ import annotations

import ast
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "docs" / "measurement-spec.md"

FORBIDDEN_FIELDS = {
    "project_id", "project_name", "project_title", "project_path", "path", "file_path", "cwd",
    "home_dir", "prompt", "prompt_text", "coordinates", "latitude", "longitude", "bbox", "geometry",
    "crs", "dataset_name", "dataset_url", "dataset_content", "source_url", "layer_name", "data_hash",
    "username", "email", "account_id", "hostname", "ip_address", "machine_id", "mac_address",
    "browser_id", "cookie_id", "session_id", "api_key", "token", "git_remote", "command_line",
    "error_message", "stack_trace", "timezone", "locale",
}
FORBIDDEN_PARTS = {
    "path", "dir", "file", "cwd", "home", "folder", "project", "prompt", "coord", "coords",
    "coordinate", "coordinates", "lat", "lon", "lng", "latitude", "longitude", "bbox", "extent",
    "bounds", "geometry", "geom", "crs", "epsg", "srid", "dataset", "data", "source", "layer",
    "table", "column", "url", "uri", "host", "ip", "mac", "machine", "user", "email", "account",
    "login", "name", "title", "browser", "cookie", "session", "token", "key", "secret", "password",
    "credential", "argv", "command", "cmd", "error", "trace", "message", "env", "git", "repo",
    "region", "country", "city", "location", "place", "address", "timezone", "locale", "time",
    "timestamp", "hour", "minute", "second", "seconds", "hash", "digest", "sha", "checksum",
    "fingerprint", "wkt", "wkb", "geojson", "geohash", "h3", "s2", "tile", "quadkey", "zoom", "os",
    "platform",
}
FORBIDDEN_SUBSTRINGS = {
    "path", "name", "user", "mail", "coord", "prompt", "project", "dataset", "host", "address",
    "token", "secret", "password", "cookie", "browser", "hash", "geo",
}
# The complete event-field table: name -> Type cell. Any other row, or another type, fails.
EVENT_FIELDS = {
    "schema": "string, a constant per format version",
    "event": "enum: `opted_in`, `verified`, `opted_out`",
    "installation_id": "string, a random UUID version 4",
    "day": "string, `YYYY-MM-DD`, UTC",
    "openmapstack_version": "string, a released version number",
    "verify_level": "enum: `artifacts`, `rerun`; only in `verified`",
    "verify_status": "enum: `passed`, `warning`; only in `verified`",
}
# Never-contains cells of the event-field table.
EVENT_NEVER_CONTAINS = {
    "schema": "Anything but the constant.",
    "event": "Free text.",
    "installation_id": ("Anything derived from hardware, accounts, host names, network addresses, paths, "
                        "browsers or time."),
    "day": "Time of day or time zone.",
    "openmapstack_version": ("Local build tags, commit hashes or other suffixes; a version that is not a "
                             "public release is sent as `unreleased`."),
    "verify_level": "Check names, check results or counts.",
    "verify_status": "Check names, the status of a single check, or counts.",
}
# Value patterns the collector enforces; the spec states them and the table's examples satisfy them.
VALUE_PATTERNS = {
    "installation_id": r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    "openmapstack_version": r"^[0-9]+\.[0-9]+\.[0-9]+$",
    "day": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
}
# The four rules of issue #343, numbered, word for word as the issue states them (whitespace collapsed).
RULES = (
    '1. No network call by default. Nothing is sent unless the person has opted in, and opting out again is one command.',
    '2. Never sent: project identifiers, paths, prompts, coordinates, dataset names or contents, account details.',
    '3. A random installation id, resettable, created only for an installation that opted in. It is never joined with a browser id.',
    '4. A collection failure never affects a local check: same result, same exit code, no delay worth noticing.',
)
# The text above the first section: the status, the gate and the guard.
PREAMBLE = "(top)"
# Consent mechanics, the fail-closed state and the definitions the rates rest on: (section, sentence).
PINNED_SENTENCES = (
    (PREAMBLE, "Merging the pull request that adds this specification records it as Proposed and is not "
               "the repository owner's approval; the gate is the written approval on #343."),
    ("Commands", "Only the exact answer `yes` turns measurement on"),
    ("Commands", "Any other answer stores nothing."),
    ("Commands", "If standard input or standard output is not a terminal, the command prints that consent "
                 "must be given by the person in a terminal, stores nothing and exits with status 2."),
    ("Commands", "No value of this variable turns measurement on."),
    ("Default", "A missing, unreadable or malformed local state file means `off`."),
    ("Consent text", "Type yes to turn measurement on. Any other answer leaves it off."),
    ("Consent text", "each message shows this computer's network (IP) address to the servers that "
                     "receive it. They do not keep it."),
    ("Collector", "Every layer in front of the collector"),
    ("Collector", "the fields are exactly those of the event kind: all seven in `verified`; all but "
                  "`verify_level` and `verify_status` in `opted_in` and `opted_out`;"),
    ("What the step-1 guard checks", "the event-field table holds exactly the seven fields above"),
    ("Collector", "The collector's operator settles its privacy duties under data protection law before "
                  "step 2 is released."),
    ("Definitions", "**Successful verification** (owner decision 7):"),
    ("Definitions", "`verify` reports `warning` only when no check failed, so a success never has a failed "
                    "check."),
    ("Definitions", "**Owner decision:** what counts as a success. There are three options:"),
    ("Definitions", "1. `passed` only. It sends no extra field, and a success means that every planned check "
                    "ran and passed. A project like the one in #139 (91 passed, 0 failed, 1 not testable, "
                    "overall `warning`) never reaches a first success. The rates then undercount projects "
                    "whose only gaps are checks that could not run, such as static limits or missing optional "
                    "tools. A Python pipeline on DuckDB, the engine the project template proposes, never "
                    "reaches `passed`, because `project.duckdb_axis_order_explicit` never reports `passed`. A "
                    "release that adds a check that cannot always run lowers the rates with no change in use."),
    ("Definitions", "2. `passed`, or `warning` with no failed check. This counts those projects, but the "
                    "reports cannot tell the two apart, so a shift between `passed` and `warning` does not "
                    "show. A `warning` also comes from a check that warns about a result, for example a "
                    "raster with no valid pixel, and from a check that could not run because project evidence "
                    "was missing or the check itself stopped with an error. This option counts those runs "
                    "too."),
    ("Definitions", "3. As option 2, with the final status sent as one more enum field, `verify_status` "
                    "(`passed` or `warning`), only in `verified` events. The report can give both rates. The "
                    "cost is one more field, which tells the collector only whether a verified project had a "
                    "check that warned or could not be tested."),
    ("Event fields", "`verify_status` follows decision 7: it is sent only with option 3."),
    ("Definitions", "Proposal: option 3, because it makes the wider rate possible and keeps a first-success "
                    "rate on `passed` alone, as a lower bound (see [What the measurement cannot show]"
                    "(#what-the-measurement-cannot-show)), for a field with two values."),
    ("Definitions", "With option 2, `verify_status` leaves the field table, the consent text, the collector's "
                    "checks, the consent decision and the step-2 acceptance, and this definition and the "
                    "exclusion of unsuccessful runs stay as they are. With option 1, `verify_status` leaves the "
                    "same places, and this definition and the exclusion of unsuccessful runs change to `passed` "
                    "only."),
    ("What the measurement cannot show", "A first success on `passed` alone, or with a clean rerun, can "
                                         "therefore show up later than it happened or not at all: those "
                                         "first-success rates are lower bounds, and their repeat-use rates "
                                         "can be off in either direction."),
    ("Decisions left to the owner", "7. What counts as a successful verification:"),
    ("Definitions", "a `verified` event of the same installation whose `day` is 1 to 30 days after its "
                    "first-success `day`."),
    ("Exclusions", "Each rule is applied on the person's computer before anything is queued."),
)
RESERVED_NAMES = {
    "openmapstack measurement", "OPENMAPSTACK_MEASUREMENT", "measurement.json", "oms-measurement/1",
    "installation_id",
}
DEFAULT_SENTENCE = ("By default nothing is collected and nothing is sent: measurement is off until "
                    "the person opts in with `openmapstack measurement on`.")
NOTHING_TURNS_IT_ON = ("No environment variable, command-line option, configuration setting or "
                       "installer step turns measurement on.")
TERMINAL_CHECK_LIMIT = "It does not prove that a person answered"
# Decision 7: what each option means for the definition, the exclusion row and the field table.
# "excluded" is the whole cell of the "Unsuccessful runs" row; "named" is how the list of owner decisions
# names the proposed option.
SUCCESS_RULES = {
    "1": {"definition": "whose final status is `passed`.",
          "excluded": "The final status is not `passed`, or the run used `--fast` (decision 7).",
          "named": "the first", "status_field": False},
    "2": {"definition": "whose final status is `passed` or `warning`.",
          "excluded": "The final status is `failed` or `not_testable`, or the run used `--fast` (decision 7).",
          "named": "the second", "status_field": False},
    "3": {"definition": "whose final status is `passed` or `warning`.",
          "excluded": "The final status is `failed` or `not_testable`, or the run used `--fast` (decision 7).",
          "named": "the last", "status_field": True},
}
# The whole success definition, so that a sentence added to it fails too (whitespace collapsed).
SUCCESS_DEFINITION = (
    "**Successful verification** (owner decision 7): an `openmapstack verify` run, with or without `--rerun` "
    "or `--metamorphic`, and without `--fast`, whose final status is `passed` or `warning`. `verify` reports "
    "`warning` only when no check failed, so a success never has a failed check. The statuses `failed` and "
    "`not_testable` are not successes. `--strict` changes the exit code, not the final status, so it does "
    "not change this rule.")
CONSENT_STATUS_WORDS = "whether every check passed"
# Option-3 mentions of `verify_status` in the consent decision and the collector's enum check.
CONSENT_DECISION_STATUS = "`verify_level`, `verify_status`, the sending limits"
COLLECTOR_ENUM_STATUS = "`event`, `verify_level` and `verify_status` are from their enums"
# The step-2 test of `verify_status`, limited to runs that no exclusion rule matches (option 3 only).
STEP2_STATUS_TEST = ("a run that none of the exclusion rules matches, whose final status is therefore `passed` "
                     "or `warning`, queues one `verified` event with that status as `verify_status`")
# "Maintainer" includes coding agents in AGENTS.md, so the gate names the repository owner.
GATE_SENTENCE = ("Step 2 starts only after the repository owner's written approval of this specification "
                 "on issue #343.")

# Network-capable modules. A module imported as one of these, or below one, counts.
NETWORK_MODULES = {
    "socket", "ssl", "http.client", "http.server", "urllib.request", "urllib3", "requests", "httpx",
    "aiohttp", "ftplib", "smtplib", "poplib", "imaplib", "telnetlib", "xmlrpc", "websocket",
    "websockets", "grpc", "google.cloud", "google.auth", "psycopg", "psycopg2", "boto3", "botocore",
    "paramiko", "asyncio",
}
# Every network-capable import in openmapstack/ today, each for the person's own work.
ALLOWED_NETWORK_IMPORTS = {
    ("openmapstack/checks/delivery.py", "http.server"),   # loopback server for a delivery bundle
    ("openmapstack/connectors/bigquery.py", "google.cloud"),  # the person's own warehouse
    ("openmapstack/connectors/postgis.py", "psycopg"),     # the person's own database
    ("openmapstack/connectors/postgis.py", "psycopg2"),
}
SCANNED_FOR_RESERVED = ("openmapstack", "evals", "scripts")
SHIPPED_TEXT = ("skills", "templates", "examples")


def spec_text(path: Path = SPEC) -> str:
    return path.read_text(encoding="utf-8")


def section(text: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, flags=re.M | re.S)
    if not match:
        raise AssertionError(f"the specification has no '## {heading}' section")
    return match.group(1)


def preamble(text: str) -> str:
    """The text before the first `## ` heading."""
    return re.split(r"^## ", text, maxsplit=1, flags=re.M)[0]


def bullet_lists(text: str) -> list[list[str]]:
    """Runs of `- `name`` bullets, in order; any other line ends a run."""
    runs: list[list[str]] = []
    current: list[str] = []
    for line in text.splitlines():
        match = re.fullmatch(r"- `([^`]+)`", line.strip())
        if match:
            current.append(match.group(1))
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return runs


def forbidden_lists(text: str) -> tuple[list[str], list[str], list[str]]:
    runs = bullet_lists(section(text, "Forbidden fields"))
    if len(runs) != 3:
        raise AssertionError(f"expected three lists under 'Forbidden fields', found {len(runs)}")
    return runs[0], runs[1], runs[2]


def event_fields(text: str) -> list[list[str]]:
    """Every body row of the event-field table, split into cells (header and rule rows skipped)."""
    lines = [line.strip() for line in section(text, "Event fields").splitlines() if line.strip().startswith("|")]
    if len(lines) < 3 or not re.fullmatch(r"\|(\s*:?-+:?\s*\|)+", lines[1]):
        raise AssertionError("the 'Event fields' section has no table with a header and a rule row")
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines[2:]]


def success_definition(text: str) -> str:
    """The first paragraph of the 'Successful verification' bullet, whitespace collapsed."""
    match = re.search(r"^- (\*\*Successful verification\*\*.*?)(?:\n\s*\n|\Z)", section(text, "Definitions"),
                      flags=re.M | re.S)
    if not match:
        raise AssertionError("the 'Definitions' section has no 'Successful verification' bullet")
    return flat(match.group(1))


def table_cell(text: str, heading: str, first: str, column: int) -> str | None:
    """A cell of the table row in `heading` whose first cell is `first`."""
    for line in section(text, heading).splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.strip().startswith("|") and cells[0] == first and len(cells) > column:
            return cells[column]
    return None


def flat(text: str) -> str:
    """Whitespace collapsed to single spaces, so line wrapping does not matter."""
    return " ".join(text.split())


def name_parts(field: str) -> list[str]:
    """Lower-case parts split at _ - . space and at a lower-case letter or digit before an upper-case one."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", field)
    return [part for part in re.split(r"[_\-.\s]+", spaced.lower()) if part]


def forbidden_reason(field: str, names, parts, substrings) -> str | None:
    lowered = field.lower()
    if lowered in names or "_".join(name_parts(field)) in names:
        return "is a forbidden field"
    hit = sorted(set(name_parts(field)) & set(parts))
    if hit:
        return f"has the forbidden part {hit[0]!r}"
    hit = sorted(s for s in substrings if s in lowered)
    if hit:
        return f"contains {hit[0]!r}"
    return None


def python_files(directory: str) -> list[Path]:
    return sorted(p for p in (ROOT / directory).rglob("*.py") if "__pycache__" not in p.parts)


def imported_modules(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def attribute_modules(tree: ast.AST) -> set[str]:
    """Dotted attribute chains rooted at a module the file imports: `import urllib` then `urllib.request.x`."""
    roots = {alias.asname or alias.name.split(".")[0]: alias.name.split(".")[0]
             for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    chains = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        parts, base = [], node
        while isinstance(base, ast.Attribute):
            parts.append(base.attr)
            base = base.value
        if isinstance(base, ast.Name) and base.id in roots:
            chains.add(".".join([roots[base.id], *reversed(parts)]))
    return chains


def code_from_strings(tree: ast.AST) -> list[str]:
    """Calls of the builtins exec, eval and compile, which can import anything from a string."""
    return [node.func.id for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in {"exec", "eval", "compile"}]


def network_matches(module: str) -> set[str]:
    return {net for net in NETWORK_MODULES if module == net or module.startswith(net + ".")}


def dynamic_imports(tree: ast.AST) -> list[str]:
    """Targets of importlib.import_module/__import__ that are not openmapstack.* modules."""
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name not in {"import_module", "__import__"}:
            continue
        arg = node.args[0]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            target = arg.value
        elif isinstance(arg, ast.JoinedStr) and arg.values and isinstance(arg.values[0], ast.Constant):
            target = str(arg.values[0].value) + "{...}"
        else:
            target = "<computed>"
        if not target.startswith("openmapstack."):
            bad.append(target)
    return bad


def string_literals(tree: ast.AST) -> list[str]:
    return [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]


class MeasurementSpecTest(unittest.TestCase):
    def setUp(self):
        self.text = spec_text()

    def test_forbidden_lists_are_exactly_the_pinned_sets(self):
        names, parts, substrings = forbidden_lists(self.text)
        for label, listed, pinned in (("fields", names, FORBIDDEN_FIELDS), ("parts", parts, FORBIDDEN_PARTS),
                                      ("substrings", substrings, FORBIDDEN_SUBSTRINGS)):
            with self.subTest(label=label):
                self.assertEqual(len(listed), len(set(listed)), f"duplicate forbidden {label}")
                self.assertEqual(set(listed), pinned, f"the forbidden {label} differ from the pinned set")

    def test_default_is_no_collection_and_opt_in_only(self):
        default = flat(section(self.text, "Default"))
        self.assertIn(DEFAULT_SENTENCE, default)
        self.assertIn(NOTHING_TURNS_IT_ON, default)
        self.assertIn(TERMINAL_CHECK_LIMIT, default, "the terminal check's limit is stated, not overclaimed")
        self.assertRegex(section(self.text, "Default"), r"\|\s*Measurement state\s*\|\s*`off`\s*\|")
        self.assertRegex(section(self.text, "Default"), r"\|\s*Network calls made by measurement code\s*\|\s*none\s*\|")
        self.assertIn("Nothing is sent unless the person has opted in", section(self.text, "Rules that are not negotiable"))

    def test_rules_and_consent_mechanics_are_word_for_word(self):
        rules = flat(section(self.text, "Rules that are not negotiable"))
        for rule in RULES:
            with self.subTest(rule=rule[:2]):
                self.assertIn(rule, rules, "a rule from the issue was removed or reworded")
        self.assertNotRegex(rules, r"(^|\s)5\. ", "a fifth rule needs the owner's approval like any other change")
        for heading, sentence in PINNED_SENTENCES:
            with self.subTest(sentence=sentence[:40]):
                body = preamble(self.text) if heading == PREAMBLE else section(self.text, heading)
                self.assertIn(sentence, flat(body))
        self.assertEqual(success_definition(self.text), SUCCESS_DEFINITION,
                         "the success definition changed, or a sentence was added to it")

    def test_proposed_success_rule_agrees_with_the_table(self):
        definitions = flat(section(self.text, "Definitions"))
        proposals = re.findall(r"Proposal: option ([0-9]+)\b", definitions)
        self.assertEqual(len(proposals), 1, "decision 7 proposes exactly one option")
        rule = SUCCESS_RULES.get(proposals[0])
        self.assertIsNotNone(rule, f"decision 7 has no option {proposals[0]}")
        if rule is None:
            return
        self.assertIn(rule["definition"], definitions,
                      f"the success definition does not match option {proposals[0]} of decision 7")
        self.assertEqual(table_cell(self.text, "Exclusions", "Unsuccessful runs", 1), rule["excluded"],
                         f"the exclusion of unsuccessful runs does not match option {proposals[0]} of decision 7")
        listed = re.findall(r"(?:^| )7\. What counts as a successful verification:.*?\(proposal: ([^)]*)\)",
                            flat(section(self.text, "Decisions left to the owner")))
        self.assertEqual(listed, [rule["named"]],
                         f"the list of owner decisions does not propose option {proposals[0]} of decision 7")
        names = {row[0].strip("`") for row in event_fields(self.text)}
        consent = flat(section(self.text, "Consent text"))
        collector = flat(section(self.text, "Collector"))
        step2 = flat(section(self.text, "Step 2 acceptance"))
        if rule["status_field"]:
            self.assertIn("verify_status", names, f"option {proposals[0]} of decision 7 sends `verify_status`")
            self.assertIn(CONSENT_STATUS_WORDS, consent, "the consent text names every field that is sent")
            self.assertIn(CONSENT_DECISION_STATUS, consent, "the consent decision lists every proposed field")
            self.assertIn(COLLECTOR_ENUM_STATUS, collector, "the collector checks every enum field")
            self.assertIn(STEP2_STATUS_TEST, step2, "step 2 tests `verify_status` on runs no exclusion matches")
        else:
            self.assertNotIn("verify_status", names, f"option {proposals[0]} of decision 7 sends no `verify_status`")
            self.assertNotIn(CONSENT_STATUS_WORDS, consent, "the consent text names only fields that are sent")
            for label, body in (("consent text", consent), ("collector", collector), ("step-2 acceptance", step2)):
                self.assertNotIn("verify_status", body, f"the {label} names a field that is not sent")

    def test_step_two_waits_for_written_approval(self):
        self.assertTrue(GATE_SENTENCE in flat(self.text), f"the gate sentence is missing or changed: {GATE_SENTENCE!r}")
        self.assertNotRegex(self.text, r"(?i)maintainer", "approval and decisions belong to the repository owner")

    def test_event_fields_are_exactly_the_pinned_table(self):
        rows = event_fields(self.text)
        names = []
        for row in rows:
            with self.subTest(row=" | ".join(row)):
                self.assertEqual(len(row), 5, "a row needs name, type, example, reason and never-contains")
                self.assertTrue(all(row), "every column of the field table is filled")
                match = re.fullmatch(r"`([A-Za-z0-9_]+)`", row[0])
                self.assertIsNotNone(match, "the first cell is exactly one backticked field name")
                if not match:
                    continue
                field = match.group(1)
                names.append(field)
                reason = forbidden_reason(field, FORBIDDEN_FIELDS, FORBIDDEN_PARTS, FORBIDDEN_SUBSTRINGS)
                self.assertIsNone(reason, f"event field {field!r} {reason}")
                self.assertEqual(row[1], EVENT_FIELDS.get(field), f"the type of {field!r} changed")
                self.assertEqual(row[4], EVENT_NEVER_CONTAINS.get(field), f"what {field!r} never contains changed")
        examples = {row[0].strip("`"): row[2].strip("`") for row in rows}
        for row in rows:
            if len(row) == 5 and row[1].startswith("enum:"):
                values = re.findall(r"`([^`]+)`", row[1].split(";")[0])
                with self.subTest(enum=row[0]):
                    self.assertIn(row[2].strip("`"), values, f"the example of {row[0]} is not one of its values")
        collector = section(self.text, "Collector")
        for field, pattern in VALUE_PATTERNS.items():
            with self.subTest(pattern=field):
                if field != "day":
                    self.assertIn(f"`{field}` matches `{pattern}`", collector)
                self.assertRegex(examples.get(field, ""), pattern, f"the example of {field!r} breaks its pattern")
        self.assertIn("It rejects, without storing, any event that fails one of these checks.", flat(collector))
        self.assertEqual(len(names), len(set(names)), "a field is listed twice")
        self.assertEqual(set(names), set(EVENT_FIELDS), "the event fields differ from the pinned seven")

    def test_reserved_names_are_pinned_and_unused(self):
        self.assertEqual(set(bullet_lists(section(self.text, "Reserved names"))[0]), RESERVED_NAMES)
        hits = []
        for directory in SCANNED_FOR_RESERVED:
            for path in python_files(directory):
                source = path.read_text(encoding="utf-8")
                hits += [f"{path.relative_to(ROOT)}: {name}" for name in RESERVED_NAMES if name in source]
                if directory == "openmapstack" and "measurement" in string_literals(ast.parse(source)):
                    hits.append(f"{path.relative_to(ROOT)}: the literal 'measurement'")
        self.assertEqual(hits, [], "step 1 adds no measurement code; step 2 waits for approval on #343")

    def test_openmapstack_imports_only_the_pinned_network_modules(self):
        found, dynamic, shell, from_strings = set(), [], [], []
        for path in python_files("openmapstack"):
            relative = path.relative_to(ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for module in imported_modules(tree) | attribute_modules(tree):
                found.update((relative, net) for net in network_matches(module))
            dynamic += [f"{relative}: {target}" for target in dynamic_imports(tree)]
            from_strings += [f"{relative}: {name}()" for name in code_from_strings(tree)]
            shell += [f"{relative}: {value[:40]!r}" for value in string_literals(tree)
                      if re.match(r"(curl|wget)(\s|$)", value)]
        self.assertEqual(found, ALLOWED_NETWORK_IMPORTS, "a network-capable import was added or removed")
        self.assertEqual(dynamic, [], "dynamic imports outside openmapstack.* cannot be checked")
        self.assertEqual(shell, [], "curl or wget commands in openmapstack/")
        self.assertEqual(from_strings, [], "exec, eval or compile can import a network module unseen")

    def test_shipped_skills_templates_and_examples_never_mention_the_opt_in_command(self):
        suffixes = {".md", ".py", ".yaml", ".yml", ".json", ".html", ".txt", ".sh", ".sql", ".toml",
                    ".cfg", ".ipynb", ".js"}
        hits = [p.relative_to(ROOT).as_posix()
                for directory in SHIPPED_TEXT for p in sorted((ROOT / directory).rglob("*"))
                if p.is_file() and p.suffix in suffixes
                and "openmapstack measurement" in p.read_text(encoding="utf-8", errors="replace")]
        self.assertEqual(hits, [], "consent is the person's; shipped text never tells an agent to opt in")


class GuardSelfTest(unittest.TestCase):
    """The helpers catch what they are meant to catch."""

    def test_forbidden_reason(self):
        args = (FORBIDDEN_FIELDS, FORBIDDEN_PARTS, FORBIDDEN_SUBSTRINGS)
        self.assertEqual(forbidden_reason("project_id", *args), "is a forbidden field")
        self.assertEqual(forbidden_reason("aoi_lat", *args), "has the forbidden part 'lat'")
        self.assertEqual(forbidden_reason("workdirpath", *args), "contains 'path'")
        self.assertEqual(forbidden_reason("aoiLat", *args), "has the forbidden part 'lat'")
        self.assertEqual(forbidden_reason("projectName", *args), "is a forbidden field")
        self.assertEqual(forbidden_reason("h3-cell", *args), "has the forbidden part 'h3'")
        self.assertEqual(forbidden_reason("workspace_digest", *args), "has the forbidden part 'digest'")
        self.assertEqual(forbidden_reason("os_release", *args), "has the forbidden part 'os'")
        self.assertEqual(forbidden_reason("seconds_of_day", *args), "has the forbidden part 'seconds'")
        self.assertEqual(forbidden_reason("geohash", *args), "has the forbidden part 'geohash'")
        for field in EVENT_FIELDS:
            self.assertIsNone(forbidden_reason(field, *args), field)

    def test_network_and_dynamic_imports(self):
        tree = ast.parse("from urllib import request\nimport importlib\nimportlib.import_module('requests')\n"
                         "importlib.import_module(f'openmapstack.checks.{x}')\nfrom urllib.parse import quote\n")
        found = set().union(*(network_matches(m) for m in imported_modules(tree)))
        self.assertEqual(found, {"urllib.request"})
        self.assertEqual(dynamic_imports(tree), ["requests"])
        tree = ast.parse("import urllib\nurllib.request.urlopen(u)\nimport os.path as osp\nosp.join\n"
                         "exec('import socket')\nre.compile('x')\n")
        found = set().union(*(network_matches(m) for m in attribute_modules(tree)))
        self.assertEqual(found, {"urllib.request"})
        self.assertEqual(code_from_strings(tree), ["exec"])


if __name__ == "__main__":
    unittest.main()
