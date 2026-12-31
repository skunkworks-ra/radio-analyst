"""
tools/verify_model.py — ms_verify_model

Read-only sanity probe of the MODEL_DATA column after a setjy / setjy_polcal
step. Answers one question per (field): "does MODEL_DATA look like a real flux
model that was actually written, or like an untouched / clobbered one?"

It measures — it does not decide. Three smell tests per field, each surfaced as
a CompletionFlag on a numeric field; the skill reasons about what to do:

  1. Default-pinned — an unwritten model sits at CASA's default MODEL_DATA=1+0j
     (parallel hands = 1+0j, cross hands = 0+0j): parallel-hand amplitude
     within tight tolerance of 1.0, flat phase around 0 deg, zero amplitude
     spread across channels/SPWs, and zero cross-hands. This is the exact
     signature of the flux-scale trap (a field left at 1 Jy makes fluxscale come
     out order-of-magnitude low). Gated tightly on amp, phase, amplitude spread,
     and absent cross-hands so genuine ~1 Jy point-source calibrators (e.g.
     3C48 / 3C138 at Ka-band) do not false-positive.
  2. Plausibility band — parallel-hand amplitude outside a physical Jy range is
     SUSPECT. A weak backstop for gross corruption only.
  3. Polarization presence — for fields the caller marks as pol-angle calibrators
     (polcal_fields), the cross-hand correlations (RL/LR, XY/YX) must be non-zero
     relative to the parallel hands. A Stokes-I-only model (or a polarized model
     clobbered by a later plain setjy) has zero cross-hands.

Requires the physical MODEL_DATA column (usescratch=True). A virtual model
(usescratch=False) writes no MODEL_DATA and cannot be probed this way.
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
    corr_codes_by_ddid,
    format_spw_ranges,
    parse_spw_ids_unbounded,
    parse_spw_selection,
)

TOOL_NAME = "ms_verify_model"

_DEFAULT_MAX_ROWS = 200_000
_DEFAULT_AMP_TOL = 1e-5
_DEFAULT_PHASE_RMS_DEG = 1e-3
_DEFAULT_AMP_STD_TOL = 1e-5
# CASA Stokes codes: parallel-hand RR/LL/XX/YY and cross-hand RL/LR/XY/YX.
_PARALLEL_CODES = {5, 8, 9, 12}
_CROSSHAND_CODES = {6, 7, 10, 11}


def _indices(corr_codes: list[int], wanted: set[int]) -> list[int]:
    return [i for i, c in enumerate(corr_codes) if int(c) in wanted]


def _field_id_map(ms_str: str) -> dict[int, str]:
    with open_table(str(Path(ms_str) / "FIELD")) as tb:
        names = list(tb.getcol("NAME"))
    return {i: str(n) for i, n in enumerate(names)}


def _ddid_spw_map(ms_str: str) -> dict[int, int]:
    dd_path = Path(ms_str) / "DATA_DESCRIPTION"
    try:
        with open_table(str(dd_path)) as tb:
            nrows = tb.nrows()
            if isinstance(nrows, Integral) and not isinstance(nrows, bool) and int(nrows) == 0:
                return {}
            raw = tb.getcol("SPECTRAL_WINDOW_ID")
    except Exception:
        return {}
    if isinstance(raw, np.ndarray):
        if raw.ndim != 1 or (raw.size > 0 and not np.issubdtype(raw.dtype, np.integer)):
            return {}
        return {i: int(s) for i, s in enumerate(raw)}
    if isinstance(raw, (list, tuple)):
        out: dict[int, int] = {}
        for i, item in enumerate(raw):
            if isinstance(item, bool) or not isinstance(item, Integral):
                return {}
            out[i] = int(item)
        return out
    return {}


def _read_n_spw(ms_str: str) -> int | None:
    """Read SPECTRAL_WINDOW row count, returning None if unreadable."""
    try:
        with open_table(str(Path(ms_str) / "SPECTRAL_WINDOW")) as tb:
            nrows = tb.nrows()
    except Exception:
        return None
    if isinstance(nrows, Integral) and not isinstance(nrows, bool) and int(nrows) >= 0:
        return int(nrows)
    return None


def _model_metrics(
    data: np.ndarray,
    flag: np.ndarray,
    par_idx: list[int],
    cross_idx: list[int],
) -> dict:
    """Median parallel/cross-hand MODEL amplitude and parallel phase RMS.

    MODEL is noise-free, so no per-channel vector averaging is needed -- the
    metrics are taken over all unflagged samples on the selected correlations.
    """
    return _metrics_from(*_collect(data, flag, par_idx, cross_idx))


def _collect(
    data: np.ndarray, flag: np.ndarray, par_idx: list[int], cross_idx: list[int]
) -> tuple[np.ndarray, np.ndarray | None]:
    """Unflagged finite non-zero parallel-hand samples, and unflagged finite
    cross-hand samples (None when this data description has no cross-hand
    correlations).

    Zero cross-hand samples are intentionally retained so partial-band or
    full-band Stokes-I clobbers (RL = LR = 0) are visible in the median and
    per-DDID checks rather than stripped away.
    """
    pvis = data[par_idx, :, :][~flag[par_idx, :, :]]
    pvis = pvis[np.isfinite(pvis)]
    pvis = pvis[(pvis.real != 0) | (pvis.imag != 0)]
    cvis = None
    if cross_idx:
        cvis = data[cross_idx, :, :][~flag[cross_idx, :, :]]
        cvis = cvis[np.isfinite(cvis)]
    return pvis, cvis


def _metrics_from(pvis: np.ndarray, cvis: np.ndarray | None) -> dict:
    n_par = int(pvis.size)
    if n_par == 0:
        return {
            "n_par": 0,
            "par_amp": None,
            "par_amp_std": None,
            "par_phase_rms": None,
            "cross_amp": None,
        }

    # Cast to complex128 before magnitude/phase so large complex64 arrays
    # neither overflow near 3e38 nor suffer float32 accumulation error in std.
    pvis64 = pvis.astype(np.complex128, copy=False)
    amps = np.abs(pvis64)
    par_amp = float(np.median(amps))
    par_amp_std = float(np.std(amps))
    phase = np.angle(pvis64) * (180.0 / math.pi)
    par_phase_rms = float(np.sqrt(np.mean(phase**2)))

    cross_amp: float | None = None
    if cvis is not None:
        # Median over ALL unflagged cross-hand samples (including exact zeros so
        # partial-band clobbering is not masked). If cross_idx exists and all
        # cross-hand samples were flagged, cvis is empty -> 0.0.
        cross_amp = (
            float(np.median(np.abs(cvis.astype(np.complex128, copy=False)))) if cvis.size else 0.0
        )

    return {
        "n_par": n_par,
        "par_amp": round(par_amp, 6),
        "par_amp_std": round(par_amp_std, 6),
        "par_phase_rms": round(par_phase_rms, 4),
        "cross_amp": None if cross_amp is None else round(cross_amp, 6),
    }


def classify(
    par_amp: float,
    par_phase_rms: float,
    cross_amp: float | None,
    is_polcal: bool,
    default_amp_tol: float,
    default_phase_rms_deg: float,
    plausible_min_jy: float,
    plausible_max_jy: float,
    crosshand_ratio_thresh: float,
    unpolarized_spws: list[int] | None = None,
    n_spws_checked: int = 0,
    par_amp_std: float | None = None,
    default_amp_std_tol: float = _DEFAULT_AMP_STD_TOL,
) -> tuple[str, float | None, list[str]]:
    """Pure classification of one field's MODEL metrics.

    Returns (status_flag, crosshand_ratio, reasons). status_flag is 'SUSPECT'
    if any smell test fired, else 'COMPLETE'. CASA-free for unit testing.
    """
    reasons: list[str] = []

    is_default_pinned = (
        math.isfinite(par_amp)
        and math.isfinite(par_phase_rms)
        and abs(par_amp - 1.0) <= default_amp_tol
        and 0.0 <= par_phase_rms <= default_phase_rms_deg
        and (
            par_amp_std is None
            or (math.isfinite(par_amp_std) and 0.0 <= par_amp_std <= default_amp_std_tol)
        )
        and (
            cross_amp is None or (math.isfinite(cross_amp) and 0.0 <= cross_amp <= default_amp_tol)
        )
    )
    if is_default_pinned:
        reasons.append(
            "pinned at MODEL=1 Jy default (amp~1, flat phase, zero spread) -- model likely unwritten"
        )
    if not math.isfinite(par_amp) or par_amp < plausible_min_jy or par_amp > plausible_max_jy:
        reasons.append(
            f"par_amp {par_amp} Jy outside plausible band [{plausible_min_jy}, {plausible_max_jy}]"
        )

    ratio: float | None = None
    if (
        cross_amp is not None
        and math.isfinite(cross_amp)
        and math.isfinite(par_amp)
        and par_amp > 0
    ):
        ratio = round(cross_amp / par_amp, 6)
    if is_polcal:
        bad_spws = sorted(set(unpolarized_spws or []))
        if ratio is None:
            reasons.append("pol-cal field but MS has no cross-hand correlations")
        elif ratio < crosshand_ratio_thresh:
            spw_detail = (
                f" (unpolarized SpW(s): {bad_spws} of {n_spws_checked} checked)" if bad_spws else ""
            )
            reasons.append(
                f"pol-cal field but cross/parallel ratio {ratio} < "
                f"{crosshand_ratio_thresh}{spw_detail} -- no polarization in MODEL "
                "(Stokes-I only, or clobbered by a later plain setjy)"
            )
        elif bad_spws:
            reasons.append(
                f"pol-cal field has cross/parallel ratio < {crosshand_ratio_thresh} in "
                f"SpW(s) {bad_spws} ({len(bad_spws)}/{n_spws_checked or len(bad_spws)} checked) -- "
                "partial-band polarization model clobber"
            )

    return ("SUSPECT" if reasons else "COMPLETE", ratio, reasons)


def run(
    ms_path: str,
    field: str = "",
    polcal_fields: str = "",
    default_amp_tol: float = _DEFAULT_AMP_TOL,
    default_phase_rms_deg: float = _DEFAULT_PHASE_RMS_DEG,
    plausible_min_jy: float = 0.1,
    plausible_max_jy: float = 100.0,
    crosshand_ratio_thresh: float = 0.001,
    max_rows: int = _DEFAULT_MAX_ROWS,
    default_amp_std_tol: float = _DEFAULT_AMP_STD_TOL,
    spw: str = "",
) -> dict:
    """
    Probe MODEL_DATA for untouched-default, out-of-band, and missing-polarization
    models after a setjy / setjy_polcal step.

    Args:
        ms_path:                Path to the MS (MODEL_DATA / usescratch=True).
        field:                  CASA field-name selection (comma-separated) or ''
                                for all fields.
        polcal_fields:          Field names expected to carry a POLARIZED model
                                (the pol-angle calibrators set via
                                ms_setjy_polcal). Only these get the pol-presence
                                check; a Stokes-I flux cal or phase cal legitimately
                                has zero cross-hands, so it is never flagged for that.
        default_amp_tol:        |par_amp − 1.0| ≤ this AND flat phase AND zero
                                amplitude spread ⇒ pinned at the MODEL=1 Jy default
                                (default 1e-5).
        default_phase_rms_deg:  Phase RMS ≤ this counts as "flat" for the default
                                check (default 1e-3 deg).
        plausible_min_jy/max_jy: Physical amplitude band; outside ⇒ SUSPECT
                                (defaults 0.1 / 100 Jy). Weak backstop.
        crosshand_ratio_thresh: cross_amp / par_amp ≥ this ⇒ polarization present
                                (default 0.001).
        max_rows:               Per-field row cap; rows sampled uniformly above it.
        default_amp_std_tol:    Parallel-hand amplitude std ≤ this counts as zero
                                spectral/channel spread for the default check
                                (default 1e-5).
        spw:                    Whole-SpW CASA selection ('' = all; ':' rejected).

    Returns:
        Standard envelope with a per_field array. Each entry carries par_amp,
        par_amp_std, par_phase_rms_deg, cross_amp, crosshand_ratio, and a
        `status` field flagged COMPLETE / SUSPECT / UNAVAILABLE with the reason
        in its note.
    """
    field = normalize_field_sel(field)
    polcal_fields = normalize_field_sel(polcal_fields)
    spw = normalize_spw_sel(spw).strip()
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []

    selected_spws: set[int] | None = None
    ddid_to_spw: dict[int, int] | None = None
    if spw:
        try:
            unbounded = parse_spw_ids_unbounded(spw, channels="reject")
            n_spw = _read_n_spw(ms_str)
            ddid_to_spw = _ddid_spw_map(ms_str)
            if n_spw is not None:
                parsed = parse_spw_selection(spw, n_spw, channels="reject", strict_bounds=True)
                selected_spws = None if unbounded is None else set(parsed)
            elif ddid_to_spw:
                parsed = parse_spw_selection(
                    spw, max(ddid_to_spw.values()) + 1, channels="reject", strict_bounds=True
                )
                selected_spws = None if unbounded is None else set(parsed)
            else:
                selected_spws = None if unbounded is None else set(unbounded)
        except ValueError as exc:
            raise ComputationError(str(exc), ms_path=ms_path) from exc

    name_map = _field_id_map(ms_str)
    casa_calls.append("tb.open(FIELD) → NAME")
    wanted = {n.strip() for n in field.split(",") if n.strip()}
    target_ids = [fid for fid, nm in name_map.items() if (not wanted or nm in wanted)]
    polcal_set = {n.strip() for n in polcal_fields.split(",") if n.strip()}
    if not target_ids:
        warnings.append(f"No fields matched selection '{field}'.")
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=ms_path,
            data={"per_field": [], "polcal_fields": sorted(polcal_set), "spw": spw},
            warnings=warnings,
            casa_calls=casa_calls,
        )

    # Correlations per DATA_DESC_ID, from the POLARIZATION row each one points to.
    corr_idx: list[tuple[list[int], list[int]]] = []
    for codes in corr_codes_by_ddid(ms_str):
        par_idx = _indices(codes, _PARALLEL_CODES) or list(range(len(codes)))
        corr_idx.append((par_idx, _indices(codes, _CROSSHAND_CODES)))
    if ddid_to_spw is None:
        ddid_to_spw = _ddid_spw_map(ms_str)
    casa_calls.append(
        f"tb.open(POLARIZATION, DATA_DESCRIPTION) -> CORR_TYPE per DDID, (par, cross)={corr_idx}"
    )

    matching_ddids: list[int] | None = None
    matching_ddid_set: set[int] | None = None
    dd_taql = ""
    if selected_spws is not None:
        if not ddid_to_spw:
            raise ComputationError(
                "Cannot filter by spw: DATA_DESCRIPTION subtable is missing or unreadable.",
                ms_path=ms_path,
            )
        matching_ddids = sorted(dd for dd, sid in ddid_to_spw.items() if sid in selected_spws)
        if not matching_ddids:
            avail = format_spw_ranges(ddid_to_spw.values()) or "none"
            raise ComputationError(
                f"SpW selection {spw!r} matched no DATA_DESCRIPTION rows "
                f"(available DATA_DESCRIPTION SpWs: {avail}).",
                ms_path=ms_path,
            )
        matching_ddid_set = set(matching_ddids)
        dd_taql = ",".join(str(d) for d in matching_ddids)

    per_field: list[dict] = []
    measured_names: set[str] = set()
    no_rows_in_spw: list[str] = []
    warned_bad_ddids: set[int] = set()
    with open_table(ms_str) as tb:
        if "MODEL_DATA" not in set(tb.colnames()):
            raise ComputationError(
                "MODEL_DATA column not present. Models may have been written "
                "virtually (usescratch=False), which writes no MODEL_DATA column; "
                "re-run setjy with usescratch=True to materialize it.",
                ms_path=ms_path,
            )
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
                    no_rows_in_spw.append(name_map[fid])
                    continue
            else:
                sub = tb.query(f"FIELD_ID == {fid}")
                try:
                    n_rows = int(sub.nrows())
                    dd_ids = sorted({int(x) for x in sub.getcol("DATA_DESC_ID")}) if n_rows else []
                finally:
                    sub.close()
                if n_rows == 0:
                    continue
            step = max(1, -(-n_rows // max_rows))
            # One DDID at a time: each has its own correlation layout, and
            # DDIDs with different shapes cannot share one getcol array.
            p_parts: list[np.ndarray] = []
            c_parts: list[np.ndarray] = []
            unpolarized_spws: list[int] = []
            n_spws_checked = 0
            queried_ddids: list[int] = []
            for dd in dd_ids:
                if dd < 0 or dd >= len(corr_idx):
                    if dd not in warned_bad_ddids:
                        warned_bad_ddids.add(dd)
                        warnings.append(
                            f"DATA_DESC_ID {dd} has no POLARIZATION correlation entry; skipped."
                        )
                    continue
                sub = tb.query(f"FIELD_ID == {fid} && DATA_DESC_ID == {dd}")
                try:
                    if int(sub.nrows()) == 0:
                        continue
                    data = sub.getcol("MODEL_DATA", rowincr=step)
                    flag = sub.getcol("FLAG", rowincr=step)
                finally:
                    sub.close()
                queried_ddids.append(dd)
                pv, cv = _collect(data, flag, *corr_idx[dd])
                p_parts.append(pv)
                if cv is not None:
                    c_parts.append(cv)
                dd_m = _metrics_from(pv, cv)
                if (
                    dd_m["n_par"] > 0
                    and dd_m["par_amp"]
                    and dd_m["par_amp"] > 0
                    and dd_m["cross_amp"] is not None
                ):
                    n_spws_checked += 1
                    dd_ratio = dd_m["cross_amp"] / dd_m["par_amp"]
                    if dd_ratio < crosshand_ratio_thresh:
                        unpolarized_spws.append(ddid_to_spw.get(dd, dd))
            if not queried_ddids:
                if selected_spws is not None:
                    no_rows_in_spw.append(name_map[fid])
                continue
            spw_suffix = f" [spw='{spw}']" if spw else ""
            casa_calls.append(
                f"tb.query(FIELD_ID=={fid} && DATA_DESC_ID in {queried_ddids}){spw_suffix} -> "
                f"MODEL_DATA, FLAG (rowincr={step})"
            )

            m = _metrics_from(
                np.concatenate(p_parts) if p_parts else np.empty(0, complex),
                np.concatenate(c_parts) if c_parts else None,
            )
            fname = name_map[fid]
            is_polcal = fname in polcal_set
            measured_names.add(fname)

            if m["n_par"] == 0:
                per_field.append(
                    {
                        "field_id": fid,
                        "field_name": fname,
                        "is_polcal_field": is_polcal,
                        "par_amp": fmt_field(None, flag="UNAVAILABLE", note="all data flagged"),
                        "par_amp_std": fmt_field(None, flag="UNAVAILABLE"),
                        "par_phase_rms_deg": fmt_field(None, flag="UNAVAILABLE"),
                        "cross_amp": fmt_field(None, flag="UNAVAILABLE"),
                        "crosshand_ratio": fmt_field(None, flag="UNAVAILABLE"),
                        "n_spws_checked": fmt_field(n_spws_checked),
                        "unpolarized_spws": fmt_field(None, flag="UNAVAILABLE"),
                        "status": fmt_field(
                            "UNAVAILABLE", flag="UNAVAILABLE", note="no unflagged MODEL samples"
                        ),
                    }
                )
                continue

            par_amp = m["par_amp"]
            bad_spws = sorted(set(unpolarized_spws))
            status_flag, ratio, reasons = classify(
                par_amp,
                m["par_phase_rms"],
                m["cross_amp"],
                is_polcal,
                default_amp_tol,
                default_phase_rms_deg,
                plausible_min_jy,
                plausible_max_jy,
                crosshand_ratio_thresh,
                unpolarized_spws=bad_spws,
                n_spws_checked=n_spws_checked,
                par_amp_std=m["par_amp_std"],
                default_amp_std_tol=default_amp_std_tol,
            )
            if is_polcal and bad_spws:
                warnings.append(
                    f"Field '{fname}' (polcal_fields) has cross/parallel ratio < "
                    f"{crosshand_ratio_thresh} in SpW(s) {bad_spws} "
                    f"({len(bad_spws)}/{n_spws_checked} checked)."
                )
            status_note = "; ".join(reasons) if reasons else "model written and sensible"
            per_field.append(
                {
                    "field_id": fid,
                    "field_name": fname,
                    "is_polcal_field": is_polcal,
                    "par_amp": fmt_field(par_amp),
                    "par_amp_std": fmt_field(m["par_amp_std"]),
                    "par_phase_rms_deg": fmt_field(m["par_phase_rms"]),
                    "cross_amp": fmt_field(
                        m["cross_amp"],
                        flag="UNAVAILABLE" if m["cross_amp"] is None else "COMPLETE",
                        note="no cross-hand correlations" if m["cross_amp"] is None else None,
                    ),
                    "crosshand_ratio": fmt_field(
                        ratio, flag="UNAVAILABLE" if ratio is None else "COMPLETE"
                    ),
                    "n_spws_checked": fmt_field(n_spws_checked),
                    "unpolarized_spws": fmt_field(
                        bad_spws if m["cross_amp"] is not None else None,
                        flag="UNAVAILABLE" if m["cross_amp"] is None else "COMPLETE",
                    ),
                    "status": fmt_field(status_flag, flag=status_flag, note=status_note),
                }
            )

    extra_flags: list[CompletionFlag] | None = None
    if selected_spws is not None and no_rows_in_spw:
        unmeasured_spw = list(
            dict.fromkeys(nm for nm in no_rows_in_spw if nm not in measured_names)
        )
        if unmeasured_spw and (wanted or not per_field):
            warnings.append(f"No rows in spw='{spw}' for field(s): {', '.join(unmeasured_spw)}.")
            extra_flags = ["UNAVAILABLE"] if not per_field else ["PARTIAL"]

    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data={
            "per_field": per_field,
            "polcal_fields": sorted(polcal_set),
            "spw": spw,
            "thresholds": {
                "default_amp_tol": default_amp_tol,
                "default_phase_rms_deg": default_phase_rms_deg,
                "default_amp_std_tol": default_amp_std_tol,
                "plausible_min_jy": plausible_min_jy,
                "plausible_max_jy": plausible_max_jy,
                "crosshand_ratio_thresh": crosshand_ratio_thresh,
            },
        },
        warnings=warnings,
        casa_calls=casa_calls,
        extra_flags=extra_flags,
    )
