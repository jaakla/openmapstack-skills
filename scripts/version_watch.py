#!/usr/bin/env python3
"""Weekly version watch: live upstream versions of registry tools and listed data sources.

The watch only reports. For each tool whose live latest version is newer than
the version it was reviewed at, and for each data source that stopped
answering, moved or announced a deprecation, it opens one `pins` issue, or
updates the open one for the same tool or source. It never edits the registry:
a new version is recorded only after the entry's evidence passes against it,
in the pull request that closes the issue.

A lookup that fails on the network is listed in the run summary and opens
nothing; the other lookups go on. An issue that cannot be listed or written is
named in the summary too, the other issues are still written, and the run then
exits 1 so that the failure is seen. `--dry-run` prints what would be opened or
updated and writes nothing to GitHub.

Where to look comes from `registry/watch.yaml`: a tool listed under `tools`
uses that source; any other tool is a `python-package` on PyPI under its id,
or else the GitHub repository of its homepage. A GitHub source may name a
release line (`github:owner/repo@3.44`): only versions on that line count, so
a tool reviewed on a long-term line is compared with that line's newest
release, not with a newer major version.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import http.client
import json
import os
from pathlib import Path
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

from packaging.version import InvalidVersion, Version
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import tool_registry  # noqa: E402

WATCH_FILE = ROOT / "registry/watch.yaml"
GUIDE = "skills/open-map-stack/references/data-sources.md"
LABEL = "pins"
USER_AGENT = "openmapstack-version-watch"
SOURCE_KINDS = ("pypi", "github")
NETWORK_ERRORS = (OSError, http.client.HTTPException)
# Answers that say more about the client or the moment than about the source:
# bot walls, rate limits and outages. Reported, never turned into an issue.
TRANSIENT = {401, 403, 408, 429}


@dataclass
class Response:
    status: int
    headers: dict
    body: bytes
    url: str

    def json(self):
        return json.loads(self.body)

    def header(self, name):
        return next((v for k, v in self.headers.items() if k.lower() == name.lower()), None)


class WatchError(Exception):
    """A lookup that could not be completed; reported, never turned into an issue."""


def http_fetch(url, *, method="GET", headers=None, data=None, timeout=30):
    """Fetch with urllib; HTTP error statuses return a Response, transport errors raise."""
    request = urllib.request.Request(url, method=method, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return Response(response.status, dict(response.headers), response.read(), response.geturl())
    except urllib.error.HTTPError as error:
        return Response(error.code, dict(error.headers or {}), error.read(), url)


# ---------------------------------------------------------------- versions

def inert(value, limit=160):
    """Text from an upstream answer, made safe to show inside a Markdown code span.

    Page titles, redirect URLs, header values and links are written by others: they
    must not end the code span, open a table cell, hide an HTML comment (such as this
    watch's own issue marker) or run onto a new line. Those characters are
    percent-encoded, whitespace is collapsed, and long values are shortened.
    """
    text = " ".join(str(value).split())
    text = "".join(ch for ch in text if ch.isprintable())
    for ch in "`<>|":
        text = text.replace(ch, f"%{ord(ch):02X}")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def plain_label(label, version):
    """Keep upstream's spelling of a version only when it is plain version text."""
    label = str(label or "")
    return label if re.fullmatch(r"[\w.+-]{1,64}", label) else str(version)


def plain_https(url, fallback):
    """Keep an upstream link only when it is a plain https URL; otherwise use our own."""
    url = str(url or "")
    return url if re.fullmatch(r"https://[\w.-]+(?:[/?#][\w./%~+:=&?#-]*)?", url) and len(url) <= 300 else fallback


def stable_version(text):
    """Return the first release version in `text` (a tag, or "0.3.2 (also 1.0.0rc2)"), or None."""
    for candidate in re.findall(r"\d+(?:\.\d+)+[\w.+-]*", str(text or "")):
        try:
            version = Version(candidate)
        except InvalidVersion:
            continue
        return None if version.is_prerelease or version.is_devrelease else version
    return None


@dataclass
class Latest:
    version: Version
    label: str  # as upstream writes it
    date: str | None
    link: str
    where: str


def latest_pypi(fetch, name):
    response = fetch(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json")
    if response.status != 200:
        raise WatchError(f"PyPI answered HTTP {response.status} for {name}")
    data = response.json()
    label = data["info"]["version"]
    version = stable_version(label)
    if version is None:
        raise WatchError(f"PyPI's latest {name} is not a release version: `{inert(label)}`")
    uploads = [f["upload_time_iso_8601"] for f in data.get("releases", {}).get(label, []) if f.get("upload_time_iso_8601")]
    urls = data["info"].get("project_urls") or {}
    link = next((u for k, u in urls.items() if re.search(r"change|release|news|history", k, re.I)), None)
    label = plain_label(label, version)
    return Latest(version, label, min(uploads)[:10] if uploads else None,
                  plain_https(link, f"https://pypi.org/project/{name}/{label}/"), f"PyPI `{name}`")


def on_line(version, line):
    """True when `version` is on the release line `line` ("3.44" holds 3.44.0 and 3.44.17), or no line is set."""
    if line is None:
        return True
    parts = tuple(int(part) for part in line.split("."))
    return version.release[:len(parts)] == parts


def latest_github(fetch, repo, token=None, line=None):
    """The highest release version among the latest GitHub release and all tags.

    Some projects keep tagging after they stop publishing GitHub releases, so
    the latest release alone can be years behind (tippecanoe). With `line`,
    only versions on that release line count.
    """
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    api = f"https://api.github.com/repos/{repo}"
    release = fetch(f"{api}/releases/latest", headers=headers)
    if release.status not in (200, 404):
        raise WatchError(f"GitHub answered HTTP {release.status} for {repo} releases")
    candidates = []
    if release.status == 200:
        data = release.json()
        version = stable_version(data.get("tag_name")) or stable_version(data.get("name"))
        if version and not data.get("prerelease") and on_line(version, line):
            candidates.append(Latest(version, plain_label(data["tag_name"], version), (data.get("published_at") or "")[:10] or None,
                                     plain_https(data.get("html_url"), f"https://github.com/{repo}/releases"), f"GitHub `{repo}`"))
    url = f"{api}/git/matching-refs/tags"
    while url:
        tags = fetch(url, headers=headers)
        if tags.status != 200:
            raise WatchError(f"GitHub answered HTTP {tags.status} for {repo} tags")
        for ref in tags.json():
            tag = ref["ref"].removeprefix("refs/tags/")
            if re.fullmatch(r"[A-Za-z_-]*v?\d+(?:\.\d+)+", tag):
                version = stable_version(tag)
            elif re.fullmatch(r"[A-Za-z_-]*v?\d+(?:_\d+)+", tag):
                version = stable_version(re.sub(r"(?<=\d)_(?=\d)", ".", tag))
            else:
                version = None
            if version and on_line(version, line):
                candidates.append(Latest(version, tag, None, f"https://github.com/{repo}/releases/tag/{tag}", f"GitHub `{repo}` tags"))
        match = re.search(r'<([^>]+)>;\s*rel="next"', tags.header("Link") or "")
        url = match.group(1) if match else None
    if not candidates:
        raise WatchError(f"GitHub {repo} has no release version" + (f" on the {line} line" if line else ""))
    # Prefer the release record (it has a date) when a tag names the same version.
    return max(candidates, key=lambda c: (c.version, c.date is not None))


def source_for(entry, overrides):
    if entry["id"] in overrides:
        return overrides[entry["id"]]
    if entry["kind"] == "python-package":
        return f"pypi:{entry['id']}"
    match = re.match(r"https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?$", entry["homepage"])
    return f"github:{match.group(1)}" if match else None


LINE = re.compile(r"\d+(?:\.\d+)*")


def split_source(source):
    """Return (kind, name, line) from "kind:name" or "github:owner/repo@line"; line is None when absent."""
    kind, _, rest = source.partition(":")
    name, at, line = rest.partition("@")
    return kind, name, (line if at else None)


def lookup(fetch, source, token=None):
    kind, name, line = split_source(source)
    if line is not None and (kind != "github" or not LINE.fullmatch(line)):
        raise ValueError(f"a release line is only for a github source, as digits and dots: {source!r}")
    if kind == "pypi":
        return latest_pypi(fetch, name)
    if kind == "github":
        return latest_github(fetch, name, token, line)
    raise ValueError(f"unknown source kind {kind!r}")


# ---------------------------------------------------------------- data sources

def same_root(a, b):
    a, b = urllib.parse.urlsplit(a), urllib.parse.urlsplit(b)
    return (a.netloc.lower(), a.path.rstrip("/")) == (b.netloc.lower(), b.path.rstrip("/"))


def check_source(fetch, source):
    """Return a list of findings (empty when the source looks unchanged); raise WatchError on a transient failure."""
    url = source["url"]
    try:
        response = fetch(url, headers={"Accept": "application/json, text/html;q=0.8"})
    except NETWORK_ERRORS as error:
        reason = getattr(error, "reason", error)
        if isinstance(reason, socket.gaierror) and reason.errno == socket.EAI_NONAME:
            return [f"has a host name that does not resolve ({urllib.parse.urlsplit(url).hostname})"]
        raise WatchError(f"{url}: {reason}") from error
    if response.status in TRANSIENT or response.status >= 500:
        raise WatchError(f"{url}: HTTP {response.status}")
    findings = []
    if response.status >= 400:
        title = re.search(rb"<title>(.*?)</title>", response.body, re.I | re.S)
        findings.append(f"answers HTTP {response.status}" + (f" (`{inert(title.group(1).decode('utf-8', 'replace'))}`)" if title else ""))
        return findings
    if not same_root(url, response.url):
        findings.append(f"redirects to `{inert(response.url)}`")
    for header in ("Deprecation", "Sunset"):
        if response.header(header):
            findings.append(f"sends a `{header}: {inert(response.header(header))}` header")
    try:
        document = response.json()
    except ValueError:
        document = None
    if isinstance(document, dict):
        if document.get("deprecated") is True:
            findings.append("marks itself `deprecated: true`")
        for link in document.get("links", []):
            if link.get("rel") in ("root", "self") and link.get("href") and not same_root(url, link["href"]):
                findings.append(f"names `{inert(link['href'])}` as its {link['rel']}")
                break
    return findings


# ---------------------------------------------------------------- issues

def marker(kind, ident):
    return f"<!-- version-watch: {kind}:{ident} -->"


class GitHubIssues:
    def __init__(self, fetch, repo, token):
        self.fetch, self.repo, self.token = fetch, repo, token
        self.api = f"https://api.github.com/repos/{repo}"

    def _headers(self):
        return {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {self.token}"}

    def _call(self, what, url, ok=(200,), **kwargs):
        """One API call. Every failure, transport errors included, becomes a WatchError,
        so the run reports it and carries on with the other issues."""
        try:
            response = self.fetch(url, headers={**self._headers(), **kwargs.pop("headers", {})}, **kwargs)
        except NETWORK_ERRORS as error:
            raise WatchError(f"{what}: {error}") from error
        if response.status not in ok:
            raise WatchError(f"{what}: HTTP {response.status}")
        try:
            return response, response.json()
        except ValueError as error:
            raise WatchError(f"{what}: the answer is not JSON") from error

    def open_pins(self):
        """{marker: issue number} for every open `pins` issue the watch wrote."""
        found, url = {}, f"{self.api}/issues?state=open&labels={LABEL}&per_page=100"
        while url:
            response, listed = self._call(f"listing open {LABEL} issues", url)
            for issue in listed:
                for mark in re.findall(r"<!-- version-watch: [^>]+ -->", issue.get("body") or ""):
                    found.setdefault(mark, issue["number"])
            match = re.search(r'<([^>]+)>;\s*rel="next"', response.header("Link") or "")
            url = match.group(1) if match else None
        return found

    def write(self, number, title, body):
        payload = {"title": title, "body": body}
        if number is None:
            payload["labels"] = [LABEL]
        what = f"updating #{number}" if number else "opening an issue"
        _, written = self._call(what, f"{self.api}/issues" + (f"/{number}" if number else ""), ok=(200, 201),
                                method="PATCH" if number else "POST", headers={"Content-Type": "application/json"},
                                data=json.dumps(payload).encode())
        if not isinstance(written, dict) or "number" not in written:
            raise WatchError(f"{what}: the answer names no issue number")
        return written["number"]


def tool_issue(entry, source, live, compared, run_url):
    """`compared` is the version the live one is newer than: the reviewed one, else the recorded latest."""
    review = entry.get("review") or {}
    upstream = entry.get("upstream") or {}
    reviewed = review.get("version", "not reviewed")
    evidence = review.get("evidence") or []
    rows = [
        f"| Reviewed (`review.version`) | {reviewed} | {review.get('date', '')} (review) |",
        f"| Recorded latest (`upstream.latest_version`) | {upstream.get('latest_version', '')} | {upstream.get('latest_release', '')} |",
        f"| Live latest ({live.where}) | **{live.label}** | {live.date or ''} |",
    ]
    lines = [
        marker("tool", entry["id"]),
        f"The weekly version watch found a newer upstream version of **{entry['name']}** (`registry/tools/{entry['id']}.yaml`).",
        "",
        "| | Version | Date |",
        "|---|---|---|",
        *rows,
        "",
        f"Changelog: {live.link}",
        "",
        "**Pre-test before recording it.** In the pull request that closes this issue, run the entry's evidence "
        f"against {live.label}, then record the new `review` and `upstream` blocks only if it passes:",
        "",
        *([f"- `{path}`" for path in evidence] or ["- (the entry lists no evidence: review the tool before pinning it)"]),
        "",
        f"Looked up from `{source}`. Last checked by {run_url or 'a local run'}.",
    ]
    title = f"pins: {entry['id']} {compared} → {live.version}"
    return title, "\n".join(lines) + "\n"


def source_issue(source, findings, run_url):
    lines = [
        marker("source", source["id"]),
        f"The weekly version watch found a change in the data source **{source['name']}**, "
        f"`{source['url']}`, named in `{GUIDE}`:",
        "",
        *[f"- it {finding}" for finding in findings],
        "",
        "Check the provider's own notice, then update the URL in the shipped guidance and in "
        "`registry/watch.yaml` in the same pull request, or record why the change does not matter.",
        "",
        f"Last checked by {run_url or 'a local run'}.",
    ]
    return f"pins: data source {source['id']} {findings[0].split(' (')[0]}", "\n".join(lines) + "\n"


# ---------------------------------------------------------------- the run

@dataclass
class Report:
    tools: list = field(default_factory=list)    # (id, source, reviewed, live label or '', status)
    sources: list = field(default_factory=list)  # (id, url, status)
    errors: list = field(default_factory=list)   # (what, message)
    actions: list = field(default_factory=list)  # human-readable lines
    issue_failures: int = 0                      # GitHub issue calls that failed

    def markdown(self, dry_run):
        out = ["# Version watch" + (" (dry run)" if dry_run else ""), "",
               "| Tool | Source | Reviewed | Live latest | Result |", "|---|---|---|---|---|"]
        out += [f"| {t} | `{s}` | {r} | {l} | {st} |" for t, s, r, l, st in self.tools]
        out += ["", "| Data source | URL | Result |", "|---|---|---|"]
        out += [f"| {i} | {u} | {st} |" for i, u, st in self.sources]
        out += ["", "## Not checked", ""] + ([f"- {w}: {m}" for w, m in self.errors] or ["- none"])
        out += ["", "## Issues", ""] + (self.actions or ["- none"])
        return "\n".join(out) + "\n"


def load_watch(path=WATCH_FILE, entries=None):
    """Return (overrides, sources, problems) from registry/watch.yaml."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    overrides, sources, problems = data.get("tools") or {}, data.get("sources") or [], []
    for tool_id, source in overrides.items():
        if entries is not None and tool_id not in entries:
            problems.append(f"watch.yaml: tools.{tool_id} is not a registry entry")
        kind, name, line = split_source(source)
        if kind not in SOURCE_KINDS or not name:
            problems.append(f"watch.yaml: tools.{tool_id}: {source!r} is not one of {', '.join(k + ':<name>' for k in SOURCE_KINDS)}")
        elif line is not None and (kind != "github" or not LINE.fullmatch(line)):
            problems.append(f"watch.yaml: tools.{tool_id}: {source!r}: a release line (@3.44) is only for a github source")
    ids = [s.get("id") for s in sources]
    for source in sources:
        if not {"id", "name", "url"} <= set(source):
            problems.append(f"watch.yaml: source {source} needs id, name and url")
    if len(ids) != len(set(ids)):
        problems.append("watch.yaml: source ids must be unique")
    return overrides, sources, problems


def run(fetch, *, entries, overrides, sources, issues=None, dry_run=True, token=None, run_url=None):
    report = Report()
    pending = []  # (marker, title, body)
    for tool_id, entry in sorted(entries.items()):
        source = source_for(entry, overrides)
        reviewed_label = (entry.get("review") or {}).get("version") or (entry.get("upstream") or {}).get("latest_version") or ""
        if source is None:
            report.errors.append((tool_id, "no lookup source: add one under `tools` in registry/watch.yaml"))
            report.tools.append((tool_id, "-", reviewed_label, "", "no source"))
            continue
        try:
            live = lookup(fetch, source, token)
        except (WatchError, *NETWORK_ERRORS, ValueError, KeyError) as error:
            report.errors.append((tool_id, str(error)))
            report.tools.append((tool_id, source, reviewed_label, "", "lookup failed"))
            continue
        reviewed = stable_version(reviewed_label)
        if reviewed is None:
            status = "no comparable reviewed version"
        elif live.version > reviewed:
            status = "newer upstream"
            pending.append((marker("tool", tool_id), *tool_issue(entry, source, live, reviewed_label, run_url)))
        elif live.version < reviewed:
            status = "lookup older than the review: check the source"
        else:
            status = "current"
        report.tools.append((tool_id, source, reviewed_label, live.label, status))
    for source in sources:
        try:
            findings = check_source(fetch, source)
        except WatchError as error:
            report.errors.append((source["id"], str(error)))
            report.sources.append((source["id"], source["url"], "check failed"))
            continue
        report.sources.append((source["id"], source["url"], "; ".join(findings) or "answers"))
        if findings:
            pending.append((marker("source", source["id"]), *source_issue(source, findings, run_url)))
    existing = {}
    if pending and issues is not None:
        try:
            existing = issues.open_pins()
        except WatchError as error:
            # Without the open issues a write could duplicate one; report the changes instead.
            report.issue_failures += 1
            report.actions += [f"- not written, {error}: {title}" for _, title, _ in pending]
            return report
    for mark, title, body in pending:
        number = existing.get(mark)
        if dry_run or issues is None:
            report.actions.append(f"- would {'update #' + str(number) if number else 'open'}: {title}")
            continue
        try:
            written = issues.write(number, title, body)
            report.actions.append(f"- {'updated' if number else 'opened'} #{written}: {title}")
        except WatchError as error:
            report.issue_failures += 1
            report.actions.append(f"- not written, {error}: {title}")
    return report


def main(argv=None, fetch=http_fetch, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print what would be opened; write nothing to GitHub")
    parser.add_argument("--summary", type=Path, help="also append the report to this file (GITHUB_STEP_SUMMARY)")
    args = parser.parse_args(argv)
    entries, problems = tool_registry.load_entries(root)
    overrides, sources, watch_problems = load_watch(root / "registry/watch.yaml", entries)
    problems += watch_problems
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 2
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not args.dry_run and not (token and repo):
        print("GITHUB_TOKEN and GITHUB_REPOSITORY are needed to open issues; use --dry-run to only report", file=sys.stderr)
        return 2
    issues = GitHubIssues(fetch, repo, token) if token and repo else None
    report = run(fetch, entries=entries, overrides=overrides, sources=sources, issues=issues,
                 dry_run=args.dry_run, token=token, run_url=os.environ.get("GITHUB_RUN_URL"))
    text = report.markdown(args.dry_run)
    print(text)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as handle:
            handle.write(text)
    checked = [t for t in report.tools if t[4] not in ("lookup failed", "no source")]
    return 1 if (report.tools and not checked) or report.issue_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
