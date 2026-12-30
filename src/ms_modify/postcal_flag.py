"""
postcal_flag.py — ms_postcal_flag

Post-calibration RFI flagging on the phase calibrator AND science target, after
the final applycal. The pre-cal pipeline flags calibrators only; this routine
extends flagging to the fields that were never cleaned, and bakes the SpW-triage
decision (from ms_spw_amp_severity, reasoned in skill 13) into the FLAG column.

An ordered sequence of direct flagdata(action='apply') passes, preceded by a
single flagmanager save:
  1. clip      — optional ceiling on |CORRECTED - MODEL| (datacolumn='residual'),
                 per field / SpW / parallel-hand correlation
  2. tfcrop    — on the SpWs being KEPT (salvage localized RFI, preserve bandwidth)
  3. rflag     — likewise
  4. manual    — fully flag the drop-tier SpWs (so all downstream steps respect it)

Amplitude clipping is only meaningful against a known model. A clip on
|CORRECTED| of a field with real sky (phase calibrator, science target) clips
against the sky, not the noise, and a threshold pooled over fields is set by the
brightest one. So any clip (clip_sigma or clipmax) requires
datacolumn='residual' AND a real MODEL on every selected field (not the 1 Jy
default); otherwise the tool raises. tfcrop/rflag carry no such requirement.

Why direct passes, not flagdata(mode='list'): CASA 6.7.5 aborts the list-mode
report-aggregation path with KeyError 'nreport' after the flags are computed
(notably when an agent's report is empty). This bit the initial-rflag step on
two separate runs; the same list-mode path underlies this tool, so it issues
one flagdata call per command instead. Single agent per call, no report merge.

field is REQUIRED. Flagging CORRECTED on fields whose calibration is not valid
flags almost everything; the caller scopes this to the phase cal + target.

Script output:
  workdir/postcal_flag.py       — self-contained driver script
"""

from __future__ import annotations

import math
from numbers import Real
from pathlib import Path

from ms_inspect.util.casa_context import validate_ms_path
from ms_inspect.util.formatting import field as fmt_field
from ms_inspect.util.formatting import normalize_field_sel, normalize_spw_sel, response_envelope
from ms_inspect.util.logs import write_script
from ms_inspect.util.selection import match_field_names, parallel_corr_by_ddid
from ms_modify import debug_mode
from ms_modify.pathguard import NEXT_FLAG_VERSION_SNIPPET, next_flag_version, next_script_path

TOOL_NAME = "ms_postcal_flag"
#: CASA tasks this tool calls; the valid debug_params keys (debug_mode.py).
DEBUG_TASKS = ("flagdata",)

_FLAG_VERSION = "before_postcal_flag"

_DATACOL_MAP = {
    "corrected": "CORRECTED_DATA",
    "data": "DATA",
    "model": "MODEL_DATA",
}

# Unwritten CASA MODEL_DATA is exact float32 1.0 + 0.0j across every channel,
# SpW, baseline, and parallel hand. Tight tolerances plus an amplitude-spread
# check distinguish genuine ~1 Jy point-source calibrators (e.g. 3C48 ~ 1.00 Jy,
# 3C138 ~ 0.96 Jy at Ka-band) from unwritten defaults.
_DEFAULT_MODEL_AMP_TOL = 1e-5
_DEFAULT_MODEL_PHASE_RMS_DEG = 1e-3
_DEFAULT_MODEL_AMP_STD_TOL = 1e-5


def _is_finite_real(val: object) -> bool:
    return isinstance(val, Real) and not isinstance(val, bool) and math.isfinite(float(val))


def _is_pos_finite_real(val: object) -> bool:
    return _is_finite_real(val) and float(val) > 0.0


def _format_pos_float(val: float) -> float:
    """Round to 6 decimal places without underflowing tiny positive values to 0.0."""
    rounded = round(val, 6)
    if val > 0.0 and rounded <= 0.0:
        return float(f"{val:.6g}")
    return rounded


def _valid_nonzero_complex(arr, np):
    """Finite, non-zero complex samples promoted to complex128 without overflow."""
    finite = arr[np.isfinite(arr)]
    nonzero = finite[(finite.real != 0) | (finite.imag != 0)]
    return nonzero.astype(np.complex128, copy=False)


def _parse_spw_ids(spw_sel: str) -> list[int]:
    """Parse a comma-separated SpW selection into whole-SpW ints.

    Supports plain ids ('0,3,5') and inclusive ranges ('0~7', '20~28'); the two
    may be mixed ('16,20~28'). Channel syntax ('0:5~10') is NOT supported — the
    robust clip is computed per whole SpW, so any token carrying a ':channel'
    selection is skipped entirely rather than silently widened to the whole SpW.
    Returns sorted, de-duplicated ids.
    """
    ids: set[int] = set()
    for raw in spw_sel.split(","):
        tok = raw.strip()
        if not tok or ":" in tok:
            continue
        if "~" in tok:
            lo_s, _, hi_s = tok.partition("~")
            lo_s, hi_s = lo_s.strip(), hi_s.strip()
            if lo_s.isdigit() and hi_s.isdigit():
                lo, hi = int(lo_s), int(hi_s)
                if lo <= hi:
                    ids.update(range(lo, hi + 1))
        elif tok.isdigit():
            ids.add(int(tok))
    return sorted(ids)


def check_clip_policy(datacolumn: str, clip_sigma: float | None, clipmax: float | None) -> None:
    """Raise ValueError if an amplitude clip is invalid or requested on a non-residual column."""
    if clip_sigma is None and clipmax is None:
        return
    if clip_sigma is not None and not _is_pos_finite_real(clip_sigma):
        raise ValueError(f"clip_sigma must be finite and > 0; got {clip_sigma!r}.")
    if clipmax is not None and not _is_pos_finite_real(clipmax):
        raise ValueError(f"clipmax must be finite and > 0; got {clipmax!r}.")
    if datacolumn.lower() not in ("residual", "residual_data"):
        raise ValueError(
            f"amplitude clip requested on datacolumn={datacolumn!r}. A clip is only "
            "meaningful on the residual (CORRECTED - MODEL) of a field with a real model; "
            "on CORRECTED it clips the sky. Use datacolumn='residual' on modelled fields, "
            "or set clip_sigma=None and clipmax=None and rely on tfcrop/rflag."
        )


def model_is_default(
    par_amp: float,
    par_phase_rms_deg: float,
    par_amp_std: float | None = None,
) -> bool:
    """True if a field's MODEL matches the unwritten constant 1+0j CASA default. CASA-free.

    Requires amplitude within 1e-5 of 1.0 Jy, RMS phase around 0 deg within
    1e-3 deg, and (when supplied) amplitude std across channels/SpWs within
    1e-5 Jy. ``par_amp_std`` defaults to None for 2-argument callers.
    """
    if not (_is_finite_real(par_amp) and _is_finite_real(par_phase_rms_deg)):
        return False
    if par_amp_std is not None and not (
        _is_finite_real(par_amp_std) and 0.0 <= float(par_amp_std) <= _DEFAULT_MODEL_AMP_STD_TOL
    ):
        return False
    return (
        abs(float(par_amp) - 1.0) <= _DEFAULT_MODEL_AMP_TOL
        and 0.0 <= float(par_phase_rms_deg) <= _DEFAULT_MODEL_PHASE_RMS_DEG
    )


def _robust_clip_thresholds(
    ms_str: str,
    field_sel: str,
    keep_spw_ids: list[int] | None,
    clip_sigma: float,
    floor_spw_ids: list[int] | None = None,
    max_samples: int = 20_000,
) -> tuple[
    dict[tuple[str, int, str], float],
    dict[tuple[str, int, str], float | None],
    list[str],
]:
    """Per-(field, SpW, corr) clip ceiling on |CORRECTED - MODEL|.

    sigma = 1.4826 * MAD of Re(residual) on unflagged finite samples (parallel
    hands, rows sampled to ~max_samples per field/SpW). Ceiling = clip_sigma * sigma.
    With ``keep_spw_ids=None``, all SpWs listed in DATA_DESCRIPTION are checked.
    With floor_spw_ids, each (field, corr) uses the median positive sigma over
    those SpWs (a thermal floor from known-clean windows) for every kept SpW
    instead of the SpW's own sigma, which inflates when RFI occupies most of the SpW.

    Raises ValueError if the selection matches nothing or any selected field's
    MODEL is the unwritten 1 Jy default. Returns (thresholds, sigmas, warnings),
    keyed by tuple (field_name, spw_id, corr).
    """
    import numpy as np

    from ms_inspect.util.casa_context import open_table

    if not _is_pos_finite_real(clip_sigma):
        raise ValueError(f"clip_sigma must be finite and > 0; got {clip_sigma!r}.")

    warnings: list[str] = []
    with open_table(ms_str + "/FIELD") as tb:
        names = [str(n) for n in tb.getcol("NAME")]
    field_ids = match_field_names(names, field_sel)
    with open_table(ms_str + "/DATA_DESCRIPTION") as tb:
        dd_to_spw = [int(x) for x in tb.getcol("SPECTRAL_WINDOW_ID")]
    corr_by_dd = parallel_corr_by_ddid(ms_str)
    resolved_keep = sorted(set(dd_to_spw)) if keep_spw_ids is None else sorted(set(keep_spw_ids))
    want = set(resolved_keep) | set(floor_spw_ids or [])

    sigmas: dict[tuple[str, int, str], float] = {}
    active_spws_by_field: dict[str, set[int]] = {}
    seen_corrs_by_field: dict[str, set[str]] = {}
    for fid in field_ids:
        active_spws_by_field.setdefault(names[fid], set())
        seen_corrs_by_field.setdefault(names[fid], set())

    no_model: list[str] = []
    with open_table(ms_str) as tb:
        cols = set(tb.colnames())
        for need in ("CORRECTED_DATA", "MODEL_DATA"):
            if need not in cols:
                raise ValueError(
                    f"{need} not present; a residual clip needs both CORRECTED and MODEL."
                )
        for fid in field_ids:
            fname = names[fid]
            mod_unflagged_parts: list = []
            mod_all_parts: list = []
            for ddid, spw in enumerate(dd_to_spw):
                if ddid >= len(corr_by_dd) or spw not in want or not corr_by_dd[ddid]:
                    continue
                sub = tb.query(
                    f"DATA_DESC_ID == {ddid} && FIELD_ID == {fid} && ANTENNA1 != ANTENNA2"
                )
                try:
                    n = int(sub.nrows())
                    if n == 0:
                        continue
                    active_spws_by_field[fname].add(spw)
                    step = max(1, n // max(1, max_samples // 64))
                    c = sub.getcol("CORRECTED_DATA", startrow=0, nrow=-1, rowincr=step)
                    m = sub.getcol("MODEL_DATA", startrow=0, nrow=-1, rowincr=step)
                    f = sub.getcol("FLAG", startrow=0, nrow=-1, rowincr=step).astype(bool)
                finally:
                    sub.close()
                for ci, cname in corr_by_dd[ddid]:
                    seen_corrs_by_field[fname].add(cname)
                    mod = m[ci]
                    unflagged_valid = _valid_nonzero_complex(mod[~f[ci]], np)
                    if unflagged_valid.size:
                        mod_unflagged_parts.append(unflagged_valid)
                    elif not mod_unflagged_parts:
                        all_valid = _valid_nonzero_complex(mod, np)
                        if all_valid.size:
                            mod_all_parts.append(all_valid)

                    res = (c[ci] - mod)[~f[ci]]
                    r = res[np.isfinite(res)].real.astype(np.float64, copy=False)
                    if r.size < 100:
                        continue
                    sigma = float(1.4826 * np.median(np.abs(r - np.median(r))))
                    if math.isfinite(sigma):
                        sigmas[(fname, spw, cname)] = sigma
            mod_parts = mod_unflagged_parts or mod_all_parts
            if mod_parts:
                all_mod = np.concatenate(mod_parts)
                mod_amps = np.abs(all_mod)
                par_amp = float(np.median(mod_amps))
                par_phase_rms = float(
                    np.sqrt(
                        np.mean(
                            (np.angle(all_mod) * (180.0 / math.pi)) ** 2,
                            dtype=np.float64,
                        )
                    )
                )
                par_amp_std = float(np.std(mod_amps, dtype=np.float64))
                if model_is_default(par_amp, par_phase_rms, par_amp_std):
                    no_model.append(fname)
    if no_model:
        raise ValueError(
            f"field(s) {no_model} have MODEL at the 1 Jy default (no real model); a residual "
            "clip there clips the sky. Restrict the clip to fields with a setjy/polcal model."
        )

    thresholds: dict[tuple[str, int, str], float] = {}
    sig_out: dict[tuple[str, int, str], float | None] = {}
    for fid in field_ids:
        fname = names[fid]
        target_spws = sorted(active_spws_by_field[fname]) if keep_spw_ids is None else resolved_keep
        for cname in sorted(seen_corrs_by_field[fname]):
            floor = None
            if floor_spw_ids:
                fl = [
                    sigmas[(fname, s, cname)]
                    for s in floor_spw_ids
                    if (fname, s, cname) in sigmas
                    and math.isfinite(sigmas[(fname, s, cname)])
                    and sigmas[(fname, s, cname)] > 0.0
                ]
                if fl:
                    floor = float(np.median(fl))
                else:
                    warnings.append(f"{fname}/{cname}: no floor_spw data; using per-SpW sigma.")
            for spw in target_spws:
                own = sigmas.get((fname, spw, cname))
                sg = floor if floor is not None else own
                if sg is None:
                    warnings.append(
                        f"{fname} SpW {spw} {cname}: no unflagged finite residual; no clip."
                    )
                    continue
                if not math.isfinite(sg) or sg <= 0.0:
                    warnings.append(
                        f"{fname} SpW {spw} {cname}: residual MAD is zero or non-finite; "
                        "skipping clip to avoid flagging all nonzero data."
                    )
                    continue
                raw_thresh = float(clip_sigma) * sg
                if not math.isfinite(raw_thresh) or raw_thresh <= 0.0:
                    warnings.append(
                        f"{fname} SpW {spw} {cname}: non-positive or non-finite clip "
                        f"threshold ({raw_thresh}); skipping clip."
                    )
                    continue
                key = (fname, spw, cname)
                thresholds[key] = _format_pos_float(raw_thresh)
                if own is None or not math.isfinite(own):
                    sig_out[key] = None
                else:
                    sig_out[key] = _format_pos_float(own)
    return thresholds, sig_out, warnings


def _build_flag_calls(
    field: str,
    keep_spw: str,
    drop_spw: str,
    datacolumn: str,
    clipmax: float | None,
    clip_thresholds: dict[tuple[str, int, str], float] | dict[str, float] | None,
    uvrange: str,
    timedevscale: float,
    freqdevscale: float,
    timecutoff: float,
    freqcutoff: float,
) -> list[dict]:
    """Build the ordered list of flagdata call kwargs (one dict per pass).

    Order is significant: clip(s) first so tfcrop/rflag compute statistics on
    clipped data, then the manual drop-tier flag last. clip_thresholds is keyed
    by tuple ``(field, spw, corr)`` (from ``_robust_clip_thresholds``) or legacy
    ``'field|spw|corr'`` strings. Every call carries action='apply' and
    flagbackup=False (one shared flagmanager save is issued by the caller).
    Rendered to script text and executed from the same spec.
    """
    calls: list[dict] = []
    if clip_thresholds is not None:
        # One clip per (field, spw, corr) key, each with its own ceiling.
        # Legacy string keys are split from the right so '|' inside field names stays intact.
        parsed: list[tuple[tuple[str, str, str], float]] = []
        for key, val in clip_thresholds.items():
            if isinstance(key, tuple):
                if len(key) != 3:
                    raise ValueError(
                        f"clip_thresholds tuple key must be (field, spw, corr); got {key!r}."
                    )
                fname, spw_id, corr = str(key[0]), str(key[1]), str(key[2])
            else:
                parts = str(key).rsplit("|", 2)
                if len(parts) != 3:
                    raise ValueError(
                        f"clip_thresholds string key must be 'field|spw|corr'; got {key!r}."
                    )
                fname, spw_id, corr = parts
            if not _is_pos_finite_real(val):
                raise ValueError(
                    f"clip threshold for {(fname, spw_id, corr)!r} must be finite and > 0; "
                    f"got {val!r}."
                )
            parsed.append(((fname, spw_id, corr), float(val)))
        for (fname, spw_id, corr), ceiling in sorted(parsed, key=lambda item: item[0]):
            kw = {
                "mode": "clip",
                "field": fname,
                "spw": spw_id,
                "correlation": corr,
                "datacolumn": datacolumn,
                "clipminmax": [0.0, ceiling],
                "clipoutside": True,
            }
            if uvrange:
                kw["uvrange"] = uvrange
            calls.append(kw)
    elif clipmax is not None:
        if not _is_pos_finite_real(clipmax):
            raise ValueError(f"clipmax must be finite and > 0; got {clipmax!r}.")
        kw = {
            "mode": "clip",
            "field": field,
            "datacolumn": datacolumn,
            "clipminmax": [0.0, float(clipmax)],
            "clipoutside": True,
        }
        if uvrange:
            kw["uvrange"] = uvrange
        calls.append(kw)

    tfcrop = {
        "mode": "tfcrop",
        "field": field,
        "datacolumn": datacolumn,
        "timecutoff": timecutoff,
        "freqcutoff": freqcutoff,
    }
    if keep_spw:
        tfcrop["spw"] = keep_spw
    calls.append(tfcrop)

    rflag = {
        "mode": "rflag",
        "field": field,
        "datacolumn": datacolumn,
        "timedevscale": timedevscale,
        "freqdevscale": freqdevscale,
    }
    if keep_spw:
        rflag["spw"] = keep_spw
    calls.append(rflag)

    if drop_spw:
        calls.append({"mode": "manual", "field": field, "spw": drop_spw})

    return calls


def _render_call(kw: dict) -> str:
    """Render one flagdata call spec to a Python source snippet."""
    parts = ["    vis=ms_path"]
    for k, v in kw.items():
        parts.append(f"    {k}={v!r}")
    parts.append("    action='apply'")
    parts.append("    flagbackup=False")
    body = ",\n".join(parts)
    return f"flagdata(\n{body},\n)"


def _build_script(
    ms_str: str, flag_calls: list[dict], workdir: str = "", field_sel: str = ""
) -> str:
    from ms_inspect.util.stage_log import RECORD_STAGE_SNIPPET as record

    call_blocks = "\n\n".join(_render_call(kw) for kw in flag_calls)
    return f"""\
#!/usr/bin/env python
\"\"\"
Auto-generated by ms_postcal_flag (ms_modify).
Run with: python postcal_flag.py

Requires: CORRECTED populated on the selected fields (final applycal done).
Any clip below runs on the residual (CORRECTED - MODEL) of fields with a real
model only; thresholds are per field / SpW / parallel-hand correlation.

Direct flagdata(action='apply') passes rather than one mode='list' pass:
CASA 6.7.5 aborts list mode with KeyError 'nreport'. A single flagmanager
save captures the pre-flag state; flagbackup=False on each pass avoids
redundant per-call backups.
\"\"\"
from casatasks import flagdata, flagmanager

{record}
{NEXT_FLAG_VERSION_SNIPPET}
ms_path = {ms_str!r}

# One versioned backup of the pre-flag FLAG state.
_ver = _next_flag_version(ms_path, {_FLAG_VERSION!r})
flagmanager(vis=ms_path, mode="save", versionname=_ver)

{call_blocks}

# flagdata(action='apply') returns nothing useful, so completion is measured
# with a summary pass. It reports the flagged fraction the stage produced —
# a number, not a verdict — so a pass that flagged nothing is visible in the
# record instead of looking identical to one that worked.
_summary = flagdata(vis={ms_str!r}, mode="summary")
_flagged = (
    float(_summary["flagged"]) / float(_summary["total"]) if _summary.get("total") else None
)
_record_stage(
    {workdir!r},
    "postcal_flag",
    {ms_str!r},
    {{"flagged_fraction": _flagged, "field": {field_sel!r}}},
)
print("Post-calibration flagging complete.")
print("Use ms_flag_summary for the flag delta and ms_spw_amp_severity to re-measure.")
"""


def run(
    ms_path: str,
    workdir: str,
    field: str,
    keep_spw: str = "",
    drop_spw: str = "",
    datacolumn: str = "corrected",
    clip_sigma: float | None = None,
    clipmax: float | None = None,
    floor_spw: str = "",
    uvrange: str = "",
    timedevscale: float = 5.0,
    freqdevscale: float = 5.0,
    timecutoff: float = 4.0,
    freqcutoff: float = 4.0,
    execute: bool = False,
    debug: bool = False,
    debug_params: dict | None = None,
) -> dict:
    """
    Generate (and optionally execute) post-calibration RFI flagging.

    Args:
        ms_path:      Path to the MS (CORRECTED populated on the selected fields).
        workdir:      Existing directory for the generated scripts.
        field:        REQUIRED. The field(s) to flag — the phase calibrator and/or
                      science target whose CORRECTED column is valid after the final
                      applycal. An all-field pass over fields without valid CORRECTED
                      flags almost everything.
        keep_spw:     CASA SpW selection for the SpWs being KEPT — tfcrop + rflag run
                      on these to salvage localized RFI. Empty = all SpWs.
        drop_spw:     CASA SpW selection for the drop-tier SpWs — fully flagged via a
                      manual command so downstream imaging/calibration respects it.
                      Empty = drop nothing.
        datacolumn:   Column to flag on (default 'corrected'). Must be 'residual'
                      when any clip is requested.
        clip_sigma:   Residual clip: ceiling = clip_sigma * 1.4826*MAD(Re residual),
                      per field / kept SpW / parallel-hand correlation. Default None
                      (no clip). Requires datacolumn='residual' and a real MODEL on
                      every selected field; raises otherwise.
        clipmax:      Flat |residual| ceiling, used only when clip_sigma is None. Same
                      residual/model requirement.
        floor_spw:    Optional SpW selection of known-clean windows. If set, each
                      (field, corr) uses the median sigma over these SpWs as a thermal
                      floor for every kept SpW (robust when RFI fills most of a SpW).
        uvrange:      Optional CASA uvrange applied to the clip only (e.g. '>2klambda').
                      The robust clip is uv-blind; on an extended source scope it to
                      longer baselines so real short-spacing flux is not clipped.
        timedevscale: rflag time deviation threshold (default 5.0).
        freqdevscale: rflag frequency deviation threshold (default 5.0).
        timecutoff:   tfcrop time deviation threshold (default 4.0).
        freqcutoff:   tfcrop frequency deviation threshold (default 4.0).
        execute:      If False (default), write scripts and return.
                      If True, run flagdata(mode='list') in-process.

    Returns:
        Standard envelope. Always includes script_path.
    """
    field = normalize_field_sel(field)
    keep_spw = normalize_spw_sel(keep_spw)
    drop_spw = normalize_spw_sel(drop_spw)
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []

    if not field or not str(field).strip():
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(
            "field is required. Scope post-cal flagging to the phase calibrator and/or "
            "science target whose CORRECTED column is valid after the final applycal. "
            "An all-field pass over fields without valid CORRECTED flags almost everything.",
            ms_path=ms_path,
        )

    workdir_path = Path(workdir)
    if not workdir_path.exists():
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(
            f"workdir does not exist: {workdir}. Create it before calling this tool.",
            ms_path=ms_path,
        )

    script_path = str(next_script_path(workdir_path, "postcal_flag.py"))

    from ms_inspect.exceptions import ComputationError

    try:
        check_clip_policy(datacolumn, clip_sigma, clipmax)
    except ValueError as exc:
        raise ComputationError(str(exc), ms_path=ms_path) from None

    # Residual clip thresholds per field / SpW / parallel-hand correlation.
    # Takes precedence over the flat clipmax fallback.
    clip_thresholds: dict[tuple[str, int, str], float] | None = None
    clip_sigmas: dict[tuple[str, int, str], float | None] | None = None
    if clip_sigma is not None:
        keep_ids = _parse_spw_ids(keep_spw)
        if not keep_ids:
            raise ComputationError(
                "clip_sigma set but keep_spw is empty or not a plain SpW-id list; the "
                "residual clip is computed per kept SpW.",
                ms_path=ms_path,
            )
        floor_ids = _parse_spw_ids(normalize_spw_sel(floor_spw)) or None
        try:
            clip_thresholds, clip_sigmas, clip_warn = _robust_clip_thresholds(
                ms_str, field, keep_ids, clip_sigma, floor_ids
            )
        except ValueError as exc:
            raise ComputationError(str(exc), ms_path=ms_path) from None
        warnings.extend(clip_warn)
        casa_calls.append(
            f"residual clip: {clip_sigma} x 1.4826*MAD(Re(CORRECTED-MODEL)) per field/SpW/corr "
            f"over {field!r}" + (f", floor from SpWs {floor_ids}" if floor_ids else "")
        )
    elif clipmax is not None:
        # Flat residual clip: still needs real models on every selected field.
        # Pass None when keep_spw is empty or channel-scoped so all SpWs in
        # DATA_DESCRIPTION are checked instead of assuming SpW 0 exists.
        try:
            _robust_clip_thresholds(ms_str, field, _parse_spw_ids(keep_spw) or None, 1.0)
        except ValueError as exc:
            raise ComputationError(str(exc), ms_path=ms_path) from None

    flag_calls = _build_flag_calls(
        field,
        keep_spw,
        drop_spw,
        datacolumn,
        clipmax,
        clip_thresholds,
        uvrange,
        timedevscale,
        freqdevscale,
        timecutoff,
        freqcutoff,
    )

    script_content = _build_script(ms_str, flag_calls, workdir=str(workdir_path), field_sel=field)
    _debug = debug_mode.validate(debug, debug_params, DEBUG_TASKS)
    if _debug:
        warnings.append(debug_mode.note(_debug))
    write_script(script_path, script_content)
    debug_mode.inject_file(script_path, _debug)
    casa_calls.append(f"write_script → {script_path}")

    json_thresholds = (
        {f"{fn}|{spw}|{corr}": val for (fn, spw, corr), val in clip_thresholds.items()}
        if clip_thresholds is not None
        else None
    )
    json_sigmas = (
        {f"{fn}|{spw}|{corr}": val for (fn, spw, corr), val in clip_sigmas.items()}
        if clip_sigmas is not None
        else None
    )
    base_data: dict = {
        "script_path": fmt_field(script_path),
        "field": fmt_field(field),
        "keep_spw": keep_spw,
        "drop_spw": drop_spw,
        "datacolumn": datacolumn,
        "clip_sigma": clip_sigma,
        "clip_thresholds": json_thresholds,
        "clip_residual_sigma": json_sigmas,
        "floor_spw": floor_spw,
        "clipmax": clipmax,
        "uvrange": uvrange,
        "rflag_timedevscale": timedevscale,
        "rflag_freqdevscale": freqdevscale,
        "tfcrop_timecutoff": timecutoff,
        "tfcrop_freqcutoff": freqcutoff,
    }

    if not execute:
        warnings.append(
            f"Script written to {workdir}. Ensure the final applycal has populated "
            "CORRECTED on the selected fields. Then run postcal_flag.py "
            "externally and call ms_flag_summary to capture the delta."
        )
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=ms_path,
            data=base_data,
            warnings=warnings,
            casa_calls=casa_calls,
        )

    try:
        from casatasks import flagdata, flagmanager  # type: ignore[import]

        flagdata = debug_mode.wrap("flagdata", flagdata, _debug)
    except ImportError:
        from ms_inspect.exceptions import CASANotAvailableError

        raise CASANotAvailableError(
            "casatasks is not installed or cannot be imported.",
            ms_path=ms_path,
        ) from None

    try:
        # One versioned backup, then a direct action='apply' pass per command --
        # never mode='list' (CASA 6.7.5 aborts it with KeyError 'nreport').
        _ver = next_flag_version(ms_str, _FLAG_VERSION)
        casa_calls.append(f"flagmanager(mode='save', versionname={_ver!r})")
        flagmanager(vis=ms_str, mode="save", versionname=_ver)
        for kw in flag_calls:
            casa_calls.append(f"flagdata(mode={kw['mode']!r}, field={field!r}, action='apply')")
            flagdata(vis=ms_str, action="apply", flagbackup=False, **kw)
        summary = flagdata(vis=ms_str, mode="summary")
        flagged_frac = (
            float(summary["flagged"]) / float(summary["total"]) if summary.get("total") else None
        )
    except Exception as exc:
        raise ComputationError(
            f"post-cal flagging failed: {exc}",
            ms_path=ms_path,
        ) from exc

    from ms_inspect.util.stage_log import record_stage

    record_stage(
        str(workdir_path),
        "postcal_flag",
        ms_str,
        {"flagged_fraction": flagged_frac, "field": field},
    )
    base_data["flags_applied"] = fmt_field(True)
    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data=base_data,
        warnings=warnings,
        casa_calls=casa_calls,
    )
