#!/usr/bin/env bash
# Install the reviewed osmium-tool release from conda-forge at the caller's explicit path.
# Ubuntu's apt package trails upstream, so CI cannot test the reviewed release with it.
set -euo pipefail
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
  echo 'This CI installer supports Linux x86_64 only.' >&2
  exit 1
fi
: "${1:?Usage: install-osmium-tool.sh /absolute/path/to/osmium}"
version=1.19.1
micromamba_version=2.10.0-1
micromamba_sha256=73ffc9f5294c552c6abf3c647a014e3076a19e6dccd01286302e923a1cba9d1d
prefix="$(dirname "$1")/osmium-tool-${version}"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
curl --fail --location --retry 3 --connect-timeout 20 --max-time 180 \
  "https://github.com/mamba-org/micromamba-releases/releases/download/${micromamba_version}/micromamba-linux-64" \
  --output "$stage/micromamba"
printf '%s  %s\n' "$micromamba_sha256" "$stage/micromamba" | sha256sum --check --strict
chmod +x "$stage/micromamba"
MAMBA_ROOT_PREFIX="$stage/root" "$stage/micromamba" create --yes --quiet --prefix "$prefix" \
  --channel conda-forge --override-channels "osmium-tool=${version}"
# Link only the program: the environment's bzip2, lz4 and zstd must not shadow the system's.
mkdir -p "$(dirname "$1")"
ln -sf "$prefix/bin/osmium" "$1"
[[ $("$1" --version | head -n 1) == "osmium version $version" ]]
