"""
flag_caltable.py — ms_flag_caltable

Runs an autoflag pass (rflag or tfcrop) on the *solutions* of a calibration
table, to catch RFI-contaminated outlier solutions that still pass the solve-time
SNR cut. Intended to run after a caltable is created and before it is applied
on-the-fly as a prior in subsequent solves.

mode='manual' instead flags a caller-named selection (antenna, spw, field, scan,
timerange, observation — the only selections flagdata supports on a caltable)
with a required reason. The caller chooses what to flag; the tool refuses an
empty selection, because flagdata(mode='manual') with no selection flags the
whole table. Manual mode works on any table type, including K, and skips the
solution-interval check (it judges nothing against neighbours). flagdata does
not support correlation selection in manual mode on caltables, so single-
polarisation manual flags are not offered.

Mode is auto-routed from the table's VisCal type (the same keyword
ms_calsol_stats reads):

    B  (bandpass)        → tfcrop   (per-channel spikes)
    G, T (gain)          → rflag    (per-solution amplitude/phase outliers)
    D, Df, Dgen (leakage)→ rflag
    K, Kcross, KAntPos   → refused  — one value per antenna; autoflag is not
                                      meaningful on a delay/position table
                                      (mode='manual' is allowed)

Gain tables (G, T) are flagged along time, so rflag needs enough solution
intervals per antenna to have neighbours to compare against. With solint='inf'
and a handful of scans there are only 2-3 points per antenna per field, and rflag
flags real solutions (observed: a flux calibrator went 16% -> 28% flagged on 2 scans). The
tool counts solution intervals per (field, SpW, antenna) and reports them; when
the median is below min_intervals (default 10) auto-routing refuses, and an
explicit mode= override runs with a warning quoting the counts.

A single sigma knob (default 5.0; 6.0 is more conservative) maps to the relevant
flagdata thresholds per mode. The tool reports the flagged fraction before and
after so the caller (skill) can apply its own go/no-go logic — e.g. > 30%
flagged means the a-priori flagging was insufficient and the solve should be
redone, not that sigma should simply be loosened.

Script output:
  workdir/flag_caltable.py — self-contained driver script
"""

from __future__ import annotations

from pathlib import Path

from ms_inspect.util.casa_context import open_table
from ms_inspect.util.formatting import field as fmt_field
from ms_inspect.util.formatting import response_envelope
from ms_inspect.util.logs import write_script
from ms_modify import debug_mode
from ms_modify.manual_selection import validate_manual_selection
from ms_modify.pathguard import next_script_path

TOOL_NAME = "ms_flag_caltable"
#: CASA tasks this tool calls; the valid debug_params keys (debug_mode.py).
DEBUG_TASKS = ("flagdata",)

# VisCal type (first token, ' Jones' stripped) → autoflag mode.
_MODE_BY_TYPE: dict[str, str] = {
    "B": "tfcrop",
    "G": "rflag",
    "T": "rflag",
    "D": "rflag",
    "Df": "rflag",
    "Dgen": "rflag",
}

# Delay / antenna-position tables: one value per antenna, nothing to autoflag;
# they store real-valued solutions in FPARAM (no CPARAM column).
_REFUSED_TYPES = {"K", "Kcross", "KAntPos"}
_FPARAM_TYPES_LOWER = {t.lower() for t in _REFUSED_TYPES}


def _first_viscal_token(viscal_type: str) -> str:
    """First whitespace-delimited token of VisCal type, or '' if blank."""
    tokens = (viscal_type or "").split()
    return tokens[0] if tokens else ""


# Types flagged along the time axis: need enough solution intervals per antenna.
_TIME_AXIS_TYPES = {"G", "T"}

# flagdata selections supported on a caltable (casadocs flagdata, Note section).
SELECTION_KEYS = ("antenna", "spw", "field", "scan", "timerange", "observation")


def _validate_caltable_path(caltable_path: str) -> Path:
    """Resolve and validate a CASA calibration-table path (exists + table.info)."""
    from ms_inspect.exceptions import ComputationError

    p = Path(caltable_path).expanduser().resolve()
    if not p.exists():
        raise ComputationError(f"Calibration table not found: {p}", ms_path=caltable_path)
    if not (p / "table.info").exists():
        raise ComputationError(
            f"'{p}' exists but is not a CASA table (missing 'table.info').",
            ms_path=caltable_path,
        )
    return p


def _read_viscal_type(caltable_path: str) -> str:
    """Read the VisCal keyword and return the first token (' Jones' stripped)."""
    with open_table(caltable_path) as tb:
        viscal = tb.getkeywords().get("VisCal", "")
    return viscal.replace(" Jones", "").strip()


def summarize_intervals(field_ids, spw_ids, ant_ids, times) -> dict:
    """Solution intervals (distinct TIME values) per (field, SpW, antenna). CASA-free.

    Returns {'min', 'median', 'max', 'n_groups'}; all None when the table is empty.
    """
    import numpy as np

    groups: dict[tuple[int, int, int], set[float]] = {}
    for f, s, a, t in zip(field_ids, spw_ids, ant_ids, times, strict=True):
        groups.setdefault((int(f), int(s), int(a)), set()).add(round(float(t), 3))
    if not groups:
        return {"min": None, "median": None, "max": None, "n_groups": 0}
    counts = np.array([len(v) for v in groups.values()])
    return {
        "min": int(counts.min()),
        "median": float(np.median(counts)),
        "max": int(counts.max()),
        "n_groups": int(counts.size),
    }


def _read_intervals(caltable_path: str) -> dict:
    """Count solution intervals per (field, SpW, antenna) in a caltable."""
    with open_table(caltable_path) as tb:
        return summarize_intervals(
            tb.getcol("FIELD_ID"),
            tb.getcol("SPECTRAL_WINDOW_ID"),
            tb.getcol("ANTENNA1"),
            tb.getcol("TIME"),
        )


def check_intervals(
    viscal_type: str, mode_override: str | None, intervals: dict, min_intervals: int
) -> str | None:
    """Raise (auto-routed) or return a warning (explicit mode) when a time-axis
    table has too few solution intervals per antenna for rflag/tfcrop to judge."""
    from ms_inspect.exceptions import ComputationError

    if mode_override == "manual":
        return None
    first = _first_viscal_token(viscal_type)
    med = intervals.get("median")
    if first not in _TIME_AXIS_TYPES or med is None or med >= min_intervals:
        return None
    msg = (
        f"{viscal_type} table has a median of {med:g} solution intervals per "
        f"(field, SpW, antenna) (min {intervals['min']}, max {intervals['max']}), "
        f"below min_intervals={min_intervals}. Autoflagging along time with so few "
        "points flags real solutions."
    )
    if mode_override is None:
        raise ComputationError(
            msg + " Inspect with ms_calsol_stats and flag named solutions with "
            "mode='manual', or pass mode='rflag'/'tfcrop' explicitly to override.",
            ms_path="",
        )
    return msg + " Running anyway because mode was passed explicitly."


def _resolve_mode(viscal_type: str, mode_override: str | None) -> str:
    """Pick the autoflag mode for this table type, honouring an explicit override."""
    from ms_inspect.exceptions import ComputationError

    if mode_override:
        if mode_override not in ("rflag", "tfcrop", "manual"):
            raise ComputationError(
                f"mode must be 'rflag', 'tfcrop' or 'manual', got {mode_override!r}.",
                ms_path="",
            )
        return mode_override

    first = _first_viscal_token(viscal_type)
    if first.lower() in _FPARAM_TYPES_LOWER:
        raise ComputationError(
            f"VisCal type '{viscal_type}' is a delay/position table (one value per "
            "antenna). Autoflagging its solutions is not meaningful — skip it. Inspect "
            "with ms_calsol_stats and flag named antennas with mode='manual' instead.",
            ms_path="",
        )
    if first not in _MODE_BY_TYPE:
        raise ComputationError(
            f"Cannot auto-route mode for VisCal type '{viscal_type}'. Pass mode explicitly "
            "('rflag' or 'tfcrop') if you are sure this table should be autoflagged.",
            ms_path="",
        )
    return _MODE_BY_TYPE[first]


def _resolve_datacolumn(viscal_type: str, mode: str, datacolumn: str) -> tuple[str, str | None]:
    """Resolve the solution column for flagdata; auto-map default CPARAM -> FPARAM
    on real-valued K/KCROSS/KAntPos tables in non-manual modes. CASA-free."""
    col = (datacolumn or "").strip() or "CPARAM"
    if mode == "manual":
        return col, None
    first = _first_viscal_token(viscal_type).lower()
    if first in _FPARAM_TYPES_LOWER and col.upper() == "CPARAM":
        return (
            "FPARAM",
            f"VisCal type '{viscal_type}' stores real solutions in FPARAM (no CPARAM column); "
            "using datacolumn='FPARAM' instead of default 'CPARAM'.",
        )
    return col, None


def check_selection(mode: str, selection: dict[str, str], reason: str) -> dict[str, str]:
    """Validate the manual selection and return its non-empty entries. CASA-free.

    Manual mode needs at least one selection (an empty one flags the whole table)
    and a reason. Autoflag modes take no selection: they run on the whole table.
    """
    from ms_inspect.exceptions import ComputationError

    if mode == "manual":
        return validate_manual_selection(selection, reason, SELECTION_KEYS, "caltable")
    given = sorted(k for k, v in selection.items() if v and v.strip())
    if given:
        raise ComputationError(
            f"Selection {given} applies only to mode='manual'; "
            f"mode={mode!r} runs on the whole table.",
            ms_path="",
        )
    return {}


def _flag_kwargs(mode: str, sigma: float, selection: dict[str, str]) -> dict:
    """flagdata keyword arguments for the apply call, by mode."""
    if mode == "manual":
        return dict(selection)
    if mode == "tfcrop":
        return {"timecutoff": sigma, "freqcutoff": sigma}
    return {"timedevscale": sigma, "freqdevscale": sigma}  # rflag


def _build_script(
    caltable_str: str,
    mode: str,
    datacolumn: str,
    sigma: float,
    flagbackup: bool,
    selection: dict[str, str] | None = None,
    reason: str = "",
    workdir: str = "",
) -> str:
    """Return a self-contained flag_caltable.py driver script."""
    from ms_inspect.util.stage_log import RECORD_STAGE_SNIPPET as record

    kwargs = _flag_kwargs(mode, sigma, selection or {})
    flag_kwargs = ", ".join(f"{k}={v!r}" for k, v in kwargs.items())
    if mode == "manual":
        what = (
            f"Manually flags caltable solutions matching {kwargs!r}.\n"
            f"Reason: {reason}\n"
            "Prints the flagged fraction before and after."
        )
        datacol_kwarg = ""
    else:
        what = (
            f"Autoflags caltable solutions (mode={mode!r}, datacolumn={datacolumn!r}) at\n"
            f"sigma={sigma}. Prints the flagged fraction before and after so you can decide\n"
            "whether the a-priori flagging was sufficient (> 30% flagged -> improve preflag\n"
            "and redo the solve rather than loosening sigma)."
        )
        datacol_kwarg = f"\n    datacolumn={datacolumn!r},"

    record_block = f"\n{record}\n" if workdir else ""
    record_call = (
        f'\n_record_stage({workdir!r}, "flag_caltable", caltable, '
        f'{{"mode": {mode!r}, "flagged_frac_before": round(_frac(before), 4), '
        f'"flagged_frac_after": round(_frac(after), 4)}})'
        if workdir
        else ""
    )

    return f"""\
#!/usr/bin/env python
\"\"\"
Auto-generated by ms_flag_caltable (ms_modify).
Run with: python flag_caltable.py

{what}
\"\"\"
from casatasks import flagdata
{record_block}
caltable = {caltable_str!r}


def _frac(summary):
    tot = summary.get("total", 0) or 0
    return (summary.get("flagged", 0) / tot) if tot else 0.0


before = flagdata(vis=caltable, mode="summary")
print(f"Flagged fraction before: {{_frac(before):.4f}}")

flagdata(
    vis=caltable,
    mode={mode!r},
    action="apply",{datacol_kwarg}
    {flag_kwargs},
    flagbackup={flagbackup!r},
)

after = flagdata(vis=caltable, mode="summary")
print(f"Flagged fraction after:  {{_frac(after):.4f}}")
print(f"Delta: {{_frac(after) - _frac(before):.4f}}"){record_call}
"""


def run(
    caltable_path: str,
    workdir: str,
    sigma: float = 5.0,
    mode: str | None = None,
    datacolumn: str = "CPARAM",
    flagbackup: bool = True,
    min_intervals: int = 10,
    execute: bool = False,
    antenna: str = "",
    spw: str = "",
    field: str = "",
    scan: str = "",
    timerange: str = "",
    observation: str = "",
    reason: str = "",
    debug: bool = False,
    debug_params: dict | None = None,
) -> dict:
    """
    Generate (and optionally execute) an autoflag pass on a caltable's solutions.

    Args:
        caltable_path: Path to the CASA calibration table.
        workdir:       Existing directory for the generated script.
        sigma:         Threshold scale (default 5.0; 6.0 is more conservative).
                       Maps to timecutoff/freqcutoff (tfcrop) or
                       timedevscale/freqdevscale (rflag).
        mode:          'rflag', 'tfcrop' or 'manual'. Default None → auto-route
                       from the table's VisCal type (B→tfcrop, G/T/D→rflag,
                       K→refused). 'manual' flags `selection` on any table type.
        datacolumn:    Solution column to flag on. Default 'CPARAM' (complex
                       solutions: B, G, D). Use 'FPARAM' only for real-valued
                       tables.
        flagbackup:    Save a .flagversions backup of the caltable first (default True).
        min_intervals: For gain tables (G, T): minimum median number of solution
                       intervals per (field, SpW, antenna) for autoflagging. Below
                       it, auto-routing refuses; an explicit mode runs with a
                       warning (default 10).
        execute:       If False (default), write flag_caltable.py and return.
                       If True, run the summary→apply→summary sequence in-process
                       and report flagged_frac_before/after/delta.
        antenna, spw, field, scan, timerange, observation:
                       mode='manual' only: flagdata selection (the selections
                       flagdata supports on a caltable). At least one non-empty.
        reason:        mode='manual' only, required: why these solutions are
                       flagged. Written into the script header and returned.

    Returns:
        Standard response envelope. Always includes script_path, viscal_type,
        resolved mode, datacolumn, and sigma. When execute=True, also includes
        flagged_frac_before, flagged_frac_after, flagged_frac_delta.
    """
    from ms_inspect.exceptions import ComputationError

    p = _validate_caltable_path(caltable_path)
    caltable_str = str(p)

    workdir_path = Path(workdir)
    if not workdir_path.exists():
        raise ComputationError(
            f"workdir does not exist: {workdir}. Create it before calling this tool.",
            ms_path=caltable_path,
        )
    if sigma <= 0:
        raise ComputationError(f"sigma must be > 0, got {sigma}.", ms_path=caltable_path)

    casa_calls: list[str] = []
    warnings: list[str] = []

    viscal_type = _read_viscal_type(caltable_str)
    casa_calls.append(f"tb.getkeywords() → VisCal='{viscal_type} Jones'")
    resolved_mode = _resolve_mode(viscal_type, mode)
    resolved_datacolumn, datacol_warn = _resolve_datacolumn(viscal_type, resolved_mode, datacolumn)
    if datacol_warn:
        warnings.append(datacol_warn)
    selection = dict(
        antenna=antenna,
        spw=spw,
        field=field,
        scan=scan,
        timerange=timerange,
        observation=observation,
    )
    sel = check_selection(resolved_mode, selection, reason)
    intervals = _read_intervals(caltable_str)
    casa_calls.append("tb.getcol(FIELD_ID, SPECTRAL_WINDOW_ID, ANTENNA1, TIME) → intervals")
    interval_warn = check_intervals(viscal_type, mode, intervals, min_intervals)
    if interval_warn:
        warnings.append(interval_warn)

    script_path = str(next_script_path(workdir_path, "flag_caltable.py"))
    script_content = _build_script(
        caltable_str=caltable_str,
        mode=resolved_mode,
        datacolumn=resolved_datacolumn,
        sigma=sigma,
        flagbackup=flagbackup,
        selection=sel,
        reason=reason,
        workdir=str(workdir_path),
    )
    _debug = debug_mode.validate(debug, debug_params, DEBUG_TASKS)
    if _debug:
        warnings.append(debug_mode.note(_debug))
    write_script(script_path, script_content)
    debug_mode.inject_file(script_path, _debug)
    casa_calls.append(f"write_script → {script_path}")

    base_data: dict = {
        "script_path": fmt_field(script_path),
        "viscal_type": fmt_field(viscal_type),
        "mode": fmt_field(resolved_mode),
        "datacolumn": resolved_datacolumn,
        "sigma": sigma,
        "solution_intervals": intervals,
        "min_intervals": min_intervals,
    }
    if resolved_mode == "manual":
        base_data["selection"] = sel
        base_data["reason"] = reason.strip()

    if not execute:
        warnings.append(
            f"Script written to {script_path}. Run it externally, or call again with "
            "execute=True."
            + (
                ""
                if resolved_mode == "manual"
                else " If > 30% of solutions are flagged, improve the a-priori "
                "flagging and redo the solve rather than only loosening sigma."
            )
        )
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=caltable_path,
            data=base_data,
            warnings=warnings,
            casa_calls=casa_calls,
        )

    # execute=True: run in-process
    try:
        from casatasks import flagdata  # type: ignore[import]

        flagdata = debug_mode.wrap("flagdata", flagdata, _debug)
    except ImportError:
        from ms_inspect.exceptions import CASANotAvailableError

        raise CASANotAvailableError(
            "casatasks is not installed or cannot be imported.",
            ms_path=caltable_path,
        ) from None

    def _frac(summary: dict) -> float:
        tot = summary.get("total", 0) or 0
        return (summary.get("flagged", 0) / tot) if tot else 0.0

    flag_kwargs = _flag_kwargs(resolved_mode, sigma, sel)
    if resolved_mode != "manual":
        flag_kwargs["datacolumn"] = resolved_datacolumn

    try:
        before = flagdata(vis=caltable_str, mode="summary")
        casa_calls.append("casatasks.flagdata(mode='summary') [before]")
        flagdata(
            vis=caltable_str,
            mode=resolved_mode,
            action="apply",
            flagbackup=flagbackup,
            **flag_kwargs,
        )
        casa_calls.append(
            f"casatasks.flagdata(mode={resolved_mode!r}, action='apply', {flag_kwargs})"
        )
        after = flagdata(vis=caltable_str, mode="summary")
        casa_calls.append("casatasks.flagdata(mode='summary') [after]")
    except Exception as exc:
        raise ComputationError(
            f"flagdata autoflag on caltable failed: {exc}",
            ms_path=caltable_path,
        ) from exc

    frac_before = _frac(before)
    frac_after = _frac(after)
    delta = frac_after - frac_before
    from ms_inspect.util.stage_log import record_stage

    record_stage(
        str(workdir_path),
        "flag_caltable",
        caltable_str,
        {
            "mode": resolved_mode,
            "flagged_frac_before": round(frac_before, 4),
            "flagged_frac_after": round(frac_after, 4),
        },
    )
    base_data["flagged_frac_before"] = fmt_field(round(frac_before, 4))
    base_data["flagged_frac_after"] = fmt_field(round(frac_after, 4))
    base_data["flagged_frac_delta"] = fmt_field(round(delta, 4))

    if resolved_mode != "manual" and frac_after > 0.30:
        warnings.append(
            f"Flagged fraction after autoflag is {frac_after:.1%} (> 30%). The a-priori "
            "flagging was likely insufficient — improve preflag and redo this solve "
            "rather than loosening sigma. If it stays high after redoing, try sigma=6.0."
        )

    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=caltable_path,
        data=base_data,
        warnings=warnings,
        casa_calls=casa_calls,
    )
