"""
tools/corrected_stats.py — ms_corrected_stats

Per-field amplitude and phase statistics of a visibility data column
(CORRECTED_DATA by default) on the parallel-hand correlations over a chosen
channel range. The standard "is the calibration clean?" sanity check: after
applycal, a well-calibrated point-source calibrator should sit at its flux
density with low amplitude scatter and near-zero phase.

Measures only — returns numbers and flags, no verdicts. The skill compares the
returned amplitude against the expected flux density and the phase RMS against
its thresholds.

Reads in row chunks and samples uniformly above max_rows to bound memory.
Band-edge channels are excluded via chan_start/chan_end (the bandpass divides
out the edge roll-off and inflates noise there), so the caller passes the same
in-band range used for the gain/delay solves.
"""

from __future__ import annotations

import math

import numpy as np

from ms_inspect.util.casa_context import open_table, validate_ms_path
from ms_inspect.util.formatting import (
    CompletionFlag,
    normalize_field_sel,
    response_envelope,
)
from ms_inspect.util.formatting import field as fmt_field
from ms_inspect.util.selection import match_field_names, parallel_corr_by_ddid

TOOL_NAME = "ms_corrected_stats"

_DEFAULT_MAX_ROWS = 500_000
# CASA Stokes codes for parallel-hand correlations: RR, LL, XX, YY.
_PARALLEL_CODES = {5, 8, 9, 12}


def _parallel_indices(corr_codes: list[int]) -> list[int]:
    """Return the correlation-axis indices that are parallel-hand (RR/LL/XX/YY)."""
    idx = [i for i, c in enumerate(corr_codes) if int(c) in _PARALLEL_CODES]
    # Fall back to all correlations if none matched (unknown basis).
    return idx if idx else list(range(len(corr_codes)))


def _collect_channel_averaged_vis(
    data: np.ndarray,
    flag: np.ndarray,
    par_idx: list[int],
    chan_start: int | None,
    chan_end: int | None,
    flag_row: np.ndarray | None = None,
) -> np.ndarray:
    """Vector-average parallel-hand unflagged visibilities across [chan_start:chan_end]."""
    cs = 0 if chan_start is None else max(0, chan_start)
    ce = data.shape[1] if chan_end is None else min(data.shape[1], chan_end)
    if cs >= ce or not par_idx:
        return np.empty(0, dtype=complex)
    d = data[par_idx, cs:ce, :]
    good = ~np.asarray(flag[par_idx, cs:ce, :], dtype=bool)
    if flag_row is not None:
        frow = np.asarray(flag_row, dtype=bool)
        if frow.ndim != 1 or frow.shape[0] != d.shape[2]:
            raise ValueError(f"flag_row must be 1D of length {d.shape[2]}, got shape {frow.shape}")
        good = good & (~frow[np.newaxis, np.newaxis, :])
    cnt = good.sum(axis=1)  # [n_par, n_rows]
    dsum = np.where(good, d, 0).sum(axis=1)
    vavg = np.divide(dsum, cnt, out=np.full(dsum.shape, np.nan, dtype=complex), where=cnt > 0)
    vis = vavg.ravel()
    valid = np.isfinite(vis.real) & np.isfinite(vis.imag) & (np.abs(vis) > 0)
    return vis[valid]


def _stats_from_vis(vis: np.ndarray) -> dict:
    n_samples = int(vis.size)
    if n_samples == 0:
        return {
            "n_samples": 0,
            "amp_median": None,
            "amp_robust_std": None,
            "amp_p95": None,
            "phase_rms_deg": None,
        }
    amp = np.abs(vis)
    phase = np.angle(vis) * (180.0 / math.pi)
    median = float(np.median(amp))
    mad = float(np.median(np.abs(amp - median)))
    return {
        "n_samples": n_samples,
        "amp_median": round(median, 6),
        "amp_robust_std": round(1.4826 * mad, 6),
        "amp_p95": round(float(np.percentile(amp, 95)), 6),
        "phase_rms_deg": round(float(np.sqrt(np.mean(phase**2))), 3),
    }


def _field_stats(
    data: np.ndarray,
    flag: np.ndarray,
    par_idx: list[int],
    chan_start: int | None,
    chan_end: int | None,
    flag_row: np.ndarray | None = None,
) -> dict:
    """
    Compute amplitude/phase stats for one field's visibility block.

    Args:
        data: complex array [n_corr, n_chan, n_rows].
        flag: bool array, same shape (True = flagged).
        par_idx: parallel-hand correlation indices.
        chan_start, chan_end: inclusive/exclusive channel slice bounds
            (Python slice semantics); None means open-ended.
        flag_row: optional 1D bool array [n_rows] (True = entire row flagged).

    The visibilities are vector-averaged over the channel range per
    (correlation, row) BEFORE computing statistics. This is essential: a single
    narrow channel on a faint calibrator has SNR ~ 1, so raw per-visibility
    amplitude is Rician-biased high and phase is near-random. Averaging the
    in-band channels boosts SNR by ~sqrt(n_chan) so the amplitude approaches the
    true flux density and the phase scatter reflects calibration, not noise.

    Returns a dict of plain Python floats/ints (no field() wrappers).
    """
    return _stats_from_vis(
        _collect_channel_averaged_vis(data, flag, par_idx, chan_start, chan_end, flag_row=flag_row)
    )


def _corr_codes(ms_str: str) -> list[int]:
    """Read CORR_TYPE for the first polarization setup (legacy helper)."""
    from pathlib import Path

    with open_table(str(Path(ms_str) / "POLARIZATION")) as tb:
        return [int(x) for x in tb.getcell("CORR_TYPE", 0)]


def _field_id_map(ms_str: str) -> dict[int, str]:
    from pathlib import Path

    with open_table(str(Path(ms_str) / "FIELD")) as tb:
        names = [str(n) for n in tb.getcol("NAME")] if int(tb.nrows()) > 0 else []
    return {i: n for i, n in enumerate(names)}


def _resolve_field_tokens(names: list[str], field_sel: str) -> tuple[list[int], list[str], bool]:
    """Resolve a CASA field selection into (target_ids, not_found, explicit).

    Supports comma-separated exact names, integer FIELD_IDs ('0'), ID ranges
    ('0~2'), and shell wildcards ('SRC_*') via match_field_names, falling back
    to exact name matching for fields whose literal NAME is numeric or contains
    glob metacharacters. Unmatched tokens are collected in `not_found` rather
    than raising so callers receive partial results and structured warnings.
    """
    tokens = [tok.strip() for tok in field_sel.split(",") if tok.strip()]
    if not tokens:
        return list(range(len(names))), [], False

    matched: set[int] = set()
    not_found: set[str] = set()
    for tok in tokens:
        try:
            matched.update(match_field_names(names, tok))
        except ValueError:
            exact = [i for i, nm in enumerate(names) if nm == tok]
            if exact:
                matched.update(exact)
            else:
                not_found.add(tok)
    return sorted(matched), sorted(not_found), True


def run(
    ms_path: str,
    field: str = "",
    chan_start: int | None = None,
    chan_end: int | None = None,
    datacolumn: str = "CORRECTED_DATA",
    max_rows: int = _DEFAULT_MAX_ROWS,
) -> dict:
    """
    Per-field parallel-hand amplitude/phase stats of a data column.

    Args:
        ms_path:    Path to the MS (with the requested data column populated).
        field:      CASA field-name selection (comma-separated) or '' for all.
        chan_start: First channel to include (default 0). Use to drop band edges.
        chan_end:   One past the last channel (default n_chan).
        datacolumn: 'CORRECTED_DATA' (default), 'DATA', or 'MODEL_DATA'.
        max_rows:   Per-field row cap; rows are uniformly sampled above this.

    Returns:
        Standard envelope with per_field amplitude median / robust std / p95 and
        phase RMS over the parallel-hand correlations and chosen channel range.
    """
    field = normalize_field_sel(field)
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []

    name_map = _field_id_map(ms_str)
    casa_calls.append("tb.open(FIELD) → NAME")
    field_names = [name_map[i] for i in range(len(name_map))]
    target_ids, not_found, explicit = _resolve_field_tokens(field_names, field)
    if not_found:
        available = ", ".join(sorted(set(name_map.values()))) or "none"
        warnings.append(
            f"Not in the FIELD table, not measured: {', '.join(not_found)} (fields: {available})."
        )
    if not target_ids:
        empty_table_unselected = not name_map and not explicit
        pf_note = (
            "FIELD table is empty."
            if empty_table_unselected
            else f"No fields matched selection '{field}'."
        )
        fnm_note = "FIELD table is empty" if empty_table_unselected else "not in the FIELD table"
        if empty_table_unselected:
            warnings.append("FIELD table is empty; no fields measured.")
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=ms_path,
            data={
                "per_field": fmt_field([], flag="UNAVAILABLE", note=pf_note),
                "fields_not_measured": fmt_field(not_found, flag="UNAVAILABLE", note=fnm_note),
                "datacolumn": datacolumn,
                "chan_start": chan_start,
                "chan_end": chan_end,
            },
            warnings=warnings,
            casa_calls=casa_calls,
        )

    corr_by_dd = parallel_corr_by_ddid(ms_str)
    par_idx_by_dd = [[idx for idx, _ in pairs] for pairs in corr_by_dd]
    casa_calls.append(
        f"tb.open(POLARIZATION, DATA_DESCRIPTION) -> parallel idx per DDID={par_idx_by_dd}"
    )

    per_field: list[dict] = []
    measured_names: set[str] = set()
    no_rows_raw: list[str] = []
    par_idx = par_idx_by_dd[0] if par_idx_by_dd else []
    with open_table(ms_str) as tb:
        col_names = set(tb.colnames())
        if datacolumn not in col_names:
            from ms_inspect.exceptions import ComputationError

            raise ComputationError(
                f"{datacolumn} column not present in {ms_path}.",
                ms_path=ms_path,
            )
        has_flag_row = "FLAG_ROW" in col_names
        cols_read = f"{datacolumn}, FLAG, FLAG_ROW" if has_flag_row else f"{datacolumn}, FLAG"
        for fid in target_ids:
            sub = tb.query(f"FIELD_ID == {fid}")
            try:
                n_rows = int(sub.nrows())
                dd_ids = sorted({int(x) for x in sub.getcol("DATA_DESC_ID")}) if n_rows else []
            finally:
                sub.close()
            if n_rows == 0:
                no_rows_raw.append(name_map[fid])
                continue
            step = max(1, -(-n_rows // max_rows))
            if step > 1:
                warnings.append(f"Field {name_map[fid]}: {n_rows} rows sampled every {step}th.")
            # Query per DATA_DESC_ID so mixed-correlation (e.g. [RR,LL] setup +
            # [RR,RL,LR,LL] science) and mixed-channel SPWs never crash getcol or
            # mis-index cross-hands as parallel hands.
            vis_parts: list[np.ndarray] = []
            for dd in dd_ids:
                par_idx = (
                    par_idx_by_dd[dd] if dd < len(par_idx_by_dd) and par_idx_by_dd[dd] else [0]
                )
                dsub = tb.query(f"FIELD_ID == {fid} && DATA_DESC_ID == {dd}")
                try:
                    if int(dsub.nrows()) == 0:
                        continue
                    data = dsub.getcol(datacolumn, rowincr=step)
                    flag = dsub.getcol("FLAG", rowincr=step)
                    flag_row = dsub.getcol("FLAG_ROW", rowincr=step) if has_flag_row else None
                finally:
                    dsub.close()
                vis_parts.append(
                    _collect_channel_averaged_vis(
                        data, flag, par_idx, chan_start, chan_end, flag_row=flag_row
                    )
                )
            pooled = np.concatenate(vis_parts) if vis_parts else np.empty(0, dtype=complex)
            stats = _stats_from_vis(pooled)
            casa_calls.append(
                f"tb.query(FIELD_ID=={fid} && DATA_DESC_ID in {dd_ids}) -> "
                f"{cols_read} (rowincr={step})"
            )
            flagged = stats["amp_median"] is None
            val_flag: CompletionFlag = "UNAVAILABLE" if flagged else "COMPLETE"
            measured_names.add(name_map[fid])
            per_field.append(
                {
                    "field_id": fid,
                    "field_name": name_map[fid],
                    "n_samples": fmt_field(stats["n_samples"]),
                    "amp_median": fmt_field(
                        stats["amp_median"],
                        flag=val_flag,
                        note="all data flagged" if flagged else None,
                    ),
                    "amp_robust_std": fmt_field(stats["amp_robust_std"], flag=val_flag),
                    "amp_p95": fmt_field(stats["amp_p95"], flag=val_flag),
                    "phase_rms_deg": fmt_field(stats["phase_rms_deg"], flag=val_flag),
                }
            )

    # Deduplicate 0-row field names and exclude any name measured via another FIELD_ID.
    unmeasured_no_rows = list(dict.fromkeys(nm for nm in no_rows_raw if nm not in measured_names))

    data_out: dict = {
        "datacolumn": datacolumn,
        "chan_start": chan_start,
        "chan_end": chan_end,
        "parallel_corr_indices": par_idx,
        "averaging": "vector-averaged over the channel range per (corr, row) before stats",
        "per_field": per_field,
    }
    if not per_field:
        data_out["per_field"] = fmt_field(
            [],
            flag="UNAVAILABLE",
            note="selected fields have no rows" if explicit else "no fields in the MS have rows",
        )

    if explicit or not per_field:
        reported_no_rows = unmeasured_no_rows
    else:
        reported_no_rows = []
        if unmeasured_no_rows:
            # Unused setup FIELD rows under field="" should not downgrade completeness.
            data_out["empty_fields"] = unmeasured_no_rows

    if reported_no_rows:
        warnings.append(f"No rows for field(s): {', '.join(reported_no_rows)}.")
    if not_found or reported_no_rows:
        missing = list(dict.fromkeys(not_found + reported_no_rows))
        fnm_flag: CompletionFlag = "UNAVAILABLE" if not per_field else "PARTIAL"
        if not_found and reported_no_rows:
            fnm_note = "not in the FIELD table, or no rows"
        elif not_found:
            fnm_note = "not in the FIELD table"
        else:
            fnm_note = "no rows"
        data_out["fields_not_measured"] = fmt_field(missing, flag=fnm_flag, note=fnm_note)
    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data=data_out,
        warnings=warnings,
        casa_calls=casa_calls,
    )
