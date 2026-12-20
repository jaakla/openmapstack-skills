#!/bin/sh
# Runs inside debian:trixie as root. /src is the checkout, mounted read-only.
set -u
step() { printf '\n$ %s\n' "$*"; sh -c "$*"; printf '[exit %s]\n' "$?"; }
export DEBIAN_FRONTEND=noninteractive PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends python3 python3-pip python3-venv pipx ca-certificates >/dev/null 2>&1
step 'cat /etc/debian_version; python3 --version; python3 -m pip --version; pipx --version'
mkdir -p /work && (cd /src && tar --exclude=.git -cf - .) | (cd /work && tar -xf -)
echo; echo '# 1. A bare pip install on the system Python is refused'
step "python3 -m pip install 'openmapstack[geo]==0.6.0'"
step 'python3 -m pip install /work'
echo; echo '# 2. venv route, release from PyPI'
step "python3 -m venv /tmp/venv-release && . /tmp/venv-release/bin/activate && python -m pip install -q 'openmapstack[geo]==0.6.0' && openmapstack --version && python -c 'import duckdb; print(\"duckdb\", duckdb.__version__)'"
echo; echo '# 3. venv route, this checkout'
step "python3 -m venv /tmp/venv-checkout && . /tmp/venv-checkout/bin/activate && python -m pip install -q '/work[geo]' && openmapstack --version && pip show openmapstack | grep -E '^(Version|License)'"
echo; echo '# 4. uv route (uv itself installed into its own venv, since Debian does not package it)'
step "python3 -m venv /tmp/uvtool && /tmp/uvtool/bin/python -m pip install -q uv && /tmp/uvtool/bin/uv --version"
step "cd /tmp && /tmp/uvtool/bin/uv venv -q .venv && /tmp/uvtool/bin/uv pip install -q --python .venv/bin/python 'openmapstack[geo]==0.6.0' && .venv/bin/openmapstack --version"
echo; echo '# 5. pipx route, release from PyPI and this checkout'
step "pipx install 'openmapstack[geo]==0.6.0' && ~/.local/bin/openmapstack --version"
step "pipx install --force '/work[geo]' && ~/.local/bin/openmapstack --version"
echo; echo '# 6. The system Python is unchanged'
step "python3 -c 'import openmapstack' 2>&1 | tail -1"
