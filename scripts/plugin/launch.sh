#!/usr/bin/env bash
# MCP server launcher shared by serve.sh, serve-modify.sh and
# serve-create.sh (all in this directory; .mcp.json points at them).
#
#   launch.sh <server-executable> <pixi-task>
#
# Installed as a plugin (CLAUDE_PLUGIN_DATA set): exec the server from the
# environment scripts/plugin/ensure-env.sh built under CLAUDE_PLUGIN_DATA. If
# that environment is missing or stale, start (or wait on) a detached build
# for up to RADIO_MCP_ENV_WAIT seconds, then exit with a message rather than
# run into the MCP startup timeout mid-install.
#
# Anywhere else (a clone registered by hand): the repo's own pixi environment,
# via the pixi task.
#
# stderr only — stdout is the JSON-RPC stream.
set -euo pipefail

SERVER="$1"
TASK="$2"

# Keep CASA's casa-*.log out of the cwd. The server hands its children a real
# log under <workdir>/logs/; anything else in this process tree is silenced.
export _ANALYST_CASA_LOGFILE="${_ANALYST_CASA_LOGFILE:-/dev/null}"

# shellcheck source=scripts/plugin/env-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-lib.sh"

# ms_casa_task_spec finds the casa-docs skill under this root. Under a plugin
# install the server runs from a copy of src/ with no .claude/ next to it.
export RADIO_ANALYST_ROOT="$RA_ROOT"

need_pixi() {
    command -v pixi >/dev/null 2>&1 && return 0
    cat >&2 <<EOF
[$SERVER] pixi is not on PATH, so this server cannot start.

Install pixi (https://prefix.dev), then restart Claude Code:
    curl -fsSL https://pixi.sh/install.sh | bash

Or run the server from a Python >=3.12 environment without pixi:
    pip install "${RA_ROOT}[casa]"
    $SERVER
EOF
    exit 1
}

exec_server() {
    local prefix
    prefix="$(ra_prefix)"
    export PATH="$prefix/bin:$PATH"
    export RADIO_MCP_TRANSPORT=stdio
    exec "$prefix/bin/$SERVER"
}

if [[ -z "$RA_DATA" ]]; then
    need_pixi
    MANIFEST="$RA_ROOT/pixi.toml"
    pixi install --manifest-path "$MANIFEST" --quiet >&2
    if ! ra_casa_installed pixi run --manifest-path "$MANIFEST" python 2>/dev/null; then
        echo "[$SERVER] Installing CASA $RA_CASA_VERSION..." >&2
        ra_casa_install pixi run --manifest-path "$MANIFEST" python
    fi
    if ! ra_bdsf_check pixi run --manifest-path "$MANIFEST" python 2>/dev/null; then
        echo "[$SERVER] Installing bdsf $RA_BDSF_VERSION..." >&2
        ra_bdsf_install pixi run --manifest-path "$MANIFEST" python ||
            echo "[$SERVER] WARNING: bdsf install failed; ms_make_mask is unavailable" >&2
    fi
    exec pixi run --manifest-path "$MANIFEST" "$TASK"
fi

if ! ra_platform_supported; then
    echo "[$SERVER] radio-analyst builds its environment only for ${RA_SUPPORTED_PLATFORMS[*]}; this machine is $(ra_platform)." >&2
    exit 1
fi
ra_ready && exec_server
if ! ra_installer >/dev/null; then
    echo "[$SERVER] Neither pixi (https://pixi.sh) nor uv (https://docs.astral.sh/uv/) is on PATH, so this server cannot start. Install one, then restart Claude Code." >&2
    exit 1
fi

ra_build_running || ra_spawn_build
waited=0
while ((waited < ${RADIO_MCP_ENV_WAIT:-20})); do
    sleep 1
    waited=$((waited + 1))
    ra_ready && exec_server
    # The build exited without producing a usable environment. (Give a
    # just-spawned build a few seconds to take the lock first.)
    ra_build_running || ((waited < 3)) || break
done
# The build can finish between the two checks in the loop.
ra_ready && exec_server

if ra_build_running; then
    echo "[$SERVER] The radio-analyst environment is still being built in the background (first run or plugin update)." >&2
    echo "[$SERVER] Follow it in $RA_LOG, then reconnect with /mcp." >&2
else
    echo "[$SERVER] The radio-analyst environment build failed. See $RA_LOG." >&2
    echo "[$SERVER] Retry by reconnecting with /mcp, or run: CLAUDE_PLUGIN_DATA=\"$RA_DATA\" bash \"$RA_ROOT/scripts/plugin/ensure-env.sh\" --build" >&2
fi
exit 1
