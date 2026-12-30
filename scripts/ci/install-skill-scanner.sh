#!/usr/bin/env bash
# Install the reviewed Cisco AI Defense skill-scanner into its own venv at the
# caller's explicit path. Every package is pinned by version and sha256 in
# security/skills/requirements.txt; pip refuses any file whose hash differs and
# installs no dependency that the file does not list. pip's install report,
# <venv>/install-report.json, records the sha256 of the scanner wheel it
# installed; scripts/security/skills.py compares it with TOOL_SHA256.
set -euo pipefail
: "${1:?Usage: install-skill-scanner.sh /absolute/path/to/venv}"
version=2.3.4
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
python3 -m venv "$1"
"$1/bin/python" -m pip install --quiet --no-cache-dir --disable-pip-version-check \
  --require-hashes --only-binary :all: --no-deps \
  --report "$1/install-report.json" \
  -r "$root/security/skills/requirements.txt"
"$1/bin/python" -m pip check --disable-pip-version-check
[[ $("$1/bin/skill-scanner" --version) == "skill-scanner $version" ]]
echo "skill-scanner $version installed in $1"
