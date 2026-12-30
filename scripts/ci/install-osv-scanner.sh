#!/usr/bin/env bash
# Install the reviewed Linux x86_64 osv-scanner release at the caller's explicit path.
# scripts/security/dependencies.py checks the same version and sha256 before each scan.
set -euo pipefail
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
  echo 'This CI installer supports Linux x86_64 only.' >&2
  exit 1
fi
: "${1:?Usage: install-osv-scanner.sh /absolute/path/to/osv-scanner}"
version=2.8.1
asset="osv-scanner_linux_amd64"
sha256=57f5f728d1d2e5fe74c38e9e900d3ce707316b206360cfc3a798eb997d183b1f
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
curl --fail --location --retry 3 --connect-timeout 20 --max-time 180 \
  "https://github.com/google/osv-scanner/releases/download/v${version}/${asset}" \
  --output "$stage/$asset"
printf '%s  %s\n' "$sha256" "$stage/$asset" | sha256sum --check --strict
mkdir -p "$(dirname "$1")"
install -m 0755 "$stage/$asset" "$1"
[[ $("$1" --version | head -n 1) == "osv-scanner version: $version" ]]
