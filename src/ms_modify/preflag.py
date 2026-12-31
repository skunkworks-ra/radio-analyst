"""
preflag.py — ms_apply_preflag

Applies deterministic pre-calibration flags in a single flagdata list-mode
pass, then splits calibrator fields to workdir/calibrators.ms.

Flagging steps (order matters — all combined in preflag_cmds.txt):
  1. Online flags from importasdm .flagonline.txt (if provided)
  2. Quack the start of each scan (mode='quack', quackinterval=quack_interval_s,
     quackmode='beg'); the first integrations read 4 to 17% low
  3. Shadow flags (mode='shadow', tolerance=shadow_tolerance_m)
  4. Zero-amplitude clip (mode='clip', clipzeros=True)
  5. Conservative tfcrop (mode='tfcrop', timecutoff=3.0, freqcutoff=3.0)
  6. Extend flags across polarizations (mode='extend', extendpols=True)

All six run via flagdata(mode='list', inpfile=preflag_cmds.txt, flagbackup=True)
in a single atomic pass. After flagging, calibrator fields are split to
workdir/calibrators.ms with keepflags=False.
"""

from __future__ import annotations

from pathlib import Path

from ms_inspect.util.casa_context import open_table, validate_ms_path
from ms_inspect.util.formatting import (
    field as fmt_field,
)
from ms_inspect.util.formatting import (
    normalize_field_sel,
    normalize_spw_sel,
    response_envelope,
)
from ms_inspect.util.logs import write_script
from ms_inspect.util.selection import parse_spw_selection
from ms_inspect.util.stage_log import record_stage
from ms_modify import debug_mode

TOOL_NAME = "ms_apply_preflag"
#: CASA tasks this tool calls; the valid debug_params keys (debug_mode.py).
DEBUG_TASKS = ("flagdata", "split", "mstransform")


def _build_cmds_content(
    online_flag_file: str,
    shadow_tolerance_m: float,
    do_tfcrop: bool,
    quack_interval_s: float = 5.0,
    spw: str = "",
) -> str:
    """
    Build the text content for preflag_cmds.txt.

    Each line is a flagdata command in key=value format (flagdata list-mode
    syntax). Online flag file lines are prepended verbatim if provided.
    """
    spw_norm = normalize_spw_sel(spw or "").strip()
    if "\n" in spw_norm or "\r" in spw_norm:
        raise ValueError(f"spw must not contain newlines: {spw!r}")

    lines: list[str] = []

    if online_flag_file:
        p = Path(online_flag_file)
        if p.exists():
            raw = p.read_text()
            # Include non-empty, non-comment lines verbatim
            for line in raw.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    lines.append(stripped)
        else:
            lines.append(f"# WARNING: online_flag_file not found: {online_flag_file}")

    if quack_interval_s > 0:
        lines.append(f"mode='quack' quackinterval={quack_interval_s} quackmode='beg'")
    lines.append(f"mode='shadow' tolerance={shadow_tolerance_m}")
    lines.append("mode='clip' clipzeros=True")
    if do_tfcrop:
        tfcrop_cmd = "mode='tfcrop' timecutoff=3.0 freqcutoff=3.0"
        if spw_norm:
            tfcrop_cmd += f" spw={spw_norm!r}"
        lines.append(tfcrop_cmd)
    lines.append("mode='extend' extendpols=True")

    return "\n".join(lines) + "\n"


_PREFLAG_HELPERS_SNIPPET = '''\
def _has_flag_version(vis, version_name="before_preflag"):
    """True if <vis>.flagversions already records version_name."""
    import os

    fv_dir = str(vis).rstrip("/") + ".flagversions"
    if os.path.exists(os.path.join(fv_dir, f"flags.{version_name}")):
        return True
    list_file = os.path.join(fv_dir, "FLAG_VERSION_LIST")
    if os.path.isfile(list_file):
        try:
            with open(list_file, errors="replace") as _fh:
                for _ln in _fh:
                    if ":" in _ln and _ln.split(":", 1)[0].strip() == version_name:
                        return True
        except OSError:
            pass
    return False


def _archive_cal_ms(cal_ms_path, src_ms_path, workdir_path):
    """Archive existing workdir/calibrators.ms to .attemptN before split."""
    import os

    if not os.path.exists(cal_ms_path):
        return
    if not workdir_path:
        raise RuntimeError("workdir is required to archive calibrators.ms.")
    real_cal = os.path.realpath(cal_ms_path)
    real_src = os.path.realpath(src_ms_path)
    real_wd = os.path.realpath(workdir_path)
    if (
        real_cal == real_src
        or os.path.dirname(real_cal) != real_wd
        or os.path.basename(real_cal) != "calibrators.ms"
    ):
        raise RuntimeError(
            f"Refusing to archive {cal_ms_path!r}: must resolve to "
            "workdir/calibrators.ms and not equal the input MS."
        )
    n = 1
    while os.path.exists(f"{cal_ms_path}.attempt{n}"):
        n += 1
    os.rename(cal_ms_path, f"{cal_ms_path}.attempt{n}")
'''


def _whole_spw_ids(spw: str) -> list[int]:
    """SpW IDs of a whole-SpW selection ('2~9', '0,3,5~7'). ValueError otherwise.

    split() with an spw selection renumbers SpWs from 0, while every caltable is
    applied to the full MS by its original SpW ID. So an spw selection is copied
    with mstransform(reindex=False), which keeps the original SpW IDs. A channel
    range would still change the channel count inside a SpW, so it is refused.
    """
    return parse_spw_selection(spw, n_spw=None, channels="reject", allow_wildcard=False)


_pf_ns: dict = {}
exec(_PREFLAG_HELPERS_SNIPPET, _pf_ns)  # noqa: S102 - our own source, defined above
_has_flag_version = _pf_ns["_has_flag_version"]
_archive_cal_ms = _pf_ns["_archive_cal_ms"]


def _build_script(
    ms_str: str,
    cmds_path: str,
    cal_ms: str,
    cal_fields: str,
    workdir: str = "",
    spw: str = "",
    do_split: bool = True,
) -> str:
    """Return a self-contained preflag (+ optional split) Python script."""
    from ms_inspect.util.stage_log import RECORD_STAGE_SNIPPET as record

    if do_split:
        if spw:
            copy_call = f"""\
# split() would renumber the selected SpWs from 0; caltables are applied to the
# full MS by SpW ID, so keep the original IDs with mstransform(reindex=False).
mstransform(
    vis=ms_path,
    outputvis=cal_ms,
    field=cal_fields,
    spw={spw!r},
    datacolumn="data",
    keepflags=False,
    reindex=False,
)
"""
        else:
            copy_call = """\
split(
    vis=ms_path,
    outputvis=cal_ms,
    field=cal_fields,
    datacolumn="data",
    keepflags=False,
)
"""
        return f"""\
#!/usr/bin/env python
\"\"\"
Auto-generated by ms_apply_preflag (ms_modify).
Run with: python preflag.py
\"\"\"
from casatasks import flagdata, flagmanager, mstransform, split

{record}
{_PREFLAG_HELPERS_SNIPPET}
ms_path = {ms_str!r}
cmds_file = {cmds_path!r}
cal_ms = {cal_ms!r}
cal_fields = {cal_fields!r}
workdir = {workdir!r}

# Step 1 -- Restore clean pre-preflag flags on retry, or save initial backup once.
if _has_flag_version(ms_path, "before_preflag"):
    flagmanager(vis=ms_path, mode="restore", versionname="before_preflag", merge="replace")
else:
    flagmanager(vis=ms_path, mode="save", versionname="before_preflag", comment="Pre-preflag state")

flagdata(
    vis=ms_path,
    mode="list",
    inpfile=cmds_file,
    flagbackup=False,
)
print("Preflagging done.")

# Step 2 -- Archive any stale calibrators.ms and split calibrator fields cleanly.
# keepflags=False drops flagged rows so downstream calibration never sees them.
_archive_cal_ms(cal_ms, ms_path, workdir)
{copy_call}# Record both products only after split succeeds so a failed split leaves no
# half-completed preflag stage in stage_log.jsonl.
_summary = flagdata(vis=ms_path, mode="summary")
_flagged = (
    float(_summary["flagged"]) / float(_summary["total"]) if _summary.get("total") else None
)
_record_stage(workdir, "preflag", ms_path, {{"flagged_fraction": _flagged, "spw": {spw!r}}})
_record_stage(workdir, "preflag", cal_ms)
print(f"Calibrator split complete: {{cal_ms}}")
"""

    return f"""\
#!/usr/bin/env python
\"\"\"
Auto-generated by ms_apply_preflag (ms_modify, do_split=False).
Run with: python preflag.py
\"\"\"
from casatasks import flagdata, flagmanager

{record}
{_PREFLAG_HELPERS_SNIPPET}
ms_path = {ms_str!r}
cmds_file = {cmds_path!r}
workdir = {workdir!r}

# Step 1 -- Restore clean pre-preflag flags on retry, or save initial backup once.
if _has_flag_version(ms_path, "before_preflag"):
    flagmanager(vis=ms_path, mode="restore", versionname="before_preflag", merge="replace")
else:
    flagmanager(vis=ms_path, mode="save", versionname="before_preflag", comment="Pre-preflag state")

flagdata(
    vis=ms_path,
    mode="list",
    inpfile=cmds_file,
    flagbackup=False,
)
_summary = flagdata(vis=ms_path, mode="summary")
_flagged = (
    float(_summary["flagged"]) / float(_summary["total"]) if _summary.get("total") else None
)
_record_stage(workdir, "preflag", ms_path, {{"flagged_fraction": _flagged, "do_split": False, "spw": {spw!r}}})
print("In-place preflagging done (do_split=False).")
"""


def run(
    ms_path: str,
    workdir: str,
    cal_fields: str = "",
    online_flag_file: str = "",
    shadow_tolerance_m: float = 0.0,
    do_tfcrop: bool = True,
    execute: bool = False,
    quack_interval_s: float = 5.0,
    spw: str = "",
    do_split: bool = True,
    debug: bool = False,
    debug_params: dict | None = None,
) -> dict:
    """
    Apply deterministic pre-calibration flags and optionally split calibrators.

    Args:
        ms_path:           Path to the full MS.
        workdir:           Existing output directory.
        cal_fields:        CASA field selection string for calibrators (required
                           when do_split=True; ignored when do_split=False).
        online_flag_file:  Path to .flagonline.txt from importasdm (empty = skip).
        shadow_tolerance_m: Shadow tolerance in metres (default 0.0).
        do_tfcrop:         Apply conservative tfcrop pass (default True).
        quack_interval_s:  Seconds flagged at the start of each scan (default
                           5.0; 0 disables).
        spw:               Optional whole-SpW selection ('2~9', '0,3'). Scopes
                           the tfcrop pass in preflag_cmds.txt (including when
                           do_split=False) and, when do_split=True, copies
                           calibrators.ms with mstransform(reindex=False) so
                           original MS SpW IDs are preserved.
        do_split:          If True (default), split cal_fields to calibrators.ms.
                           If False, flag ms_path in place without splitting.
        execute:           If False (default), write scripts and return.
                           If True, run flagdata (+ split if do_split) in-process.

    Returns:
        Standard response envelope. Always includes cmds_path and script_path.
        When execute=True, also includes flags_applied (and cal_ms if do_split=True).
    """
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []

    cal_fields = normalize_field_sel(cal_fields or "").strip()
    spw = normalize_spw_sel(spw or "").strip()
    if do_split and not cal_fields:
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(
            "cal_fields is required when do_split=True.",
            ms_path=ms_path,
        )
    if not do_split and cal_fields:
        warnings.append(
            "cal_fields is ignored when do_split=False; flagdata(mode='list') flags ms_path in place."
        )
    if spw:
        n_spw: int | None = None
        try:
            with open_table(ms_str + "/SPECTRAL_WINDOW") as tb:
                n_spw = int(tb.nrows())
        except Exception:
            n_spw = None
        try:
            if n_spw is not None:
                parse_spw_selection(
                    spw,
                    n_spw=n_spw,
                    channels="reject",
                    allow_wildcard=False,
                    strict_bounds=True,
                )
            else:
                _whole_spw_ids(spw)
        except ValueError as exc:
            from ms_inspect.exceptions import ComputationError

            raise ComputationError(
                f"{exc}. ms_apply_preflag takes whole SpW IDs only: tfcrop and"
                " mstransform(reindex=False) require whole SpWs so caltables match the full MS.",
                ms_path=ms_path,
            ) from None
    if not do_split and not do_tfcrop and spw:
        warnings.append(
            "spw selection is used for tfcrop and calibrator split, so it has no effect "
            "when both do_split=False and do_tfcrop=False."
        )

    workdir_path = Path(workdir)
    if not workdir_path.exists():
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(
            f"workdir does not exist: {workdir}. Create it before calling this tool.",
            ms_path=ms_path,
        )

    cmds_path = str(workdir_path / "preflag_cmds.txt")
    script_path = str(workdir_path / "preflag.py")
    cal_ms = str(workdir_path / "calibrators.ms")
    if not do_split and Path(cal_ms).exists():
        warnings.append(
            f"do_split=False but {cal_ms} already exists in workdir from an earlier run; "
            "it will not be updated."
        )

    active_debug_tasks = (
        ("flagdata", "mstransform")
        if (do_split and spw)
        else (("flagdata", "split") if do_split else ("flagdata",))
    )
    _debug = debug_mode.validate(debug, debug_params, active_debug_tasks)
    if _debug:
        warnings.append(debug_mode.note(_debug))

    # Always write the flag command list
    cmds_content = _build_cmds_content(
        online_flag_file, shadow_tolerance_m, do_tfcrop, quack_interval_s, spw=spw
    )
    Path(cmds_path).write_text(cmds_content)
    casa_calls.append(f"write_cmds → {cmds_path}")

    n_cmd_lines = len(
        [ln for ln in cmds_content.splitlines() if ln.strip() and not ln.startswith("#")]
    )

    # Always write the script
    script_content = _build_script(
        ms_str,
        cmds_path,
        cal_ms,
        cal_fields,
        workdir=str(workdir_path),
        spw=spw,
        do_split=do_split,
    )
    write_script(script_path, script_content)
    debug_mode.inject_file(script_path, _debug)
    casa_calls.append(f"write_script → {script_path}")

    base_data: dict = {
        "cmds_path": fmt_field(cmds_path),
        "script_path": fmt_field(script_path),
        "n_flag_commands": fmt_field(n_cmd_lines),
        "do_split": do_split,
        "cal_fields": cal_fields if do_split else None,
        "spw": spw or None,
        "do_tfcrop": do_tfcrop,
        "quack_interval_s": quack_interval_s,
        "shadow_tolerance_m": shadow_tolerance_m,
        "online_flag_file": online_flag_file or None,
        "cal_ms": (
            fmt_field(None, flag="UNAVAILABLE", note="script not yet executed")
            if do_split
            else fmt_field(None, note="do_split=False; in-place flagging only")
        ),
    }

    if not execute:
        warnings.append(f"Scripts written to {workdir}. Run preflag.py externally.")
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=ms_path,
            data=base_data,
            warnings=warnings,
            casa_calls=casa_calls,
        )

    # execute=True: run in-process
    try:
        from casatasks import flagdata, flagmanager  # type: ignore[import]

        flagdata = debug_mode.wrap("flagdata", flagdata, _debug)
        if do_split:
            if spw:
                from casatasks import mstransform  # type: ignore[import]

                mstransform = debug_mode.wrap("mstransform", mstransform, _debug)
            else:
                from casatasks import split  # type: ignore[import]

                split = debug_mode.wrap("split", split, _debug)
    except ImportError:
        from ms_inspect.exceptions import CASANotAvailableError

        raise CASANotAvailableError(
            "casatasks is not installed or cannot be imported.",
            ms_path=ms_path,
        ) from None

    try:
        if _has_flag_version(ms_str, "before_preflag"):
            casa_calls.append(
                "casatasks.flagmanager(mode='restore', versionname='before_preflag', merge='replace')"
            )
            flagmanager(vis=ms_str, mode="restore", versionname="before_preflag", merge="replace")
        else:
            casa_calls.append("casatasks.flagmanager(mode='save', versionname='before_preflag')")
            flagmanager(
                vis=ms_str,
                mode="save",
                versionname="before_preflag",
                comment="Pre-preflag state",
            )
    except Exception as exc:
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(
            f"flagmanager(versionname='before_preflag') failed: {exc}",
            ms_path=ms_path,
        ) from exc

    casa_calls.append(f"casatasks.flagdata(mode='list', inpfile='{cmds_path}', flagbackup=False)")
    try:
        flagdata(
            vis=ms_str,
            mode="list",
            inpfile=cmds_path,
            flagbackup=False,
        )
    except Exception as exc:
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(
            f"flagdata(mode='list') failed: {exc}",
            ms_path=ms_path,
        ) from exc

    if do_split:
        if spw:
            casa_calls.append(
                f"casatasks.mstransform(field={cal_fields!r}, spw={spw!r}, "
                f"outputvis={cal_ms!r}, datacolumn='data', keepflags=False, reindex=False)"
            )
        else:
            casa_calls.append(
                f"casatasks.split(field={cal_fields!r}, outputvis={cal_ms!r}, "
                f"datacolumn='data', keepflags=False)"
            )
        try:
            _archive_cal_ms(cal_ms, ms_str, str(workdir_path))
            split_kwargs: dict = {
                "vis": ms_str,
                "outputvis": cal_ms,
                "field": cal_fields,
                "datacolumn": "data",
                "keepflags": False,
            }
            if spw:
                mstransform(**split_kwargs, spw=spw, reindex=False)
            else:
                split(**split_kwargs)
        except Exception as exc:
            from ms_inspect.exceptions import ComputationError

            raise ComputationError(
                f"{'mstransform' if spw else 'split'} to calibrators.ms failed: {exc}",
                ms_path=ms_path,
            ) from exc

    # flagdata(action='apply') returns nothing useful, so measure the flagged
    # fraction the pass produced instead of asserting that it worked.
    summary = flagdata(vis=ms_str, mode="summary")
    total = float(summary.get("total") or 0.0)
    flagged_fraction = float(summary["flagged"]) / total if total else None
    preflag_meas: dict = {"flagged_fraction": flagged_fraction, "spw": spw}
    if not do_split:
        preflag_meas["do_split"] = False
    record_stage(
        str(workdir_path),
        "preflag",
        ms_str,
        preflag_meas,
    )

    if do_split:
        record_stage(str(workdir_path), "preflag", cal_ms)
        base_data["cal_ms"] = fmt_field(cal_ms)
    base_data["flags_applied"] = fmt_field(True)
    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data=base_data,
        warnings=warnings,
        casa_calls=casa_calls,
    )
