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
from numbers import Integral
from pathlib import Path

import numpy as np

from ms_inspect.exceptions import ComputationError
from ms_inspect.util.casa_context import open_table, validate_ms_path
from ms_inspect.util.formatting import (
    CompletionFlag,
    normalize_field_sel,
    normalize_spw_sel,
    response_envelope,
)
from ms_inspect.util.formatting import field as fmt_field
from ms_inspect.util.selection import (
    format_spw_ranges,
    match_field_names,
    parallel_corr_by_ddid,
    parse_spw_channel_masks,
    parse_spw_ids_unbounded,
    parse_spw_selection,
)

TOOL_NAME = "ms_corrected_stats"

_DEFAULT_MAX_ROWS = 500_000
_DATA_DESC_CHUNK_ROWS = 200_000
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
    chan_mask: np.ndarray | None = None,
) -> np.ndarray:
    """Vector-average parallel-hand unflagged visibilities across selected channels."""
    if not par_idx:
        return np.empty(0, dtype=complex)
    if chan_mask is not None:
        if chan_start is not None or chan_end is not None:
            raise ValueError("Cannot pass both chan_mask and chan_start/chan_end.")
        mask = np.asarray(chan_mask)
        if mask.ndim != 1 or mask.dtype != np.bool_ or mask.shape[0] != data.shape[1]:
            raise ValueError(
                f"chan_mask must be a 1D bool array of length {data.shape[1]}, "
                f"got shape {mask.shape} with dtype {mask.dtype}"
            )
        if not np.any(mask):
            return np.empty(0, dtype=complex)
        # Slice correlation axis first so NumPy does not broadcast par_idx against mask.
        d = data[par_idx, :, :][:, mask, :]
        good = ~np.asarray(flag[par_idx, :, :][:, mask, :], dtype=bool)
    else:
        cs = 0 if chan_start is None else max(0, chan_start)
        ce = data.shape[1] if chan_end is None else min(data.shape[1], chan_end)
        if cs >= ce:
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
    with open_table(str(Path(ms_str) / "FIELD")) as tb:
        names = [str(n) for n in tb.getcol("NAME")] if int(tb.nrows()) > 0 else []
    return {i: n for i, n in enumerate(names)}


def _read_ddid_to_spw(ms_str: str) -> list[int] | None:
    """Read DATA_DESCRIPTION.SPECTRAL_WINDOW_ID, returning None if unreadable."""
    try:
        with open_table(str(Path(ms_str) / "DATA_DESCRIPTION")) as tb:
            nrows = tb.nrows()
            if isinstance(nrows, Integral) and not isinstance(nrows, bool) and int(nrows) == 0:
                return []
            raw = tb.getcol("SPECTRAL_WINDOW_ID")
    except Exception:
        return None
    if isinstance(raw, np.ndarray):
        if raw.ndim != 1 or (raw.size > 0 and not np.issubdtype(raw.dtype, np.integer)):
            return None
        return [int(x) for x in raw]
    if isinstance(raw, (list, tuple)):
        out: list[int] = []
        for item in raw:
            if isinstance(item, bool) or not isinstance(item, Integral):
                return None
            out.append(int(item))
        return out
    return None


def _read_spw_n_chan(ms_str: str) -> dict[int, int] | None:
    """Read per-SpW channel counts from SPECTRAL_WINDOW (NUM_CHAN or CHAN_FREQ)."""
    try:
        with open_table(str(Path(ms_str) / "SPECTRAL_WINDOW")) as tb:
            nrows = tb.nrows()
            has_int_nrows = isinstance(nrows, Integral) and not isinstance(nrows, bool)
            if has_int_nrows and int(nrows) == 0:
                return {}
            try:
                raw_nc = tb.getcol("NUM_CHAN")
            except Exception:
                raw_nc = None
            if isinstance(raw_nc, np.ndarray):
                if raw_nc.ndim == 1 and (
                    raw_nc.size == 0 or np.issubdtype(raw_nc.dtype, np.integer)
                ):
                    return {i: int(n) for i, n in enumerate(raw_nc)}
            elif isinstance(raw_nc, (list, tuple)) and all(
                isinstance(x, Integral) and not isinstance(x, bool) for x in raw_nc
            ):
                return {i: int(n) for i, n in enumerate(raw_nc)}
            if not has_int_nrows or int(nrows) < 0:
                return None
            out: dict[int, int] = {}
            for sid in range(int(nrows)):
                cf = np.asarray(tb.getcell("CHAN_FREQ", sid))
                if cf.ndim != 1:
                    return None
                out[sid] = int(cf.size)
            return out
    except Exception:
        return None


def _read_active_ddids_from_tb(
    tb: object,
    expected_n_dd: int | None = None,
) -> set[int] | None:
    """Return unique DATA_DESC_IDs in MAIN via bounded chunked reads.

    Returns set() when MAIN genuinely has 0 rows, or None when MAIN nrows or
    DATA_DESC_ID cannot be read as integers (e.g. query-only mock table).
    """
    try:
        nrows = tb.nrows()  # type: ignore[attr-defined]
    except Exception:
        return None
    if not isinstance(nrows, Integral) or isinstance(nrows, bool) or int(nrows) < 0:
        return None
    total_rows = int(nrows)
    if total_rows == 0:
        return set()
    valid_dds = (
        set(range(expected_n_dd)) if expected_n_dd is not None and expected_n_dd > 0 else None
    )
    active: set[int] = set()
    try:
        for start in range(0, total_rows, _DATA_DESC_CHUNK_ROWS):
            n = min(_DATA_DESC_CHUNK_ROWS, total_rows - start)
            col = tb.getcol("DATA_DESC_ID", startrow=start, nrow=n)  # type: ignore[attr-defined]
            arr = np.asarray(col)
            if arr.ndim != 1 or arr.size == 0 or not np.issubdtype(arr.dtype, np.integer):
                return None
            active.update(int(x) for x in np.unique(arr))
            if valid_dds is not None and valid_dds <= active:
                break
    except Exception:
        return None
    return active


def _probe_active_ddids(ms_str: str, expected_n_dd: int | None = None) -> set[int] | None:
    """Open MAIN briefly to discover active DATA_DESC_IDs, or return None."""
    try:
        with open_table(ms_str) as tb:
            return _read_active_ddids_from_tb(tb, expected_n_dd=expected_n_dd)
    except Exception:
        return None


def _resolve_channel_masks(
    spw: str,
    n_chan_by_spw: dict[int, int],
    active_spw_ids: set[int] | None,
) -> tuple[dict[int, np.ndarray], bool]:
    """Resolve a channel-scoped spw selection into OR-merged per-SpW boolean masks.

    Wildcard '*' tokens expand over active_spw_ids when known and non-empty so
    0-row ghost SpWs from mstransform(reindex=False) with different channel
    counts do not cause false out-of-range failures. Explicit SpW tokens always
    validate against full n_chan_by_spw.
    """
    tokens = [raw.strip() for raw in spw.split(",")]
    if any(not tok for tok in tokens):
        return parse_spw_channel_masks(spw, n_chan_by_spw), False

    has_wildcard = any(tok.partition(":")[0].strip() == "*" for tok in tokens)
    if not has_wildcard:
        return parse_spw_channel_masks(spw, n_chan_by_spw), False

    wildcard_n_chan = (
        {sid: n_chan_by_spw[sid] for sid in sorted(active_spw_ids) if sid in n_chan_by_spw}
        if active_spw_ids
        else n_chan_by_spw
    )
    merged: dict[int, np.ndarray] = {}
    for tok in tokens:
        target_map = wildcard_n_chan if tok.partition(":")[0].strip() == "*" else n_chan_by_spw
        tok_masks = parse_spw_channel_masks(tok, target_map)
        for sid, mask in tok_masks.items():
            if sid in merged:
                merged[sid] = merged[sid] | mask
            else:
                merged[sid] = mask.copy()
    return {sid: merged[sid] for sid in sorted(merged)}, True


def _resolve_spw_inputs(
    spw: str,
    n_chan_by_spw: dict[int, int],
    active_spw_ids: set[int] | None,
    ms_path: str,
) -> tuple[set[int], dict[int, np.ndarray] | None, bool]:
    """Parse non-empty spw into (selected_spws, chan_masks_or_None, is_wildcard)."""
    try:
        if ":" in spw:
            chan_masks, is_wildcard = _resolve_channel_masks(spw, n_chan_by_spw, active_spw_ids)
            return set(chan_masks), chan_masks, is_wildcard
        unbounded = parse_spw_ids_unbounded(spw, channels="reject")
        parsed = parse_spw_selection(spw, len(n_chan_by_spw), channels="reject", strict_bounds=True)
        return set(parsed), None, (unbounded is None)
    except ValueError as exc:
        raise ComputationError(str(exc), ms_path=ms_path) from exc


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
    spw: str = "",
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
        spw:        CASA SpW or per-SpW inclusive ':c0~c1' channel selection
                    ('' = all). Cannot combine ':' with chan_start/chan_end.

    Returns:
        Standard envelope with per_field amplitude median / robust std / p95 and
        phase RMS over the parallel-hand correlations and chosen channel range.
    """
    field = normalize_field_sel(field)
    spw = normalize_spw_sel(spw).strip()
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []

    if ":" in spw and (chan_start is not None or chan_end is not None):
        raise ComputationError(
            f"Cannot combine per-SpW channel selection in spw={spw!r} with "
            f"chan_start={chan_start!r}/chan_end={chan_end!r}. Use either "
            "per-SpW CASA inclusive channel ranges in spw (e.g. spw='0:5~58,1:3~28' "
            "with chan_start=None, chan_end=None) OR a whole-SpW selection with global "
            "chan_start/chan_end (e.g. spw='0~1', chan_start=5, chan_end=59).",
            ms_path=ms_path,
        )

    dd_to_spw: list[int] | None = None
    n_chan_by_spw: dict[int, int] | None = None
    if spw:
        dd_to_spw = _read_ddid_to_spw(ms_str)
        if dd_to_spw is None:
            raise ComputationError(
                "Cannot apply spw selection: DATA_DESCRIPTION subtable is missing or unreadable.",
                ms_path=ms_path,
            )
        casa_calls.append("tb.open(DATA_DESCRIPTION) -> SPECTRAL_WINDOW_ID")
        n_chan_by_spw = _read_spw_n_chan(ms_str)
        if n_chan_by_spw is None:
            raise ComputationError(
                "Cannot apply spw selection: SPECTRAL_WINDOW subtable is missing or unreadable.",
                ms_path=ms_path,
            )
        casa_calls.append("tb.open(SPECTRAL_WINDOW) -> NUM_CHAN")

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
        if spw:
            assert dd_to_spw is not None and n_chan_by_spw is not None
            early_active_spws: set[int] | None = None
            if "*" in spw:
                early_active_ddids = _probe_active_ddids(ms_str, expected_n_dd=len(dd_to_spw))
                if early_active_ddids is not None:
                    early_active_spws = {
                        dd_to_spw[d] for d in early_active_ddids if d < len(dd_to_spw)
                    }
            _resolve_spw_inputs(spw, n_chan_by_spw, early_active_spws, ms_path)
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
                "spw": spw,
                "spws_measured": [],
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

    if dd_to_spw is None:
        dd_to_spw = _read_ddid_to_spw(ms_str)
        if dd_to_spw is None:
            dd_to_spw = list(range(len(par_idx_by_dd)))

    per_field: list[dict] = []
    measured_names: set[str] = set()
    no_rows_raw: list[str] = []
    measured_ddids: set[int] = set()
    measured_spws: set[int] = set()
    warned_cross_ddids: set[int] = set()

    selected_spws: set[int] | None = None
    chan_masks: dict[int, np.ndarray] | None = None
    is_wildcard = False
    matching_ddids: list[int] | None = None
    active_ddids: set[int] | None = None

    with open_table(ms_str) as tb:
        col_names = set(tb.colnames())
        if datacolumn not in col_names:
            raise ComputationError(
                f"{datacolumn} column not present in {ms_path}.",
                ms_path=ms_path,
            )
        has_flag_row = "FLAG_ROW" in col_names
        cols_read = f"{datacolumn}, FLAG, FLAG_ROW" if has_flag_row else f"{datacolumn}, FLAG"

        if spw:
            assert n_chan_by_spw is not None
            active_ddids = _read_active_ddids_from_tb(tb, expected_n_dd=len(dd_to_spw))
            active_ms_spws_set: set[int] | None = (
                {dd_to_spw[d] for d in active_ddids if d < len(dd_to_spw)}
                if active_ddids is not None
                else None
            )
            selected_spws, chan_masks, is_wildcard = _resolve_spw_inputs(
                spw, n_chan_by_spw, active_ms_spws_set, ms_path
            )
            candidate_ddids = [dd for dd, sid in enumerate(dd_to_spw) if sid in selected_spws]
            if not candidate_ddids:
                if active_ms_spws_set is not None:
                    avail_desc = (
                        f"active MS SpWs: {format_spw_ranges(active_ms_spws_set) or 'none'}"
                    )
                else:
                    avail_desc = f"DATA_DESCRIPTION SpWs: {format_spw_ranges(dd_to_spw) or 'none'}"
                raise ComputationError(
                    f"SpW selection {spw!r} matched no DATA_DESCRIPTION rows ({avail_desc}).",
                    ms_path=ms_path,
                )

            usable_ddids: list[int] = []
            cross_only_ddids: list[int] = []
            for dd in candidate_ddids:
                if dd < len(par_idx_by_dd) and par_idx_by_dd[dd]:
                    usable_ddids.append(dd)
                else:
                    cross_only_ddids.append(dd)
                    if (
                        not is_wildcard or active_ddids is None or dd in active_ddids
                    ) and dd not in warned_cross_ddids:
                        warned_cross_ddids.add(dd)
                        warnings.append(
                            f"DATA_DESC_ID {dd} (SpW {dd_to_spw[dd]}) has no parallel-hand "
                            "correlation; skipped."
                        )

            if not usable_ddids:
                raise ComputationError(
                    f"SpW selection {spw!r} matched only cross-hand-only DATA_DESCRIPTION "
                    f"row(s) {cross_only_ddids} with no parallel-hand correlations.",
                    ms_path=ms_path,
                )

            if active_ddids is not None:
                matching_ddids = [dd for dd in usable_ddids if dd in active_ddids]
                if not matching_ddids:
                    active_label = format_spw_ranges(active_ms_spws_set or set()) or "none"
                    raise ComputationError(
                        f"SpW selection {spw!r} matched no active rows in the MS "
                        f"(active MS SpWs: {active_label}).",
                        ms_path=ms_path,
                    )
                if not is_wildcard:
                    active_selected_spws = {dd_to_spw[dd] for dd in matching_ddids}
                    inactive_selected_spws = sorted(
                        sid
                        for sid in selected_spws
                        if not any(
                            dd in active_ddids for dd in candidate_ddids if dd_to_spw[dd] == sid
                        )
                    )
                    if inactive_selected_spws:
                        warnings.append(
                            f"Selected SpW(s) {format_spw_ranges(inactive_selected_spws)} have no "
                            "rows in the MS (inactive/reindex=False); measuring active SpW(s) "
                            f"{format_spw_ranges(active_selected_spws)} only."
                        )
            else:
                matching_ddids = usable_ddids

        matching_ddid_set = set(matching_ddids) if matching_ddids is not None else None
        dd_taql = ",".join(str(d) for d in matching_ddids) if matching_ddids is not None else ""

        for fid in target_ids:
            if matching_ddids is not None:
                assert matching_ddid_set is not None
                sub = tb.query(f"FIELD_ID == {fid} && DATA_DESC_ID IN [{dd_taql}]")
                try:
                    n_rows = int(sub.nrows())
                    dd_ids = (
                        sorted({int(x) for x in sub.getcol("DATA_DESC_ID")} & matching_ddid_set)
                        if n_rows
                        else []
                    )
                finally:
                    sub.close()
                if n_rows == 0 or not dd_ids:
                    no_rows_raw.append(name_map[fid])
                    continue
            else:
                sub = tb.query(f"FIELD_ID == {fid}")
                try:
                    n_rows = int(sub.nrows())
                    dd_ids = sorted({int(x) for x in sub.getcol("DATA_DESC_ID")}) if n_rows else []
                finally:
                    sub.close()
                if n_rows == 0:
                    no_rows_raw.append(name_map[fid])
                    continue
                skipped_here = [
                    dd for dd in dd_ids if dd >= len(par_idx_by_dd) or not par_idx_by_dd[dd]
                ]
                if skipped_here:
                    for dd in skipped_here:
                        if dd not in warned_cross_ddids:
                            warned_cross_ddids.add(dd)
                            spw_label = dd_to_spw[dd] if dd < len(dd_to_spw) else dd
                            warnings.append(
                                f"DATA_DESC_ID {dd} (SpW {spw_label}) has no parallel-hand "
                                "correlation; skipped."
                            )
                    usable_field_dds = [
                        dd for dd in dd_ids if dd < len(par_idx_by_dd) and par_idx_by_dd[dd]
                    ]
                    if not usable_field_dds:
                        measured_names.add(name_map[fid])
                        per_field.append(
                            {
                                "field_id": fid,
                                "field_name": name_map[fid],
                                "n_samples": fmt_field(0),
                                "amp_median": fmt_field(
                                    None,
                                    flag="UNAVAILABLE",
                                    note="no parallel-hand correlations",
                                ),
                                "amp_robust_std": fmt_field(None, flag="UNAVAILABLE"),
                                "amp_p95": fmt_field(None, flag="UNAVAILABLE"),
                                "phase_rms_deg": fmt_field(None, flag="UNAVAILABLE"),
                            }
                        )
                        continue
                    dd_ids = usable_field_dds
                    usable_taql = ",".join(str(d) for d in dd_ids)
                    rsub = tb.query(f"FIELD_ID == {fid} && DATA_DESC_ID IN [{usable_taql}]")
                    try:
                        n_rows = int(rsub.nrows())
                    finally:
                        rsub.close()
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
            field_had_rows = False
            for dd in dd_ids:
                dd_par_idx = par_idx_by_dd[dd]
                dsub = tb.query(f"FIELD_ID == {fid} && DATA_DESC_ID == {dd}")
                try:
                    if int(dsub.nrows()) == 0:
                        continue
                    data = dsub.getcol(datacolumn, rowincr=step)
                    flag = dsub.getcol("FLAG", rowincr=step)
                    flag_row = dsub.getcol("FLAG_ROW", rowincr=step) if has_flag_row else None
                finally:
                    dsub.close()
                field_had_rows = True
                measured_ddids.add(dd)
                dd_spw_id = dd_to_spw[dd] if dd < len(dd_to_spw) else dd
                measured_spws.add(dd_spw_id)
                dd_chan_mask = chan_masks[dd_spw_id] if chan_masks is not None else None
                try:
                    vis_parts.append(
                        _collect_channel_averaged_vis(
                            data,
                            flag,
                            dd_par_idx,
                            chan_start,
                            chan_end,
                            flag_row=flag_row,
                            chan_mask=dd_chan_mask,
                        )
                    )
                except ValueError as exc:
                    raise ComputationError(str(exc), ms_path=ms_path) from exc
            if not field_had_rows:
                no_rows_raw.append(name_map[fid])
                continue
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

    if spw and active_ddids is None and not is_wildcard and selected_spws and measured_spws:
        unseen_spws = sorted(selected_spws - measured_spws)
        if unseen_spws:
            warnings.append(
                f"Selected SpW(s) {format_spw_ranges(unseen_spws)} had no rows for the queried "
                f"field(s); measured SpW(s) {format_spw_ranges(measured_spws)}."
            )

    # Deduplicate 0-row field names and exclude any name measured via another FIELD_ID.
    unmeasured_no_rows = list(dict.fromkeys(nm for nm in no_rows_raw if nm not in measured_names))

    source_ddids = sorted(measured_ddids)
    if not source_ddids:
        source_ddids = (
            list(matching_ddids)
            if matching_ddids is not None
            else [dd for dd, idxs in enumerate(par_idx_by_dd) if idxs]
        )
    layouts = {
        tuple(par_idx_by_dd[dd])
        for dd in source_ddids
        if dd < len(par_idx_by_dd) and par_idx_by_dd[dd]
    }
    parallel_corr_indices: list[int] | None
    parallel_corr_indices_by_ddid: dict[int, list[int]] | None = None
    if len(layouts) == 1:
        parallel_corr_indices = list(next(iter(layouts)))
    elif len(layouts) > 1:
        parallel_corr_indices = None
        parallel_corr_indices_by_ddid = {
            dd: par_idx_by_dd[dd]
            for dd in source_ddids
            if dd < len(par_idx_by_dd) and par_idx_by_dd[dd]
        }
    else:
        parallel_corr_indices = []

    averaging_desc = (
        "vector-averaged over the selected per-SpW channel mask(s) per (corr, row) before stats"
        if chan_masks is not None
        else "vector-averaged over the channel range per (corr, row) before stats"
    )
    data_out: dict = {
        "datacolumn": datacolumn,
        "spw": spw,
        "spws_measured": sorted(measured_spws),
        "chan_start": chan_start,
        "chan_end": chan_end,
        "parallel_corr_indices": parallel_corr_indices,
        "averaging": averaging_desc,
        "per_field": per_field,
    }
    if parallel_corr_indices_by_ddid is not None:
        data_out["parallel_corr_indices_by_ddid"] = parallel_corr_indices_by_ddid
    if not per_field:
        if spw:
            pf_empty_note = (
                f"selected fields have no rows in spw='{spw}'"
                if explicit
                else f"no fields in the MS have rows in spw='{spw}'"
            )
        else:
            pf_empty_note = (
                "selected fields have no rows" if explicit else "no fields in the MS have rows"
            )
        data_out["per_field"] = fmt_field([], flag="UNAVAILABLE", note=pf_empty_note)

    if explicit or not per_field:
        reported_no_rows = unmeasured_no_rows
    else:
        reported_no_rows = []
        if unmeasured_no_rows:
            # Unused setup FIELD rows under field="" should not downgrade completeness.
            data_out["empty_fields"] = unmeasured_no_rows

    if reported_no_rows:
        if spw:
            warnings.append(f"No rows in spw='{spw}' for field(s): {', '.join(reported_no_rows)}.")
        else:
            warnings.append(f"No rows for field(s): {', '.join(reported_no_rows)}.")
    if not_found or reported_no_rows:
        missing = list(dict.fromkeys(not_found + reported_no_rows))
        fnm_flag: CompletionFlag = "UNAVAILABLE" if not per_field else "PARTIAL"
        no_rows_label = "no rows in selected spw" if spw else "no rows"
        if not_found and reported_no_rows:
            fnm_note = f"not in the FIELD table, or {no_rows_label}"
        elif not_found:
            fnm_note = "not in the FIELD table"
        else:
            fnm_note = no_rows_label
        data_out["fields_not_measured"] = fmt_field(missing, flag=fnm_flag, note=fnm_note)
    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data=data_out,
        warnings=warnings,
        casa_calls=casa_calls,
    )
