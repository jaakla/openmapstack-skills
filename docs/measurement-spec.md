# Measuring first verified analyses and repeat use: specification

- Status: Proposed. This is step 1 of
  [#343](https://github.com/jaakla/openmapstack-skills/issues/343). It specifies behaviour; no code
  in this repository collects, records or sends anything.
- Gate: Step 2 starts only after the repository owner's written approval of this specification
  on issue #343.
  Approval or comments by anyone else, reviewers and coding agents included, do not meet it.
  Merging the pull request that adds this specification records it as Proposed and is not the
  repository owner's approval; the gate is the written approval on #343.
- Guard: [`tests/test_measurement_spec.py`](../tests/test_measurement_spec.py) pins the forbidden
  fields, the default and the reserved names below, and fails on the signs of collecting code it
  can see before step 2. Its limits are listed in [What the step-1 guard checks](#what-the-step-1-guard-checks).

Points marked **Owner decision:** are proposals. The repository owner fixes them when approving this
specification; the step-2 implementation uses the approved values.

## Purpose

Two questions, and no others:

1. Of the installations whose owners agreed to be measured, how many reach a first successful
   verification of their own project?
2. Of those, how many verify successfully again on a different day within 30 days?

The measurement does not record what anyone analyses, where, or with which data.

## Rules that are not negotiable

These come from the issue and no decision below may weaken them.

1. No network call by default. Nothing is sent unless the person has opted in, and opting out again is one command.
2. Never sent: project identifiers, paths, prompts, coordinates, dataset names or contents, account details.
3. A random installation id, resettable, created only for an installation that opted in. It is never joined with a browser id.
4. A collection failure never affects a local check: same result, same exit code, no delay worth noticing.

The rules above are quoted word for word from the issue. This specification reads rule 3 strictly: the installation id is never joined with a browser id or with any website visit.

## Default

By default nothing is collected and nothing is sent: measurement is off until the person opts in with `openmapstack measurement on`.

No environment variable, command-line option, configuration setting or installer step turns
measurement on. The only supported way is the interactive `openmapstack measurement on` command, after the person
types `yes`.

The terminal check in that command stops accidental and scripted opt-in through ordinary command
execution. It does not prove that a person answered: a program that drives a pseudo-terminal, or
that writes the local state file itself, can still turn measurement on. Shipped guidance never does
either, and a tool that does breaks these rules.

| Setting | Default |
|---|---|
| Measurement state | `off` |
| Installation id | none (not created) |
| Local state file | absent |
| Network calls made by measurement code | none |

A missing, unreadable or malformed local state file means `off`. It is never repaired by sending
anything.

## Commands

Specified behaviour for step 2. None of these commands exists yet.

| Command | Behaviour | Network |
|---|---|---|
| `openmapstack measurement on` | Prints the [consent text](#consent-text) in full, then reads one line from the terminal. Only the exact answer `yes` turns measurement on: it creates a random installation id, writes the local state file and queues an `opted_in` event. Any other answer stores nothing. If standard input or standard output is not a terminal, the command prints that consent must be given by the person in a terminal, stores nothing and exits with status 2. Status 2 is the status the CLI already uses for a command it cannot carry out as asked. When measurement is already on for the current `schema`, the command prints the status, stores nothing new and sends nothing. | Sends `opted_in` once, within the [sending rules](#sending). |
| `openmapstack measurement off` | Turns measurement off at once, works offline, and can run non-interactively. It removes the installation id and the queue from the local state file. Running it when measurement is already off changes nothing and exits 0. | **Owner decision:** proposal: one `opted_out` event, attempted within the sending rules before the id is removed, so that later days are reported as unknown rather than as no use. Alternative: send nothing; then the report must treat every silent installation as unknown after its last event. |
| `openmapstack measurement off --delete` | As `off`, plus a [deletion request](#deletion) for the current installation id. | One deletion request. |
| `openmapstack measurement status` | Prints the state, the installation id (if any), the day consent was given, the number of queued events, the last send failure class (for example `timeout`), the field names that are sent, and the consent text. | None. |
| `openmapstack measurement reset-id` | Only when measurement is on: replaces the installation id with a new random one and queues an `opted_in` event for the new id. Events already sent under the old id stay until retention ends. With `--delete`, also sends a deletion request for the old id. | `opted_in` for the new id; a deletion request with `--delete`. |

Environment overrides, read by every command and by `openmapstack verify`:

- `OPENMAPSTACK_MEASUREMENT=off` turns measurement off for that process and its children, whatever
  the stored state. No value of this variable turns measurement on.
- `DO_NOT_TRACK` set to a non-empty value other than `0` has the same effect.

Shipped skills, templates and examples never tell an agent to run `openmapstack measurement on` or
to answer its prompt. Consent is the person's, not their agent's.

## Consent text

The exact text, shown in full:

- by `openmapstack measurement on`, before anything is stored, followed by the question;
- by `openmapstack measurement status`;
- on the user-facing page that step 2 adds to describe the feature.

It is never shown, and no question is asked, during `verify` or any other command.

```text
OpenMapStack can measure, with your permission, whether people get to a first
verified analysis and whether they come back to verify again.

If you say yes:

- After a successful `openmapstack verify` of your own project, at most once a
  day, this installation sends a random installation id, the date (no time of
  day), the OpenMapStack version, whether the verification included a clean
  rerun, whether every check passed, the message type (turned on, verified or
  turned off) and the version of the message format. It also sends one message
  now, and one when you turn measurement off.
- It never sends project names or ids, file paths, prompts, coordinates,
  dataset names or contents, or account details. Examples, test fixtures, CI
  runs and repeated runs on the same day are not sent.
- The random id is created now and stored only on this computer. It is not
  linked to any website visit. Replace it at any time with
  `openmapstack measurement reset-id`, which sends one message for the new id.
- Like anything sent over the internet, each message shows this computer's
  network (IP) address to the servers that receive it. They do not keep it.
- Messages go to [OPERATOR], at [ADDRESS]. Questions and deletion requests
  without the command: [CONTACT].
- Sending waits at most 1 second after a command has finished. If sending
  fails, your checks give the same result and exit code as before.
- Messages are kept for 12 months and then deleted. Only totals that hold no
  installation id may be kept longer.

To stop, run `openmapstack measurement off`.
To stop and have your data deleted, run `openmapstack measurement off --delete`;
it sends one deletion request for your id.

Type yes to turn measurement on. Any other answer leaves it off.
```

**Owner decision:** the text follows the proposals in this document (12 months retention, an
`opted_out` message, `verify_level`, `verify_status`, the sending limits). If a decision changes one of them, the text changes with it
before step 2 starts. `[OPERATOR]`, `[ADDRESS]` and `[CONTACT]` are filled from decisions 1 and 3;
step 2 cannot be released while any of them remains.

A change to the event fields or to this text gives the event format a new `schema` value. An
installation whose stored consent names an older `schema` is treated as `off` until the person runs
`openmapstack measurement on` again. That consent is new: it creates a new installation id and
queues an `opted_in` event for it, and the old id's events stay until retention ends.

No command except `openmapstack measurement status` prints, logs or writes the installation id.
Error messages, debug output, verification evidence and any diagnostic or bug-report output never
contain it.

## Definitions

- **Consenting installation**: an `installation_id` with an `opted_in` event.
- **Successful verification** (owner decision 7): an `openmapstack verify` run, with or without
  `--rerun` or `--metamorphic`, and without `--fast`, whose final status is `passed` or `warning`.
  `verify` reports `warning` only when no check failed, so a success never has a failed check. The
  statuses `failed` and `not_testable` are not successes. `--strict` changes the exit code, not the
  final status, so it does not change this rule.

  **Owner decision:** what counts as a success. There are three options:

  1. `passed` only. It sends no extra field, and a success means that every planned check ran and
     passed. A project like the one in #139 (91 passed, 0 failed, 1 not testable, overall
     `warning`) never reaches a first success. The rates then undercount projects whose only gaps
     are checks that could not run, such as static limits or missing optional tools. A Python
     pipeline on DuckDB, the engine the project template proposes, never reaches `passed`, because
     `project.duckdb_axis_order_explicit` never reports `passed`. A release that adds a check that
     cannot always run lowers the rates with no change in use.
  2. `passed`, or `warning` with no failed check. This counts those projects, but the reports
     cannot tell the two apart, so a shift between `passed` and `warning` does not show. A
     `warning` also comes from a check that warns about a result, for example a raster with no
     valid pixel, and from a check that could not run because project evidence was missing or the
     check itself stopped with an error. This option counts those runs too.
  3. As option 2, with the final status sent as one more enum field, `verify_status` (`passed` or
     `warning`), only in `verified` events. The report can give both rates. The cost is one more
     field, which tells the collector only whether a verified project had a check that warned or
     could not be tested.

  Proposal: option 3, because it makes the wider rate possible and keeps a first-success rate on
  `passed` alone, as a lower bound (see
  [What the measurement cannot show](#what-the-measurement-cannot-show)), for a field with two
  values. With option 2, `verify_status` leaves the field table, the consent text, the collector's
  checks, the consent decision and the step-2 acceptance, and this definition and the exclusion of
  unsuccessful runs stay as they are. With option 1, `verify_status` leaves the same places, and
  this definition and the exclusion of unsuccessful runs change to `passed` only.
- **Own project**: a project that none of the [exclusion rules](#exclusions) recognises.
- **First success**: for a consenting installation, the earliest `day` of a `verified` event on or
  after the day of its `opted_in` event. It is the first success observed after consent, which is
  not necessarily the first ever.
- **Repeat use**: a `verified` event of the same installation whose `day` is 1 to 30 days after its
  first-success `day`. Days are UTC calendar days.
- **Observed period**: for a consenting installation, the days from its `opted_in` day up to its
  `opted_out` day, or up to the report's cut-off day. Every other day is unknown for that
  installation.
- **Unknown day**: a day outside an installation's observed period, or a day the collector records
  as an outage. Reports show unknown days as unknown, never as zero. Days on which the installation
  ran a version without measurement cannot be recognised and are not unknown days; see
  [What the measurement cannot show](#what-the-measurement-cannot-show).
- **Mature first success**: a first success at least 37 days before the report's cut-off day: the
  30-day window plus an arrival allowance of 7 days for queued events. The allowance is a reporting
  convention, not a delivery guarantee: an event that arrives later still counts in later reports,
  and one that never arrives is missing (see
  [What the measurement cannot show](#what-the-measurement-cannot-show)). Only mature first
  successes enter the repeat-use rate. A first success whose installation opted out before its
  window ended has an unknown repeat-use outcome.

## Exclusions

Each rule is applied on the person's computer before anything is queued. Nothing about an excluded
run is recorded or sent, and the facts used to recognise it (variables, paths, ids) are never sent.

| Excluded | How it is recognised |
|---|---|
| Unsuccessful runs | The final status is `failed` or `not_testable`, or the run used `--fast` (decision 7). |
| CI | Any of these environment variables is set to a non-empty value: `CI` (unless its value is `false` or `0`), `GITHUB_ACTIONS`, `GITLAB_CI`, `BUILDKITE`, `CIRCLECI`, `TF_BUILD`, `JENKINS_URL`, `TEAMCITY_VERSION`, `BITBUCKET_BUILD_NUMBER`, `TRAVIS`, `APPVEYOR`, `CODEBUILD_BUILD_ID`, `DRONE`. The list is a floor: step 2 may add variables without a new approval and never removes one. |
| Fixtures | (a) `OPENMAPSTACK_MEASUREMENT=off` is set: step 2 makes the eval runner and the test suite set it for themselves and every child process, including the environment that each live-agent adapter builds for its sandbox from scratch instead of inheriting it. (b) The project file resolves inside the `evals/` or `tests/` directory of an OpenMapStack source checkout, recognised as a directory that holds both `openmapstack/__init__.py` and `evals/run.py`. (c) `OPENMAPSTACK_CLEAN_RERUN=1` is set: a verification inside a clean-rerun or variant workspace is part of an outer run, and only the outer run can count. |
| Examples | (a) The project file resolves inside an `examples/` directory of an OpenMapStack source checkout or of an installed OpenMapStack skill. (b) The project's `project.id` equals the `project.id` of a shipped example. Step 2 generates that list from `examples/*/project.yaml` at build time and a test keeps it current, so a copied example is still recognised. |
| Retries | At most one `verified` event per installation per UTC day. A successful verification on a day on which a `verified` event was already queued is not sent. A same-day retry therefore never counts, and repeat use needs a different day by definition. |

## Event fields

Every event and every deletion request carries only fields from this table. The collector rejects
any other field. The table is complete: adding a field, or changing a field's type, is a change of
this specification and needs the owner's approval like any other.

| Field | Type | Example | Reason | Never contains |
|---|---|---|---|---|
| `schema` | string, a constant per format version | `oms-measurement/1` | Lets the collector reject a format it does not know and lets consent be tied to one format. | Anything but the constant. |
| `event` | enum: `opted_in`, `verified`, `opted_out` | `verified` | `opted_in` starts the observed period and is the denominator; `verified` is a successful verification of an own project; `opted_out` ends the observed period. | Free text. |
| `installation_id` | string, a random UUID version 4 | `00000000-0000-4000-8000-000000000000` | Counts per installation: first success, repeat use, deletion. | Anything derived from hardware, accounts, host names, network addresses, paths, browsers or time. |
| `day` | string, `YYYY-MM-DD`, UTC | `2027-01-14` | First-success day, "a different day" and the 30-day window. | Time of day or time zone. |
| `openmapstack_version` | string, a released version number | `1.2.3` | Separates releases, so that a change in the rates can be set against the release that came before it. | Local build tags, commit hashes or other suffixes; a version that is not a public release is sent as `unreleased`. |
| `verify_level` | enum: `artifacts`, `rerun`; only in `verified` | `rerun` | Separates a verification of produced artifacts from one that rebuilt the project in a clean workspace. | Check names, check results or counts. |
| `verify_status` | enum: `passed`, `warning`; only in `verified` | `warning` | The final status of the successful verification, so that a report can give the rate on `passed` alone and the rate on `passed` or `warning` (decision 7). | Check names, the status of a single check, or counts. |

**Owner decision:** keep or drop `verify_level`. Proposal: keep. Without it the measurement
cannot say whether a first success included a clean rerun. `verify_status` follows decision 7: it
is sent only with option 3.

A deletion request carries `schema` and `installation_id` only.

The client sends the installed package's version as `openmapstack_version` only when it is three
dot-separated numbers and nothing else (`1.2.3`). Any other version string, such as a pre-release,
a development build or a local version with a `+` suffix, is sent as `unreleased`.

## Forbidden fields

No event or request ever has a field with one of these names:

- `project_id`
- `project_name`
- `project_title`
- `project_path`
- `path`
- `file_path`
- `cwd`
- `home_dir`
- `prompt`
- `prompt_text`
- `coordinates`
- `latitude`
- `longitude`
- `bbox`
- `geometry`
- `crs`
- `dataset_name`
- `dataset_url`
- `dataset_content`
- `source_url`
- `layer_name`
- `data_hash`
- `username`
- `email`
- `account_id`
- `hostname`
- `ip_address`
- `machine_id`
- `mac_address`
- `browser_id`
- `cookie_id`
- `session_id`
- `api_key`
- `token`
- `git_remote`
- `command_line`
- `error_message`
- `stack_trace`
- `timezone`
- `locale`

A field name is also forbidden when one of its parts is one of these. Parts are separated by `_`,
`-`, `.`, a space, or a change from a lower-case letter or digit to an upper-case letter, and
compared in lower case:

- `path`
- `dir`
- `file`
- `cwd`
- `home`
- `folder`
- `project`
- `prompt`
- `coord`
- `coords`
- `coordinate`
- `coordinates`
- `lat`
- `lon`
- `lng`
- `latitude`
- `longitude`
- `bbox`
- `extent`
- `bounds`
- `geometry`
- `geom`
- `crs`
- `epsg`
- `srid`
- `dataset`
- `data`
- `source`
- `layer`
- `table`
- `column`
- `url`
- `uri`
- `host`
- `ip`
- `mac`
- `machine`
- `user`
- `email`
- `account`
- `login`
- `name`
- `title`
- `browser`
- `cookie`
- `session`
- `token`
- `key`
- `secret`
- `password`
- `credential`
- `argv`
- `command`
- `cmd`
- `error`
- `trace`
- `message`
- `env`
- `git`
- `repo`
- `region`
- `country`
- `city`
- `location`
- `place`
- `address`
- `timezone`
- `locale`
- `time`
- `timestamp`
- `hour`
- `minute`
- `second`
- `seconds`
- `hash`
- `digest`
- `sha`
- `checksum`
- `fingerprint`
- `wkt`
- `wkb`
- `geojson`
- `geohash`
- `h3`
- `s2`
- `tile`
- `quadkey`
- `zoom`
- `os`
- `platform`

or when it contains one of these anywhere:

- `path`
- `name`
- `user`
- `mail`
- `coord`
- `prompt`
- `project`
- `dataset`
- `host`
- `address`
- `token`
- `secret`
- `password`
- `cookie`
- `browser`
- `hash`
- `geo`

## Sending

- Measurement code runs only when the state is `on`, no override is set and the run is not
  excluded.
- Only the `openmapstack verify` command-line entry point measures. A program that calls the
  verification functions in its own process, as an external evaluation harness may, never triggers
  measurement.
- In `verify`, it runs after the result has been printed or written and after the exit code has
  been fixed. It cannot change either.
- The event is first appended to the local queue, then sent in a background thread. The process
  waits at most 1 second in total for sending and then exits. Unsent events stay in the queue. The
  queue is sent again, within the same limits, at the end of every later `openmapstack` command run
  while measurement is on, no override is set and the run is not recognised as CI or a fixture, not
  only when a new event is queued. The queue holds at most 30 events; the oldest is dropped first.
- Any error in measurement code is caught. It prints nothing and changes nothing; `status` shows the
  last failure class.
- Transport: one HTTPS `POST` of a JSON object per event, certificate verified, no redirects
  followed, no cookies, a fixed `User-Agent` of `openmapstack-measurement` with no version or
  platform details, and the standard proxy environment variables respected.
- When the state is `off`, measurement code opens no socket and makes no name lookup.

**Owner decision:** the 1-second wait, the 30-event queue and the 7-day arrival allowance are
proposals (decision 6).

## Local state

- One file, `measurement.json`, in the user's state directory (`$XDG_STATE_HOME/openmapstack/`,
  by default `~/.local/state/openmapstack/`) or the platform's local application-data directory
  (on Windows `%LOCALAPPDATA%\openmapstack\`). Never in a project directory, where it could be
  committed or shared, and never in a configuration directory, which people often sync between
  computers or publish as dotfiles.
- Permissions readable and writable by the owner only.
- Contents: the state, the installation id, the `schema` the consent was given for, the consent
  day, the day of the last queued `verified` event, and the queue. Nothing about projects.

## Collector

The collector is not in this repository. Requirements on it:

- No secret in the client. The ingest address takes unauthenticated requests and the repository
  holds no ingest key, so the secret check has nothing to find.
- It stores only the event fields. It does not store IP addresses, `User-Agent` or other request
  headers, sets and reads no cookies, and adds no identifiers of its own. No analytics SDK that adds
  its own identifiers or fingerprints sits in the client or in the collector path.
- Every layer in front of the collector (hosting platform, CDN, reverse proxy, load balancer) is held
  to the same rule: it sees the IP address while it handles a request and keeps neither the address
  nor request headers afterwards, in logs or anywhere else. A layer that cannot be configured so is
  not used. The consent text says that the address is seen and not kept.
- It validates each event against the field table and checks every value against its pattern:
  - the fields are exactly those of the event kind: all seven in `verified`; all but `verify_level`
    and `verify_status` in `opted_in` and `opted_out`; `schema` and `installation_id` in a deletion
    request;
  - `schema` is a format the collector knows, and `event`, `verify_level` and `verify_status` are
    from their enums;
  - `installation_id` matches `^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`;
  - `day` is a valid `YYYY-MM-DD` date, not before the release of the first version with
    measurement and not after the day after it was received;
  - `openmapstack_version` matches `^[0-9]+\.[0-9]+\.[0-9]+$` or is `unreleased`.

  It rejects, without storing, any event that fails one of these checks. Request bodies are limited
  to 1 KiB (proposal, decision 6).
- It records the days on which it could not receive events, so that reports label them unknown.
- It is never the website's analytics system or the service behind it, and its data is never
  joined with website data.

**Owner decision:** who operates the collector and at which address. The address is fixed in
the released package; until it is decided, step 2 cannot be released. The collector's operator
settles its privacy duties under data protection law before step 2 is released.

## Retention

**Owner decision:** proposal: events are kept for 12 months from their `day` and then deleted.
Counts without installation ids may be kept longer. Any collector access log is kept for at most 7
days and contains no IP addresses.

## Deletion

- `openmapstack measurement off --delete` and `openmapstack measurement reset-id --delete` send a
  deletion request for the installation id. The collector deletes every event with that id.
  **Owner decision:** proposal: within 30 days, keeping no record of the request except a
  count.
- `openmapstack measurement status` shows the id, so a person can also ask for deletion without the
  command. **Owner decision:** the contact route for that. It must not be a public issue or
  any other public place, because posting the id there would join it with a public account.
- Once a person has removed or replaced an id without a deletion request, nothing links them to the
  old events. Those events cannot be found for that person and are deleted when retention ends.

## Reserved names

These names belong to the measurement feature. Until step 2 is approved, no code in `openmapstack/`,
`evals/` or `scripts/` uses them:

- `openmapstack measurement`
- `OPENMAPSTACK_MEASUREMENT`
- `measurement.json`
- `oms-measurement/1`
- `installation_id`

## What the measurement cannot show

- **Cohort maturity.** Repeat use is known only for mature first successes. Recent first successes
  are reported as not yet known, and a cohort's rate can change until it is mature.
- **Exclusions.** Excluded runs are invisible, and the rules are heuristics. A CI system that sets
  none of the listed variables counts as a person. A copied example with a changed `project.id`
  outside an `examples/` directory counts as an own project. A scheduled job on a workstation
  counts as repeat use. Failed verifications are never sent, so no failure rate can be computed.
- **Opt-in bias.** People who opt in are not a random sample of users; they are likely more engaged
  and more willing to share. The rates describe consenting installations only and are never
  extrapolated to all users, downloads or website visitors.
- **Installations are not people.** One person on two computers is two installations; a shared
  computer is one; `reset-id` starts a new one.
- **Copied state.** A state file copied to another computer (a synced home directory, a disk image,
  a container built from a workstation) gives both computers one installation id, and the copy runs
  under a consent its owner may never have given. The id holds nothing machine-specific, by rule 3,
  so the copy cannot be recognised. Keeping the file in the state directory makes this less likely,
  not impossible.
- **People and agents.** The measurement cannot tell whether a person or their agent ran `verify`,
  or whether a person or a program driving a terminal answered `yes`.
- **Verification is not correctness.** A successful verification means that no declared check
  failed, not that the analysis answers its question well. With `warning`, it does not even mean
  that every check ran.
- **First observed, not first ever.** A person who used OpenMapStack before opting in has their
  first success after consent counted as first.
- **Unknown periods.** Days before opt-in, after opt-out and during collector outages are unknown.
- **Versions without measurement.** A version without measurement code, older or newer, sends
  nothing, so a day on which the installation ran one looks like a day without use. No field can
  mark such days, and the rates count them as no use.
- **Events that never leave the computer.** A queued event is sent only when a later `openmapstack`
  command runs with network access, and the oldest events are dropped from a full queue. If the
  person stops using OpenMapStack, uninstalls it or works offline from then on, the last events
  never arrive. Those are often a first success or a repeat
  use, so the missing events make both rates lower than they are. The report cannot tell such an
  installation from one that stopped before verifying.
- **UTC days.** "A different day" uses UTC calendar days, not the person's local day.
- **One `verified` event per day.** Only the first successful verification of a UTC day is sent
  (see Retries under [Exclusions](#exclusions)). With option 3 of decision 7, a `warning` run
  followed by a `passed` run on the same day is sent as `warning`; an `artifacts` run followed by a
  `rerun` run is sent as `artifacts`. A first success on `passed` alone, or with a clean rerun, can
  therefore show up later than it happened or not at all: those first-success rates are lower
  bounds, and their repeat-use rates can be off in either direction.

## Step 2 acceptance

Step 2 is a separate pull request, started only after the gate at the top is met. It is accepted
when:

- with no opt-in, a `verify` run under a network block (every socket refused) sends nothing,
  opens no socket, and gives the same result and exit code as without measurement code;
- tests cover opt-out, offline runs, repeated runs on one day, a return visit on a later day, and a
  collector that is down or never answers (the exit code is unchanged and the added wall time stays
  within the sending limit);
- `on` refuses without a terminal, and no environment variable turns measurement on;
- a test runs a child process through each live-agent adapter's sandbox and through a clean rerun,
  and shows that the child sees `OPENMAPSTACK_MEASUREMENT=off`; a verification function called in
  process does not measure;
- a test fails if a field outside the field table, or a forbidden field, appears in an event;
- tests show that a run that none of the exclusion rules matches, whose final status is therefore
  `passed` or `warning`, queues one `verified` event with that status as `verify_status`, and that a
  `failed` or `not_testable` run queues nothing;
- reports label days outside the observed period and outage days unknown, never zero;
- the operator gives a written description of the collector and of every layer in front of it
  that shows the collector requirements hold, including that no layer keeps IP addresses, and the
  consent text names the operator, the address and the contact route with no placeholder left;
- the repository's four security checks (dependencies, secrets, static analysis, skill bundle) pass,
  and the secret check finds no collector key;
- the report, which is not in this repository, shows website counts and consenting-installation
  counts separately, each with its own denominator.

## Decisions left to the owner

1. The collector: who operates it and at which address.
2. Retention: 12 months for events, 7 days for access logs (proposal).
3. Deletion: 30 days to act on a request (proposal) and the non-public contact route.
4. Whether `off` sends one `opted_out` event (proposal: yes).
5. Whether `verify_level` is sent (proposal: yes).
6. The sending limits: 1 second of waiting, 30 queued events, a 7-day arrival allowance and a
   1 KiB request body (proposal).
7. What counts as a successful verification: `passed` only; `passed` or `warning`; or `passed` or
   `warning` with `verify_status` sent (proposal: the last).

## What the step-1 guard checks

`tests/test_measurement_spec.py` reads this file and checks:

- the forbidden field names, name parts and substrings are exactly the pinned lists;
- the default sentence, the `off` default, the terminal check's limit, the four rules, the
  exact-`yes` answer, the refusal without a terminal, the off-only override, the fail-closed state
  file, the repeat-use definition, the three options of decision 7 in full, its proposal and what
  options 1 and 2 would change, the note that `verify_status` is sent only with option 3, the
  consent text's sentence on the IP address, the rule for layers in front of the collector, the
  operator's privacy duties, the gate sentence and the sentence that merging is not the approval
  are present word for word, and no approval or decision is given to anyone but the repository
  owner;
- the success definition and the exclusion row for unsuccessful runs are exactly the pinned text,
  so a sentence added to either fails too;
- decision 7 proposes the same option in the definitions and in the list of owner decisions, and
  that option agrees with the field table, the success definition, the exclusion of unsuccessful
  runs, the consent text and its decision, the collector's enum check and the step-2 acceptance;
- the event-field table holds exactly the seven fields above with their pinned types and
  never-contains cells, each row has one backticked name and all five columns filled, no field is
  forbidden by name, part or substring, the examples match the value patterns the collector
  enforces, and each enum example is one of its type's values;
- the reserved names are exactly the pinned list, and no Python file in `openmapstack/`, `evals/` or
  `scripts/` contains one of them or the string `"measurement"` as a whole literal (a subcommand
  name);
- the Python modules in `openmapstack/` import exactly the pinned set of network-capable modules
  (a loopback server for delivery checks and the database clients of two connectors, all used for
  the person's own work), whether as an import or as an attribute of an imported package, load no
  module dynamically except `openmapstack.*`, call no `exec`, `eval` or `compile` builtin, and hold
  no string literal that starts with `curl` or `wget`;
- no text file under `skills/`, `templates/` or `examples/` contains `openmapstack measurement`.

It does not check: network access through libraries outside the pinned list (for example a DuckDB
extension, GDAL's `/vsicurl/` and other virtual file systems, pandas, geopandas or fsspec reading a
URL, a browser driven by the visual checks, or QGIS), subprocesses other than `curl` and `wget`,
deliberately obfuscated code such as a command name assembled from pieces, a measurement
subcommand under a name other than the reserved ones, code outside the scanned directories, a
sentence added elsewhere that contradicts a pinned one, or whether the wording of this
specification is right. Review covers those.
