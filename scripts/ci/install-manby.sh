#!/usr/bin/env bash
# Install the reviewed Linux x86_64 manby release at the caller's explicit path.
set -euo pipefail
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
  echo 'This CI installer supports Linux x86_64 only.' >&2
  exit 1
fi
: "${1:?Usage: install-manby.sh /absolute/path/to/manby}"
version=0.2.21
# The Tippecanoe release this manby release ports; install-tippecanoe.sh builds it.
follows=2.82.0
asset="manby-x86_64-unknown-linux-gnu"
sha256=5ce16b8bd17f62a3d5a563b6ea253cdbef1087a84834ec92ba26132d9de0fccf
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
curl --fail --location --retry 3 --connect-timeout 20 --max-time 180 \
  "https://github.com/birkskyum/manby/releases/download/v${version}/${asset}.tar.gz" \
  --output "$stage/archive.tar.gz"
printf '%s  %s\n' "$sha256" "$stage/archive.tar.gz" | sha256sum --check --strict
tar -xzf "$stage/archive.tar.gz" -C "$stage" "$asset/manby"
mkdir -p "$(dirname "$1")"
install -m 0755 "$stage/$asset/manby" "$1"
# Like Tippecanoe, manby prints its version on stderr.
[[ $("$1" --version 2>&1) == "manby $version (tippecanoe v$follows)" ]]
