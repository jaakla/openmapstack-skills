#!/usr/bin/env bash
# Install the reviewed Linux x86_64 gitleaks release at the caller's explicit path.
# scripts/security/secrets.py records the same version and archive sha256 in its
# result and checks the binary's sha256 again before every run;
# tests/test_security_secrets.py keeps the three in step.
set -euo pipefail
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
  echo 'This CI installer supports Linux x86_64 only.' >&2
  exit 1
fi
: "${1:?Usage: install-gitleaks.sh /absolute/path/to/gitleaks}"
version=8.30.1
asset="gitleaks_${version}_linux_x64.tar.gz"
# From the release's checksums file; GitHub's asset digest for the release says the same.
sha256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
# The gitleaks binary inside that archive.
binary_sha256=88f91962aa2f93ac6ab281d553b9e125f5197bbbce38f9f2437f7299c32e5509
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
curl --fail --location --retry 3 --connect-timeout 20 --max-time 180 \
  "https://github.com/gitleaks/gitleaks/releases/download/v${version}/${asset}" \
  --output "$stage/archive.tar.gz"
printf '%s  %s\n' "$sha256" "$stage/archive.tar.gz" | sha256sum --check --strict
tar -xzf "$stage/archive.tar.gz" -C "$stage" gitleaks
printf '%s  %s\n' "$binary_sha256" "$stage/gitleaks" | sha256sum --check --strict
mkdir -p "$(dirname "$1")"
install -m 0755 "$stage/gitleaks" "$1"
[[ $("$1" version) == "$version" ]]
