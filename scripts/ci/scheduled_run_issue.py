#!/usr/bin/env python3
"""Open, update or close the one issue that tracks a scheduled run that did not succeed.

Usage: scheduled_run_issue.py --job NAME --status RESULT --run-url URL [--author LOGIN]

A scheduled run that fails says so in no place anyone reads, so a weekly job can stay
red for months. RESULT is the job's result as GitHub gives it (`needs.<job>.result`).
Anything but `success` -- failure, cancelled (also a job stopped at its time limit),
skipped, or a value GitHub adds later -- opens an issue for the job, or adds a comment
naming the result to the open one. `success` comments on the open issue and closes it.
The issue is found by a marker in its body, and only an issue opened by AUTHOR (the
workflow's own account by default) counts, so nobody else's issue is closed in its
place. Needs GITHUB_TOKEN with issues: write, and GITHUB_REPOSITORY.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Callable

Request = Callable[[str, str, dict | None], tuple[int, Any]]


def marker(job: str) -> str:
    return f"<!-- scheduled-run: {job} -->"


def http_request(token: str) -> Request:
    def request(method: str, url: str, body: dict | None = None) -> tuple[int, Any]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "openmapstack-scheduled-run"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        call = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(call, timeout=30) as response:
                text = response.read().decode("utf-8")
                return response.status, json.loads(text) if text else None
        except urllib.error.HTTPError as error:
            return error.code, None
    return request


WORKFLOW_ACCOUNT = "github-actions[bot]"


def open_issue(request: Request, api: str, job: str, author: str = WORKFLOW_ACCOUNT) -> int | None:
    """The number of the open issue that `author` opened with the job's marker, or None."""
    page = 1
    while True:
        status, issues = request("GET", f"{api}/issues?state=open&per_page=100&page={page}", None)
        if status != 200:
            raise RuntimeError(f"listing open issues: HTTP {status}")
        for issue in issues:
            if ("pull_request" not in issue and (issue.get("user") or {}).get("login") == author
                    and marker(job) in (issue.get("body") or "")):
                return issue["number"]
        if len(issues) < 100:
            return None
        page += 1


def report(request: Request, repo: str, job: str, status: str, run_url: str,
           author: str = WORKFLOW_ACCOUNT) -> str:
    """Write what the run means for the issue, and say what was done."""
    api = f"https://api.github.com/repos/{repo}"
    status = (status or "").strip() or "unknown"
    number = open_issue(request, api, job, author)
    if status != "success":
        if number is None:
            body = (f"{marker(job)}\nThe scheduled `{job}` run ended `{status}`: {run_url}\n\n"
                    "This issue is opened by the workflow when a scheduled run ends in anything but "
                    "success (a run stopped at its time limit ends `cancelled`), gets a comment on "
                    "each further such run, and is closed when a scheduled run passes again. Read the "
                    "failed step in the run's log; a red run that is only upstream drift still wants a "
                    "decision recorded here.")
            code, created = request("POST", f"{api}/issues", {"title": f"Scheduled {job} run is failing", "body": body})
            if code != 201:
                raise RuntimeError(f"opening the issue: HTTP {code}")
            return f"{job}: opened #{created['number']}"
        code, _ = request("POST", f"{api}/issues/{number}/comments", {"body": f"Ended `{status}` again: {run_url}"})
        if code != 201:
            raise RuntimeError(f"commenting on #{number}: HTTP {code}")
        return f"{job}: commented on #{number}"
    if number is None:
        return f"{job}: passed, no open issue"
    code, _ = request("POST", f"{api}/issues/{number}/comments", {"body": f"Passed again: {run_url}. Closing."})
    if code != 201:
        raise RuntimeError(f"commenting on #{number}: HTTP {code}")
    code, _ = request("PATCH", f"{api}/issues/{number}", {"state": "closed", "state_reason": "completed"})
    if code != 200:
        raise RuntimeError(f"closing #{number}: HTTP {code}")
    return f"{job}: closed #{number}"


def main(argv: list[str] | None = None, request: Request | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--job", required=True)
    parser.add_argument("--status", required=True)
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--author", default=WORKFLOW_ACCOUNT)
    args = parser.parse_args(argv)
    repo = os.environ.get("GITHUB_REPOSITORY")
    token = os.environ.get("GITHUB_TOKEN")
    if request is None:
        if not (repo and token):
            print("GITHUB_TOKEN and GITHUB_REPOSITORY are needed", file=sys.stderr)
            return 2
        request = http_request(token)
    try:
        print(report(request, repo, args.job, args.status, args.run_url, args.author))
    except (RuntimeError, OSError, ValueError) as error:
        print(f"could not write the scheduled-run issue: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
