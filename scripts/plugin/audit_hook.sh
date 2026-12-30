#!/usr/bin/env bash
# Stop / SessionEnd hook: parse <stage_decision> blocks from the session
# transcript and write {workdir}/orchestrator/{n:02d}_{stage}_try{k}.json.
# Never fails the session.
source "$(dirname "$0")/env-lib.sh"
prefix="$(ra_prefix)" || exit 0
[[ -x "$prefix/bin/python" ]] || exit 0
# Skip when the environment has no ms_create package, but say so on stderr.
if ! "$prefix/bin/python" -I -c 'import importlib.util as u, sys; sys.exit(u.find_spec("ms_create") is None)' 2>/dev/null; then
    echo "radio-analyst: $(basename "$0") skipped: ms_create is not importable in $prefix (rebuild the plugin env)." >&2
    exit 0
fi
exec "$prefix/bin/python" -I -m ms_create.audit_hook
