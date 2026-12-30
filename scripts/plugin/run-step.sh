#!/usr/bin/env bash
# Bounded-wait detached runner for generated CASA Python scripts.
#
# Usage:
#   bash scripts/plugin/run-step.sh <python_exe> <script.py> \
#     [--wait 240] [--interval 1] [--max-wall-s 0] [--stall-s 0]
#
# Behaviour:
#   - Default --wait is 240s (< 300s 5-minute subagent prompt-cache TTL).
#   - Optional --max-wall-s (env RA_RUN_STEP_MAX_WALL_S, default 0 = disabled)
#     bounds total job wall-clock time across re-attaches; on expiry terminates
#     the detached process group cleanly, prints status=timeout, and exits 124.
#   - Optional --stall-s (env RA_RUN_STEP_STALL_S, default 0 = disabled)
#     bounds silent log inactivity; on expiry terminates the detached process
#     group cleanly, prints status=stalled, and exits 124.
#   - Validates <python_exe> and <script.py> before backgrounding, emitting
#     status=error on stderr and exiting 2 on invalid inputs.
#   - If <script.py>.pid exists and <script.py> is not newer than <script.py>.pid:
#       * If <script.py>.rc exists, prints status=done rc=<rc>, removes .pid, exits <rc>.
#       * If PID is alive, attaches and polls up to --wait seconds (idempotent).
#       * If PID is dead without .rc (OOM / SIGKILL / crash), prints
#         status=crashed, removes stale .pid, and exits 1 immediately.
#   - Otherwise starts a fresh detached session (setsid) writing <script.py>.log
#     and atomically writing <script.py>.rc on exit, then polls up to --wait.
#   - When .rc appears: prints status=done rc=<rc> + last 25 log lines, exits <rc>.
#   - When --wait elapses and PID is still alive: prints status=running + last 5
#     log lines and exits 0 so the caller can re-invoke the exact same command.

set -euo pipefail

if [ "$#" -lt 2 ]; then
    echo "Usage: $0 <python_exe> <script.py> [--wait SECONDS] [--interval SECONDS] [--max-wall-s SECONDS] [--stall-s SECONDS]" >&2
    exit 2
fi

PYTHON_EXE="$1"
SCRIPT="$2"
shift 2

WAIT_S=240
INTERVAL_S=1
MAX_WALL_S="${RA_RUN_STEP_MAX_WALL_S:-0}"
STALL_S="${RA_RUN_STEP_STALL_S:-0}"

while [ "$#" -gt 0 ]; do
    case "$1" in
        --wait)
            [ "$#" -ge 2 ] || { echo "status=error message=\"missing value for --wait\"" >&2; exit 2; }
            WAIT_S="$2"
            shift 2
            ;;
        --interval)
            [ "$#" -ge 2 ] || { echo "status=error message=\"missing value for --interval\"" >&2; exit 2; }
            INTERVAL_S="$2"
            shift 2
            ;;
        --max-wall-s)
            [ "$#" -ge 2 ] || { echo "status=error message=\"missing value for --max-wall-s\"" >&2; exit 2; }
            MAX_WALL_S="$2"
            shift 2
            ;;
        --stall-s)
            [ "$#" -ge 2 ] || { echo "status=error message=\"missing value for --stall-s\"" >&2; exit 2; }
            STALL_S="$2"
            shift 2
            ;;
        *)
            echo "status=error message=\"unknown option: $1\"" >&2
            exit 2
            ;;
    esac
done

_is_nonneg_int() {
    [[ "$1" =~ ^[0-9]+$ ]]
}

if ! _is_nonneg_int "$WAIT_S"; then
    echo "status=error message=\"invalid --wait: $WAIT_S\"" >&2
    exit 2
fi
if ! [[ "$INTERVAL_S" =~ ^[0-9]+(\.[0-9]+)?$ ]] || ! [[ "$INTERVAL_S" =~ [1-9] ]]; then
    echo "status=error message=\"invalid --interval: $INTERVAL_S\"" >&2
    exit 2
fi
if ! _is_nonneg_int "$MAX_WALL_S"; then
    echo "status=error message=\"invalid --max-wall-s / RA_RUN_STEP_MAX_WALL_S: $MAX_WALL_S\"" >&2
    exit 2
fi
if ! _is_nonneg_int "$STALL_S"; then
    echo "status=error message=\"invalid --stall-s / RA_RUN_STEP_STALL_S: $STALL_S\"" >&2
    exit 2
fi

if [ -z "$PYTHON_EXE" ]; then
    echo "status=error message=\"python executable is empty\"" >&2
    exit 2
fi
case "$PYTHON_EXE" in
    */*)
        if [ ! -e "$PYTHON_EXE" ]; then
            echo "status=error message=\"python executable not found: $PYTHON_EXE\"" >&2
            exit 2
        fi
        if [ ! -f "$PYTHON_EXE" ] || [ ! -x "$PYTHON_EXE" ]; then
            echo "status=error message=\"python executable is not executable: $PYTHON_EXE\"" >&2
            exit 2
        fi
        ;;
    *)
        _py_resolved="$(type -P -- "$PYTHON_EXE" 2>/dev/null || true)"
        if [ -z "$_py_resolved" ] || [[ "$_py_resolved" != */* ]] || [ ! -f "$_py_resolved" ] || [ ! -x "$_py_resolved" ]; then
            echo "status=error message=\"python executable not found on PATH: $PYTHON_EXE\"" >&2
            exit 2
        fi
        ;;
esac

if [ ! -f "$SCRIPT" ]; then
    echo "status=error message=\"script not found: $SCRIPT\"" >&2
    exit 2
fi

LOG_FILE="${SCRIPT}.log"
RC_FILE="${SCRIPT}.rc"
PID_FILE="${SCRIPT}.pid"

_file_mtime() {
    local p="$1" m=""
    [ -e "$p" ] || { echo 0; return 0; }
    m="$(stat -c %Y "$p" 2>/dev/null || stat -f %m "$p" 2>/dev/null || echo 0)"
    [[ "$m" =~ ^[0-9]+$ ]] || m=0
    echo "$m"
}

_file_size() {
    local p="$1" s=""
    [ -f "$p" ] || { echo 0; return 0; }
    s="$(stat -c %s "$p" 2>/dev/null || stat -f %z "$p" 2>/dev/null || echo 0)"
    [[ "$s" =~ ^[0-9]+$ ]] || s=0
    echo "$s"
}

_pid_alive() {
    local p="$1"
    [[ "$p" =~ ^[0-9]+$ ]] || return 1
    kill -0 "$p" 2>/dev/null || return 1
    if [ -r "/proc/$p/stat" ]; then
        local state
        state="$(awk '{ sub(/^.*\)[[:space:]]*/, ""); print substr($0, 1, 1) }' "/proc/$p/stat" 2>/dev/null || true)"
        [ "$state" = "Z" ] && return 1
    else
        local state
        state="$(ps -o stat= -p "$p" 2>/dev/null | tr -d '[:space:]' || true)"
        case "$state" in
            Z*) return 1 ;;
        esac
    fi
    return 0
}

_pgid_of() {
    local p="$1" g=""
    [[ "$p" =~ ^[0-9]+$ ]] || return 0
    g="$(ps -o pgid= -p "$p" 2>/dev/null | tr -d '[:space:]' || true)"
    [[ "$g" =~ ^[0-9]+$ ]] && echo "$g" || true
}

_kill_process_group() {
    local p="$1"
    local my_pgid target_pgid use_pgid=0 i=0
    my_pgid="$(_pgid_of "$$")"
    target_pgid="$(_pgid_of "$p")"
    if [ -n "$target_pgid" ] && [ "$target_pgid" != "$my_pgid" ]; then
        use_pgid=1
    fi
    if [ "$use_pgid" -eq 1 ]; then
        kill -TERM -- "-$target_pgid" 2>/dev/null || true
    fi
    kill -TERM "$p" 2>/dev/null || true

    # Grace period (up to 2s) checking both the detached process group (for
    # grandchildren trapping SIGTERM) and the session leader PID.
    i=0
    while [ "$i" -lt 20 ]; do
        if [ "$use_pgid" -eq 1 ] && kill -0 -- "-$target_pgid" 2>/dev/null; then
            :
        elif _pid_alive "$p"; then
            :
        else
            wait "$p" 2>/dev/null || true
            return 0
        fi
        sleep 0.1
        i=$(( i + 1 ))
    done

    if [ "$use_pgid" -eq 1 ]; then
        kill -KILL -- "-$target_pgid" 2>/dev/null || true
    fi
    kill -KILL "$p" 2>/dev/null || true
    wait "$p" 2>/dev/null || true

    i=0
    while [ "$i" -lt 10 ]; do
        if [ "$use_pgid" -eq 1 ] && kill -0 -- "-$target_pgid" 2>/dev/null; then
            :
        elif _pid_alive "$p"; then
            :
        else
            break
        fi
        sleep 0.1
        i=$(( i + 1 ))
    done
}

_finish_from_rc() {
    local rc
    rc="$(tr -d '[:space:]' < "$RC_FILE")"
    rm -f "$PID_FILE"
    echo "status=done rc=${rc}"
    if [ -f "$LOG_FILE" ]; then
        tail -n 25 "$LOG_FILE"
    fi
    exit "${rc:-1}"
}

_handle_crashed() {
    if [ -f "$RC_FILE" ]; then
        _finish_from_rc
    fi
    echo "status=crashed pid=${pid} pid_alive=false"
    if [ -f "$LOG_FILE" ]; then
        tail -n 30 "$LOG_FILE"
    fi
    rm -f "$PID_FILE"
    exit 1
}

pid=""
if [ -f "$PID_FILE" ] && [ ! "$SCRIPT" -nt "$PID_FILE" ]; then
    if [ -f "$RC_FILE" ]; then
        _finish_from_rc
    fi
    pid="$(tr -d '[:space:]' < "$PID_FILE" || true)"
    if ! _pid_alive "$pid"; then
        _handle_crashed
    fi
else
    script_dir="$(dirname "$SCRIPT")"
    lock_dir="$script_dir/.run-step.launch.lock"
    _release_lock() {
        rm -rf "$lock_dir"
    }
    lock_acquired=0
    lpid=""
    _retry=0
    while true; do
        if mkdir "$lock_dir" 2>/dev/null; then
            lock_acquired=1
            trap _release_lock EXIT
            printf "%s\n" "$$" > "$lock_dir/owner.pid"
            break
        fi
        lpid=""
        if [ -f "$lock_dir/owner.pid" ]; then
            lpid="$(tr -d '[:space:]' < "$lock_dir/owner.pid" 2>/dev/null || true)"
        fi
        if [ -n "$lpid" ] && ! _pid_alive "$lpid"; then
            stale_dir="${lock_dir}.stale.$$"
            if mv "$lock_dir" "$stale_dir" 2>/dev/null; then
                rm -rf "$stale_dir"
            fi
            if [ "$_retry" -lt 5 ]; then
                _retry=$(( _retry + 1 ))
                continue
            fi
        elif [ -z "$lpid" ] && [ -d "$lock_dir" ]; then
            lock_mtime="$(_file_mtime "$lock_dir")"
            now_s="$(date +%s)"
            if [ "$lock_mtime" -gt 0 ] && [ $(( now_s - lock_mtime )) -gt 30 ]; then
                stale_dir="${lock_dir}.stale.$$"
                if mv "$lock_dir" "$stale_dir" 2>/dev/null; then
                    rm -rf "$stale_dir"
                fi
                if [ "$_retry" -lt 5 ]; then
                    _retry=$(( _retry + 1 ))
                    continue
                fi
            fi
        fi
        if [ "$_retry" -ge 5 ]; then
            break
        fi
        _retry=$(( _retry + 1 ))
        sleep 0.1
    done
    if [ "$lock_acquired" -ne 1 ]; then
        echo "status=busy active=launch_lock pid=${lpid:-unknown} pid_alive=true"
        exit 1
    fi
    for pfile in "$script_dir"/*.pid; do
        [ -f "$pfile" ] || continue
        [ -f "${pfile%.pid}.rc" ] && continue
        opid="$(tr -d '[:space:]' < "$pfile" || true)"
        if _pid_alive "$opid"; then
            echo "status=busy active=${pfile%.pid} pid=${opid} pid_alive=true"
            exit 1
        fi
    done
    rm -f "$RC_FILE" "$PID_FILE" "${RC_FILE}.tmp"
    : > "$LOG_FILE"
    # Run the job in its own session so a signal to the caller's process group
    # (tool timeout, harness cleanup) does not reach CASA. macOS has no setsid
    # binary, so the fallback calls os.setsid() from the interpreter we already
    # have. Use -I only on the stdlib setsid bootstrapper (insulates against cwd
    # shadowing), never on the executed CASA script so PYTHONPATH and
    # casasiteconfig.py remain intact.
    if command -v setsid >/dev/null 2>&1; then
        detach=(setsid)
    else
        detach=("$PYTHON_EXE" -I -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])')
    fi
    "${detach[@]}" bash -c '
        "$1" "$2" >>"$3" 2>&1
        rc=$?
        printf "%s\n" "$rc" >"${4}.tmp"
        mv -f "${4}.tmp" "$4"
    ' _ "$PYTHON_EXE" "$SCRIPT" "$LOG_FILE" "$RC_FILE" </dev/null >/dev/null 2>&1 &
    pid="$!"
    printf "%s\n" "$pid" > "${PID_FILE}.tmp"
    mv -f "${PID_FILE}.tmp" "$PID_FILE"
    trap - EXIT
    _release_lock
fi

start_epoch="$(date +%s)"
job_start_epoch="$(_file_mtime "$PID_FILE")"
if [ "$job_start_epoch" -le 0 ]; then
    job_start_epoch="$start_epoch"
fi
last_activity_epoch="$(_file_mtime "$LOG_FILE")"
if [ "$last_activity_epoch" -le 0 ]; then
    last_activity_epoch="$job_start_epoch"
fi
last_log_size="$(_file_size "$LOG_FILE")"

while true; do
    if [ -f "$RC_FILE" ]; then
        _finish_from_rc
    fi
    if ! _pid_alive "$pid"; then
        _handle_crashed
    fi
    now_epoch="$(date +%s)"
    cur_log_mtime="$(_file_mtime "$LOG_FILE")"
    cur_log_size="$(_file_size "$LOG_FILE")"
    if [ "$cur_log_mtime" -gt "$last_activity_epoch" ]; then
        last_activity_epoch="$cur_log_mtime"
    fi
    if [ "$cur_log_size" -ne "$last_log_size" ]; then
        last_log_size="$cur_log_size"
        if [ "$now_epoch" -gt "$last_activity_epoch" ]; then
            last_activity_epoch="$now_epoch"
        fi
    fi

    if [ "$now_epoch" -ge "$job_start_epoch" ]; then
        wall_elapsed=$(( now_epoch - job_start_epoch ))
    else
        wall_elapsed=0
    fi
    if [ "$MAX_WALL_S" -gt 0 ] && [ "$wall_elapsed" -ge "$MAX_WALL_S" ]; then
        if [ -f "$RC_FILE" ]; then
            _finish_from_rc
        fi
        if ! _pid_alive "$pid"; then
            _handle_crashed
        fi
        _kill_process_group "$pid"
        rm -f "$PID_FILE" "$RC_FILE" "${RC_FILE}.tmp"
        echo "status=timeout pid=${pid} elapsed_s=${wall_elapsed} max_wall_s=${MAX_WALL_S}"
        if [ -f "$LOG_FILE" ]; then
            tail -n 30 "$LOG_FILE"
        fi
        exit 124
    fi

    if [ "$now_epoch" -ge "$last_activity_epoch" ]; then
        stall_elapsed=$(( now_epoch - last_activity_epoch ))
    else
        stall_elapsed=0
    fi
    if [ "$STALL_S" -gt 0 ] && [ "$stall_elapsed" -ge "$STALL_S" ]; then
        if [ -f "$RC_FILE" ]; then
            _finish_from_rc
        fi
        if ! _pid_alive "$pid"; then
            _handle_crashed
        fi
        _kill_process_group "$pid"
        rm -f "$PID_FILE" "$RC_FILE" "${RC_FILE}.tmp"
        echo "status=stalled pid=${pid} stall_s=${stall_elapsed} max_stall_s=${STALL_S}"
        if [ -f "$LOG_FILE" ]; then
            tail -n 30 "$LOG_FILE"
        fi
        exit 124
    fi

    if [ "$now_epoch" -ge "$start_epoch" ]; then
        elapsed=$(( now_epoch - start_epoch ))
    else
        elapsed=0
    fi
    if [ "$elapsed" -ge "$WAIT_S" ]; then
        echo "status=running pid=${pid} pid_alive=true elapsed_s=${elapsed} wall_s=${wall_elapsed}"
        if [ -f "$LOG_FILE" ]; then
            tail -n 5 "$LOG_FILE"
        fi
        exit 0
    fi
    sleep "$INTERVAL_S"
done
