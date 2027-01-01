"""
tools/vis_amp_time_stats.py -- ms_vis_amp_time_stats

Compact per-integration visibility amplitude statistics across time on the
parallel-hand correlations (RR/LL or XX/YY). Replaces a 1.39 MB CASA visstat
per-integration JSON dump with an ~600 B summary + top-K outlier integrations.

Queries one DATA_DESC_ID at a time so Measurement Sets with mixed channel counts
across spectral windows never fail on getcol(), and streams in bounded row chunks
so memory stays O(n_integrations).

Measures only: returns numbers and CompletionFlags, zero verdicts or gates.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from ms_inspect.exceptions import ComputationError
from ms_inspect.tools.radiometer_estimate import parse_spw_selection
from ms_inspect.util.casa_context import open_table, validate_ms_path
from ms_inspect.util.conversions import mjd_seconds_to_utc
from ms_inspect.util.formatting import (
    field as fmt_field,
)
from ms_inspect.util.formatting import (
    normalize_field_sel,
    response_envelope,
)
from ms_inspect.util.selection import match_field_names, parallel_corr_by_ddid

TOOL_NAME = "ms_vis_amp_time_stats"

_ROW_CHUNK = 50_000
_MAX_WARN_FIELDS = 5
_QUALIFIED_NPTS_FRAC = 0.25


def _format_field_sample(items: list[str], max_items: int = _MAX_WARN_FIELDS) -> str:
    if len(items) <= max_items:
        return ", ".join(items)
    return f"{', '.join(items[:max_items])}, +{len(items) - max_items} more"


def _rank_live_integrations(records: list[dict], top_k: int) -> dict:
    """
    Compute per-integration means, per-field baselines, qualification mask,
    and top-K outlier ordering over ``records``.

    Shared by ``summarize_integration_amplitudes`` and ``run`` so second-pass
    exact median/p95 queries target the exact same top-K integrations emitted
    in ``top_outliers``.
    """
    live_indices: list[int] = []
    live_means_list: list[float] = []
    n_nonfinite = 0
    for idx, rec in enumerate(records):
        npts = int(rec["npts"])
        if npts <= 0:
            continue
        sum_amp = float(rec["sum_amp"])
        mean_val = sum_amp / npts
        if not (math.isfinite(sum_amp) and math.isfinite(mean_val)):
            n_nonfinite += 1
            continue
        live_indices.append(idx)
        live_means_list.append(mean_val)

    if not live_indices:
        return {
            "live_indices": [],
            "n_nonfinite": n_nonfinite,
            "means": np.empty(0, dtype=float),
            "npts_arr": np.empty(0, dtype=int),
            "median_npts": 0,
            "qualified": np.empty(0, dtype=bool),
            "field_stats": {},
            "sort_ratios": np.empty(0, dtype=float),
            "top_live_positions": np.empty(0, dtype=int),
            "top_record_indices": [],
        }

    means = np.array(live_means_list, dtype=float)
    npts_arr = np.array([int(records[i]["npts"]) for i in live_indices], dtype=int)
    median_npts = int(round(float(np.median(npts_arr))))
    qualified = npts_arr >= (_QUALIFIED_NPTS_FRAC * median_npts)

    # Group by field_id so multi-pointing mosaics or multi-target selections
    # with distinct sky flux densities do not masquerade as time-domain RFI.
    by_fid: dict[int, list[int]] = {}
    for pos, rec_idx in enumerate(live_indices):
        fid = int(records[rec_idx]["field_id"])
        by_fid.setdefault(fid, []).append(pos)

    # field_stats[fid] = (f_med, f_rsig, f_count, f_med_npts, f_name)
    field_stats: dict[int, tuple[float, float, int, int, str]] = {}
    for fid in sorted(by_fid):
        positions = by_fid[fid]
        pos_arr = np.array(positions, dtype=int)
        f_means = means[pos_arr]
        f_npts = npts_arr[pos_arr]
        f_med = float(np.median(f_means))
        f_mad = float(np.median(np.abs(f_means - f_med)))
        f_med_npts = int(round(float(np.median(f_npts))))
        f_name = str(records[live_indices[positions[0]]]["field_name"])
        field_stats[fid] = (f_med, 1.4826 * f_mad, int(f_means.size), f_med_npts, f_name)

    sort_ratios = np.empty(len(live_indices), dtype=float)
    for pos, rec_idx in enumerate(live_indices):
        f_med = field_stats[int(records[rec_idx]["field_id"])][0]
        mean_val = float(means[pos])
        if f_med > 0.0:
            sort_ratios[pos] = mean_val / f_med
        elif f_med == 0.0 and mean_val > 0.0:
            sort_ratios[pos] = math.inf
        else:
            sort_ratios[pos] = 0.0

    k_lim = max(0, int(top_k))
    if k_lim == 0:
        top_live_positions = np.empty(0, dtype=int)
    else:
        # Rank qualified (npts >= 0.25 * median_npts) integrations ahead of
        # low-npts scan-edge stubs so stubs cannot starve genuine RFI bursts
        # from top_outliers; within each tier rank by descending ratio then amp_mean.
        top_live_positions = np.lexsort((-means, -sort_ratios, -qualified.astype(int)))[:k_lim]

    top_record_indices = [live_indices[int(pos)] for pos in top_live_positions]
    return {
        "live_indices": live_indices,
        "n_nonfinite": n_nonfinite,
        "means": means,
        "npts_arr": npts_arr,
        "median_npts": median_npts,
        "qualified": qualified,
        "field_stats": field_stats,
        "sort_ratios": sort_ratios,
        "top_live_positions": top_live_positions,
        "top_record_indices": top_record_indices,
    }


def summarize_integration_amplitudes(
    records: list[dict],
    *,
    top_k: int = 5,
) -> dict:
    """
    Pure summary over per-integration records:
    each item in ``records`` has keys:
      scan, time_mjd_s, field_id, field_name, sum_amp, npts, total_pts,
      and optional amp_median, amp_p95.
    """
    n_total = len(records)
    ranked = _rank_live_integrations(records, top_k=top_k)
    live_indices: list[int] = ranked["live_indices"]
    n_nonfinite: int = ranked["n_nonfinite"]
    n_live = len(live_indices)

    warnings: list[str] = []
    if n_nonfinite > 0:
        warnings.append(
            f"Skipped {n_nonfinite} integration record(s) with non-finite amplitude sums."
        )

    if n_live == 0:
        return {
            "n_integrations": n_total,
            "n_integrations_unflagged": 0,
            "median_amp": None,
            "mad_amp": None,
            "robust_sigma_amp": None,
            "median_npts": 0,
            "min_npts": 0,
            "max_npts": 0,
            "top_outliers": [],
            "warnings": warnings,
        }

    means: np.ndarray = ranked["means"]
    npts_arr: np.ndarray = ranked["npts_arr"]
    median_npts: int = ranked["median_npts"]
    qualified: np.ndarray = ranked["qualified"]
    field_stats: dict[int, tuple[float, float, int, int, str]] = ranked["field_stats"]
    sort_ratios: np.ndarray = ranked["sort_ratios"]
    top_live_positions: np.ndarray = ranked["top_live_positions"]

    median_amp = float(np.median(means))
    mad_amp = float(np.median(np.abs(means - median_amp)))
    robust_sigma = 1.4826 * mad_amp
    min_npts = int(npts_arr.min())
    max_npts = int(npts_arr.max())

    # Emit consolidated, deterministic warnings for conditions that affect
    # ratio_to_median interpretation.
    unbounded_by_fid: dict[int, list[tuple[float, bool]]] = {}
    for pos, rec_idx in enumerate(live_indices):
        if float(sort_ratios[pos]) == math.inf:
            fid = int(records[rec_idx]["field_id"])
            unbounded_by_fid.setdefault(fid, []).append((float(means[pos]), bool(qualified[pos])))
    if unbounded_by_fid:
        ub_items: list[str] = []
        total_qual = 0
        for fid in sorted(unbounded_by_fid):
            entries = unbounded_by_fid[fid]
            f_name = field_stats[fid][4]
            n_tot_ub = len(entries)
            n_qual_ub = sum(1 for _, q in entries if q)
            total_qual += n_qual_ub
            max_amp = max(a for a, _ in entries)
            ub_items.append(
                f"{f_name} (id={fid}, {n_tot_ub} integration(s), "
                f"{n_qual_ub} qualified, max_amp={max_amp:.6g})"
            )
        sample = _format_field_sample(ub_items)
        if total_qual > 0:
            warnings.append(
                f"{len(ub_items)} field(s) have unbounded ratio_to_median "
                f"(zero or underflowed field median with positive amp_mean: {sample}); "
                f"{total_qual} qualified integration(s) (npts >= 0.25 * median_npts) have "
                f"ratio_to_median emitted as null with ratio_unbounded=true for JSON "
                f"safety, rank above all finite ratios, and exceed any finite threshold "
                f"(e.g. >= 2.0)."
            )
        else:
            warnings.append(
                f"{len(ub_items)} field(s) have unbounded ratio_to_median "
                f"(zero or underflowed field median with positive amp_mean: {sample}), "
                f"but 0 qualified integrations (all have npts < 0.25 * median_npts, "
                f"low-npts stubs ranked below qualified integrations; ratio_to_median "
                f"emitted as null with ratio_unbounded=true for JSON safety)."
            )

    short_items = [
        f"{field_stats[fid][4]} (id={fid}, n={field_stats[fid][2]})"
        for fid in sorted(field_stats)
        if field_stats[fid][2] < 3
    ]
    if short_items:
        warnings.append(
            f"{len(short_items)} field(s) have < 3 unflagged integrations "
            f"({_format_field_sample(short_items)}); per-field ratio_to_median cannot "
            f"exceed 2.0 (strictly < 2.0 for positive amplitudes), so single-integration "
            f"RFI bursts on these fields will not cross a >= 2.0 ratio threshold."
        )

    min_qual_npts = _QUALIFIED_NPTS_FRAC * median_npts
    low_npts_items = [
        f"{field_stats[fid][4]} (id={fid}, median_npts={field_stats[fid][3]})"
        for fid in sorted(field_stats)
        if field_stats[fid][3] < min_qual_npts
    ]
    if low_npts_items:
        warnings.append(
            f"{len(low_npts_items)} field(s) have field_median_npts < 0.25 * global "
            f"median_npts ({median_npts}): {_format_field_sample(low_npts_items)}; "
            f"their integrations rank below full-npts integrations in top_outliers — "
            f"inspect those fields individually if needed."
        )

    outliers: list[dict] = []
    for pos in top_live_positions:
        pos_i = int(pos)
        rec = records[live_indices[pos_i]]
        mean_val = float(means[pos_i])
        fid = int(rec["field_id"])
        f_med, f_rsig, f_count, _, _ = field_stats[fid]
        npts = int(rec["npts"])
        tot = int(rec["total_pts"])
        raw_ratio = (mean_val / f_med) if f_med > 0.0 else None
        is_unbounded = (f_med == 0.0 and mean_val > 0.0) or (
            raw_ratio is not None and raw_ratio > 0.0 and not math.isfinite(raw_ratio)
        )
        ratio_out = (
            round(raw_ratio, 4) if (raw_ratio is not None and math.isfinite(raw_ratio)) else None
        )
        raw_sigma = (
            (mean_val - f_med) / f_rsig if f_rsig > 0.0 else (0.0 if mean_val == f_med else None)
        )
        sigma_out = (
            round(raw_sigma, 3) if (raw_sigma is not None and math.isfinite(raw_sigma)) else None
        )
        raw_amp_med = rec.get("amp_median")
        amp_med_val = (
            float(raw_amp_med)
            if raw_amp_med is not None and math.isfinite(float(raw_amp_med))
            else mean_val
        )
        raw_amp_p95 = rec.get("amp_p95")
        amp_p95_val = (
            float(raw_amp_p95)
            if raw_amp_p95 is not None and math.isfinite(float(raw_amp_p95))
            else mean_val
        )
        t_mjd = float(rec["time_mjd_s"])
        entry: dict = {
            "time_mjd_s": round(t_mjd, 3),
            "utc": mjd_seconds_to_utc(t_mjd),
            "scan": int(rec["scan"]),
            "field_id": fid,
            "field_name": str(rec["field_name"]),
            "field_median_amp": round(f_med, 6),
            "field_n_integrations": f_count,
            "amp_mean": round(mean_val, 6),
            "amp_median": round(amp_med_val, 6),
            "amp_p95": round(amp_p95_val, 6),
            "npts": npts,
            "unflagged_fraction": round(npts / tot, 6) if tot > 0 else 0.0,
            "ratio_to_median": ratio_out,
        }
        if is_unbounded:
            entry["ratio_unbounded"] = True
        entry["sigma_above_median"] = sigma_out
        outliers.append(entry)

    return {
        "n_integrations": n_total,
        "n_integrations_unflagged": n_live,
        "median_amp": round(median_amp, 6),
        "mad_amp": round(mad_amp, 6),
        "robust_sigma_amp": round(robust_sigma, 6),
        "median_npts": median_npts,
        "min_npts": min_npts,
        "max_npts": max_npts,
        "top_outliers": outliers,
        "warnings": warnings,
    }


def _resolve_datacolumn(col: str) -> str:
    norm = col.strip().upper()
    aliases = {
        "CORRECTED": "CORRECTED_DATA",
        "CORRECTED_DATA": "CORRECTED_DATA",
        "DATA": "DATA",
        "MODEL": "MODEL_DATA",
        "MODEL_DATA": "MODEL_DATA",
    }
    if norm not in aliases:
        raise ValueError(
            f"Unsupported datacolumn={col!r}; use 'CORRECTED_DATA', 'DATA', or 'MODEL_DATA'."
        )
    return aliases[norm]


def run(
    ms_path: str,
    field: str = "",
    spw: str = "",
    datacolumn: str = "CORRECTED_DATA",
    top_k: int = 5,
) -> dict:
    """
    Per-integration parallel-hand visibility amplitude statistics vs time.

    Args:
        ms_path:    Path to the Measurement Set.
        field:      CASA field selection ('' = all fields).
        spw:        CASA SpW id/range selection ('' = all SpWs).
        datacolumn: 'CORRECTED_DATA' (default), 'DATA', or 'MODEL_DATA'.
        top_k:      Maximum number of highest-amplitude outlier integrations to return.
    """
    if top_k < 0:
        raise ComputationError(f"top_k must be >= 0, got {top_k}", ms_path=ms_path)
    try:
        col_name = _resolve_datacolumn(datacolumn)
    except ValueError as exc:
        raise ComputationError(str(exc), ms_path=ms_path) from None

    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []

    with open_table(str(Path(ms_str) / "FIELD")) as tb:
        field_names = [str(x) for x in tb.getcol("NAME")] if int(tb.nrows()) > 0 else []
    casa_calls.append("tb.open(FIELD) -> NAME")

    norm_field = normalize_field_sel(field)
    if norm_field:
        try:
            field_ids = match_field_names(field_names, norm_field)
        except ValueError as exc:
            raise ComputationError(str(exc), ms_path=ms_path) from None
    else:
        field_ids = list(range(len(field_names)))

    with open_table(str(Path(ms_str) / "SPECTRAL_WINDOW")) as tb:
        n_spw = int(tb.nrows())
    try:
        selected_spws = set(parse_spw_selection(spw, n_spw))
    except ValueError as exc:
        raise ComputationError(str(exc), ms_path=ms_path) from None

    with open_table(str(Path(ms_str) / "DATA_DESCRIPTION")) as tb:
        dd_spws = [int(x) for x in tb.getcol("SPECTRAL_WINDOW_ID")] if int(tb.nrows()) > 0 else []
    if dd_spws:
        corr_by_dd = parallel_corr_by_ddid(ms_str)
        casa_calls.append("parallel_corr_by_ddid() -> POLARIZATION, DATA_DESCRIPTION")
    else:
        corr_by_dd = []

    # Key: (scan, round(time, 3), field_id) -> [exact_time, sum_amp, npts, total_pts]
    accum: dict[tuple[int, float, int], list[float]] = {}
    selected_ddids: list[tuple[int, list[int]]] = []

    with open_table(ms_str) as tb:
        if col_name not in set(tb.colnames()):
            raise ComputationError(
                f"{col_name} column not present in {ms_path}.",
                ms_path=ms_path,
            )

        if not field_ids:
            warnings.append("FIELD table is empty; no fields available to measure.")
        elif dd_spws:
            fid_taql = ",".join(str(fid) for fid in field_ids)
            queried_any = False
            for ddid, spw_id in enumerate(dd_spws):
                if spw_id not in selected_spws:
                    continue
                par_idx = [idx for idx, _ in corr_by_dd[ddid]]
                if not par_idx:
                    continue
                queried_any = True
                sub = tb.query(
                    f"DATA_DESC_ID == {ddid} && FIELD_ID IN [{fid_taql}] && ANTENNA1 != ANTENNA2"
                )
                try:
                    nrows = int(sub.nrows())
                    if nrows == 0:
                        continue
                    selected_ddids.append((ddid, par_idx))
                    for start in range(0, nrows, _ROW_CHUNK):
                        cnt = min(_ROW_CHUNK, nrows - start)
                        scans = np.asarray(
                            sub.getcol("SCAN_NUMBER", startrow=start, nrow=cnt), dtype=int
                        )
                        times = np.asarray(
                            sub.getcol("TIME", startrow=start, nrow=cnt), dtype=float
                        )
                        fids = np.asarray(
                            sub.getcol("FIELD_ID", startrow=start, nrow=cnt), dtype=int
                        )
                        frow = np.asarray(
                            sub.getcol("FLAG_ROW", startrow=start, nrow=cnt), dtype=bool
                        )
                        vis = np.asarray(sub.getcol(col_name, startrow=start, nrow=cnt))[
                            par_idx, :, :
                        ]
                        flg = np.asarray(sub.getcol("FLAG", startrow=start, nrow=cnt), dtype=bool)[
                            par_idx, :, :
                        ]
                        good = (~flg) & (~frow[None, None, :])
                        amp = np.abs(vis)
                        good &= np.isfinite(amp)

                        row_sum = np.where(good, amp, 0.0).sum(axis=(0, 1))
                        row_npts = good.sum(axis=(0, 1))
                        row_tot = good.shape[0] * good.shape[1]

                        t_q = np.round(times, 3)
                        # Group contiguous or unique (scan, t_q, fid) rows via structured array
                        keys_arr = np.empty(cnt, dtype=[("s", "i8"), ("t", "f8"), ("f", "i8")])
                        keys_arr["s"] = scans
                        keys_arr["t"] = t_q
                        keys_arr["f"] = fids
                        uniq, first_idx, inv, counts = np.unique(
                            keys_arr, return_index=True, return_inverse=True, return_counts=True
                        )
                        sums_u = np.bincount(inv, weights=row_sum)
                        npts_u = np.bincount(inv, weights=row_npts).astype(int)
                        for u_i, uk in enumerate(uniq):
                            key = (int(uk["s"]), float(uk["t"]), int(uk["f"]))
                            slot = accum.get(key)
                            tot_here = int(counts[u_i]) * row_tot
                            if slot is None:
                                accum[key] = [
                                    float(times[first_idx[u_i]]),
                                    float(sums_u[u_i]),
                                    int(npts_u[u_i]),
                                    tot_here,
                                ]
                            else:
                                slot[1] += float(sums_u[u_i])
                                slot[2] += int(npts_u[u_i])
                                slot[3] += tot_here
                finally:
                    sub.close()

            if queried_any:
                casa_calls.append(
                    f"tb.query(per DATA_DESC_ID) -> {col_name}, FLAG, TIME, SCAN_NUMBER"
                )

        # Build sorted records by time.
        records: list[dict] = []
        for (sc, _tq, fid), (exact_t, s_amp, n_pts, t_pts) in sorted(
            accum.items(), key=lambda kv: (kv[1][0], kv[0][0], kv[0][2])
        ):
            records.append(
                {
                    "scan": sc,
                    "time_mjd_s": exact_t,
                    "t_q": _tq,
                    "field_id": fid,
                    "field_name": field_names[fid] if 0 <= fid < len(field_names) else str(fid),
                    "sum_amp": s_amp,
                    "npts": n_pts,
                    "total_pts": t_pts,
                }
            )

        # Compute exact amp_median and amp_p95 for the same top_k outlier records
        # selected by summarize_integration_amplitudes.
        top_indices = _rank_live_integrations(records, top_k=top_k)["top_record_indices"]
        for rec_idx in top_indices:
            rec = records[rec_idx]
            sc = rec["scan"]
            t0 = rec["time_mjd_s"]
            fid = rec["field_id"]
            pooled: list[np.ndarray] = []
            for ddid, par_idx in selected_ddids:
                q = tb.query(
                    f"DATA_DESC_ID == {ddid} && SCAN_NUMBER == {sc} && FIELD_ID == {fid} "
                    f"&& ANTENNA1 != ANTENNA2 && ABS(TIME - {t0:.6f}) < 0.002"
                )
                try:
                    if q.nrows() == 0:
                        continue
                    frow = np.asarray(q.getcol("FLAG_ROW"), dtype=bool)
                    vis = np.asarray(q.getcol(col_name))[par_idx, :, :]
                    flg = np.asarray(q.getcol("FLAG"), dtype=bool)[par_idx, :, :]
                    good = (~flg) & (~frow[None, None, :])
                    amp = np.abs(vis[good])
                    amp = amp[np.isfinite(amp)]
                    if amp.size > 0:
                        pooled.append(amp)
                finally:
                    q.close()
            if pooled:
                all_amps = np.concatenate(pooled)
                rec["amp_median"] = float(np.median(all_amps))
                rec["amp_p95"] = float(np.percentile(all_amps, 95))

    summary = summarize_integration_amplitudes(records, top_k=top_k)
    warnings.extend(summary["warnings"])
    all_flagged = summary["n_integrations_unflagged"] == 0
    if all_flagged:
        unavail_note: str | None = (
            "FIELD table is empty"
            if not field_ids
            else "no unflagged parallel-hand visibilities in selection"
        )
    else:
        unavail_note = None
    flag_kind = "UNAVAILABLE" if all_flagged else "COMPLETE"

    data = {
        "datacolumn": col_name,
        "selected_fields": [field_names[fid] for fid in field_ids],
        "selected_spws": sorted({dd_spws[d] for d, _ in selected_ddids}),
        "n_integrations": fmt_field(summary["n_integrations"]),
        "n_integrations_unflagged": fmt_field(summary["n_integrations_unflagged"]),
        "median_amp": fmt_field(summary["median_amp"], flag=flag_kind, note=unavail_note),
        "mad_amp": fmt_field(summary["mad_amp"], flag=flag_kind),
        "robust_sigma_amp": fmt_field(summary["robust_sigma_amp"], flag=flag_kind),
        "median_npts": fmt_field(summary["median_npts"]),
        "min_npts": fmt_field(summary["min_npts"]),
        "max_npts": fmt_field(summary["max_npts"]),
        "top_k": int(top_k),
        "top_outliers": summary["top_outliers"],
    }
    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data=data,
        warnings=warnings,
        casa_calls=casa_calls,
    )
