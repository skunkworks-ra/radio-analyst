# shellcheck shell=bash disable=SC2034  # variables are used by the sourcing scripts
# Shared helpers for the plugin's Python environment. Sourced by
# scripts/plugin/ensure-env.sh (SessionStart hook + background build) and by
# scripts/plugin/serve*.sh (MCP server launchers). Nothing here writes to stdout: for the
# launchers, stdout is the JSON-RPC stream.
#
# Layout when installed as a plugin (all under ${CLAUDE_PLUGIN_DATA}, which
# survives plugin updates; ${CLAUDE_PLUGIN_ROOT} is a per-version directory):
#
#   app/          copy of pixi.toml, pixi.lock, pyproject.toml, README.md, src/
#                 — the pixi project the environment is built from
#   app/.pixi/    the environment itself (unless pixi detached-environments)
#   env.stamp     source hash the current environment was built from
#   env.prefix    absolute path of the built environment prefix
#   build.flock   flock(2)ed by a running build; the kernel drops the lock
#                 when the build exits, however it exits
#   build.log     output of the current or most recent build
#   build.log.prev  output of the build before that

RA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RA_DATA="${CLAUDE_PLUGIN_DATA:-}"
RA_APP="$RA_DATA/app"
RA_STAMP="$RA_DATA/env.stamp"
RA_PREFIX_FILE="$RA_DATA/env.prefix"
RA_LOCK="$RA_DATA/build.flock"
RA_LOG="$RA_DATA/build.log"

# Files hashed (with src/) to decide whether a rebuild is needed. All of them,
# plus README.md, are copied into app/: pyproject.toml names README.md as the
# package readme, so the build needs it, but its content never changes the
# environment and is left out of the hash.
RA_SOURCE_FILES=(pixi.toml pixi.lock pyproject.toml requirements-uv.txt)
RA_COPY_FILES=("${RA_SOURCE_FILES[@]}" README.md)

# Platforms pixi.toml builds for, as `uname -s`-`uname -m`. Kept in step with
# pixi.toml's `platforms` by tests/unit/test_plugin_env_scripts.py.
RA_SUPPORTED_PLATFORMS=(Linux-x86_64 Darwin-arm64)

# The CASA version the environment must have. pixi.lock pins it on linux-64;
# on macOS pixi cannot lock casatools, so it is installed with pip at this
# version. Kept equal to the task schemas' casatasks_version by
# tests/unit/test_casa_schemas.py.
RA_CASA_VERSION=6.7.6.14

# ra_casa_installed PYTHON-COMMAND...: exit 0 only when casatools, casatasks,
# and casaconfig are present as non-namespace modules and casatools/casatasks
# metadata match RA_CASA_VERSION. Does not import casatools or trigger
# casaconfig network I/O. Output goes to stderr (stdout is the launchers'
# JSON-RPC stream).
ra_casa_installed() {
    "$@" -c "import sys
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
missing = [p for p in ('casatools', 'casatasks', 'casaconfig') if getattr(find_spec(p), 'origin', None) is None]
vers = {}
for p in ('casatools', 'casatasks'):
    try:
        vers[p] = version(p)
    except PackageNotFoundError:
        vers[p] = None
ok = not missing and vers['casatools'] == vers['casatasks'] == '$RA_CASA_VERSION'
if not ok:
    t, k = vers['casatools'], vers['casatasks']
    print(f'CASA $RA_CASA_VERSION not ready: casatools={t}, casatasks={k}, missing={missing}', file=sys.stderr)
sys.exit(0 if ok else 1)" >&2
}

# ra_casa_check PYTHON-COMMAND...: exit 0 only when casatools imports and
# casatools and casatasks are both RA_CASA_VERSION. Output goes to stderr
# (stdout is the launchers' JSON-RPC stream).
ra_casa_check() {
    "$@" -c "from casaconfig import config; config.logfile = '/dev/null'
import sys, casatools
from importlib.metadata import version
sys.exit(0 if version('casatools') == version('casatasks') == '$RA_CASA_VERSION' else 1)" >&2
}

# ra_casa_install PYTHON-COMMAND...: pip install the pinned casatools and
# casatasks. All output goes to stderr (stdout is the launchers' JSON-RPC stream).
ra_casa_install() {
    "$@" -m pip install "casatools==$RA_CASA_VERSION" "casatasks==$RA_CASA_VERSION" --quiet >&2
}

# The bdsf version for platforms where pixi.lock has no bdsf (macOS). Kept
# equal to the linux-64 version in pixi.lock and to ci.yml's macOS pip pin by
# tests/unit/test_plugin_env_scripts.py.
RA_BDSF_VERSION=1.14.1

# ra_bdsf_check PYTHON-COMMAND...: exit 0 only when bdsf imports and is
# RA_BDSF_VERSION. Output goes to stderr (stdout is the launchers' JSON-RPC stream).
ra_bdsf_check() {
    "$@" -c "import sys, bdsf
from importlib.metadata import version
sys.exit(0 if version('bdsf') == '$RA_BDSF_VERSION' else 1)" >&2
}

# ra_bdsf_install PYTHON-COMMAND...: pip install the pinned bdsf from a wheel
# only, so a platform without one fails at once instead of compiling the sdist.
# All output goes to stderr (stdout is the launchers' JSON-RPC stream).
ra_bdsf_install() {
    "$@" -m pip install "bdsf==$RA_BDSF_VERSION" --only-binary=:all: --quiet >&2
}

# ra_server_check PYTHON-COMMAND...: exit 0 only when the three MCP server
# packages import. Output goes to stderr (stdout is the launchers' JSON-RPC stream).
ra_server_check() {
    "$@" -I -c "import ms_inspect, ms_modify, ms_create" >&2
}

# ra_installer: print the tool the build uses, pixi if present, else uv
# (installs requirements-uv.txt into a Python 3.12 venv). Exit 1 if neither.
ra_installer() {
    if command -v pixi >/dev/null 2>&1; then
        echo pixi
    elif command -v uv >/dev/null 2>&1; then
        echo uv
    else
        return 1
    fi
}

ra_platform() {
    printf '%s-%s' "$(uname -s)" "$(uname -m)"
}

ra_platform_supported() {
    local p here
    here="$(ra_platform)"
    for p in "${RA_SUPPORTED_PLATFORMS[@]}"; do
        [[ "$here" == "$p" ]] && return 0
    done
    return 1
}

ra_sha256() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum | cut -d' ' -f1
    else
        shasum -a 256 | cut -d' ' -f1
    fi
}

# Content hash of everything the environment is built from. Content, not the
# plugin version: a plugin loaded in place from a local marketplace keeps its
# version string across edits.
ra_source_hash() {
    (
        cd "$RA_ROOT" || exit 1
        {
            for f in "${RA_SOURCE_FILES[@]}"; do
                printf '%s\n' "$f"
                cat "$f"
            done
            find src -type f ! -path '*/__pycache__/*' ! -name '*.pyc' | LC_ALL=C sort |
                while IFS= read -r f; do
                    printf '%s\n' "$f"
                    cat "$f"
                done
        } | ra_sha256
    )
}

ra_prefix() {
    [[ -f "$RA_PREFIX_FILE" ]] && cat "$RA_PREFIX_FILE"
}

# True when the built environment matches the current plugin sources.
ra_ready() {
    local prefix
    [[ -f "$RA_STAMP" ]] || return 1
    prefix="$(ra_prefix)" || return 1
    [[ -x "$prefix/bin/ms-inspect" ]] || return 1
    [[ "$(cat "$RA_STAMP")" == "$(ra_source_hash)" ]]
}

# Exclusive flock(2) on the file open on descriptor $1; with $2 = -n, fail at
# once instead of waiting. The kernel releases the lock when the last process
# holding that open file exits, so a killed build never leaves a stale lock.
# flock(1) is util-linux (Linux); stock macOS has only perl.
# Returns 0 when locked, 1 when held elsewhere (-n), 2 when it cannot lock.
ra_lock() {
    if command -v flock >/dev/null 2>&1; then
        flock ${2:+"$2"} "$1"
    elif command -v perl >/dev/null 2>&1; then
        perl -MFcntl=:flock -e '
            open(my $f, ">>&=", $ARGV[0]) or exit 2;
            exit(flock($f, LOCK_EX | ($ARGV[1] ? LOCK_NB : 0)) ? 0 : 1)' "$1" "${2:+1}"
    else
        echo "radio-analyst: neither flock nor perl is on PATH; cannot lock the build" >&2
        return 2
    fi
}

# True while a build holds the lock. Descriptor 8 is fixed because macOS
# bash 3.2 cannot allocate one.
ra_build_running() {
    local rc=0
    mkdir -p "$RA_DATA"
    exec 8>>"$RA_LOCK"
    ra_lock 8 -n || rc=$?
    exec 8>&-
    # Only "held elsewhere" means running; a build started on an error
    # reports that error in build.log.
    ((rc == 1))
}

# Start a build detached from the caller, so neither a hook timeout nor the
# MCP client killing a launcher can interrupt it half-way.
ra_spawn_build() {
    mkdir -p "$RA_DATA"
    if command -v setsid >/dev/null 2>&1; then
        setsid bash "$RA_ROOT/scripts/plugin/ensure-env.sh" --build >>"$RA_LOG" 2>&1 </dev/null &
    else
        nohup bash "$RA_ROOT/scripts/plugin/ensure-env.sh" --build >>"$RA_LOG" 2>&1 </dev/null &
    fi
}
