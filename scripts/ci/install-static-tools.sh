#!/usr/bin/env bash
# Install the pinned static-analysis tools (Bandit, zizmor) of #290 into a new, isolated venv at
# the caller's explicit path. Every wheel, dependencies included, is checked against its sha256
# in security/static/requirements.txt; nothing is built from source.
set -euo pipefail
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
  echo 'This CI installer supports Linux x86_64 only.' >&2
  exit 1
fi
: "${1:?Usage: install-static-tools.sh /absolute/path/to/new-venv}"
requirements="$(cd "$(dirname "$0")/../.." && pwd)/security/static/requirements.txt"
python3 -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' || {
  echo 'The pinned wheels are for CPython 3.12.' >&2
  exit 1
}
python3 -m venv "$1"
"$1/bin/python" -m pip install --quiet --disable-pip-version-check --no-cache-dir \
  --require-hashes --only-binary :all: -r "$requirements"
bandit_version=$(sed -n 's/^bandit==\([^ ]*\) .*/\1/p' "$requirements")
zizmor_version=$(sed -n 's/^zizmor==\([^ ]*\) .*/\1/p' "$requirements")
[[ $("$1/bin/bandit" --version | head -n 1) == "bandit $bandit_version" ]]
[[ $("$1/bin/zizmor" --version) == "zizmor $zizmor_version" ]]
echo "Installed bandit $bandit_version and zizmor $zizmor_version"
