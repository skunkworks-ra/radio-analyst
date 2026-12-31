"""
tools/pol_cal_conditions.py — ms_pol_cal_conditions

Measures the polarisation-calibration *conditions* of a dataset. It does not
decide whether polarisation calibration should proceed: that depends on the
science goal (how small a fractional polarisation is being claimed) and on the
risk tolerance, neither of which is visible from the MS.

What it reports:
1. Band centre frequency (median across active full-Stokes SPWs, falling back
   to active SPWs).
2. Which observed fields match the bundled VLA pol calibrator catalogue, and
   their polarisation properties interpolated to the observed frequency.
3. The effective role of each catalogued source AT the observing band — a
   source's role is frequency-dependent, not fixed.
4. Effective spin-2 (modulo 180 deg) parallactic-angle spread and scan count
   for every field, ranked, so the skill can pick a leakage calibrator under
   its own tolerance (0.0 deg on equatorial mounts where feeds do not rotate
   with hour angle).
5. The PA reference levels in circulation, as labelled constants with
   provenance, so a caller can apply whichever one it wants.

PA convention note:
  Δ(PA) is identical in sky-frame and feed-frame for standard ALT-AZ mounts
  because the offset between them is constant. Linear polarization rotates as
  exp(±2i χ), so pa_spread_deg reports the spin-2 span 0.5 * circular_span(2 χ)
  in [0, 180) deg (and 0.0 deg for equatorial mounts).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from numbers import Integral

from ms_inspect.exceptions import ComputationError
from ms_inspect.tools.geometry import circular_span_deg
from ms_inspect.util.casa_context import open_msmd, open_table, validate_ms_path
from ms_inspect.util.conversions import bundled_iers, ecef_to_geodetic, mjd_seconds_to_unix
from ms_inspect.util.formatting import field, normalize_spw_sel, response_envelope
from ms_inspect.util.pol_calibrators import (
    LOW_POL_FRAC_PCT,
    POL_DATA_EPOCH,
    PolCalEntry,
    effective_role_at_band,
    lookup_pol,
    pol_properties_at_freq,
)
from ms_inspect.util.selection import (
    format_spw_ranges,
    parse_spw_ids_unbounded,
    parse_spw_selection,
)

TOOL_NAME = "ms_pol_cal_conditions"

# PA-spread reference levels for the Df+QU leakage path only (any polarized or
# unknown-pol calibrator solved before Xf, circular basis).
# Reported as constants, never applied as a gate: PA coverage determines how
# well constrained a Df+QU solve is, on a continuum, and the consequence of
# thin coverage is a wider uncertainty on the D-terms, not a failure.
# Irrelevant to Xf and to zero-pol Df ('leakage_zero_pol'), which need no PA coverage.
PA_SPREAD_NRAO_RECOMMENDED_DEG = 60.0
PA_SPREAD_PRACTICAL_FLOOR_DEG = 30.0
PA_SPREAD_PROVENANCE = (
    "NRAO VLA polarisation guide recommends >=60 deg of parallactic coverage "
    "for a Df+QU solve. ~30 deg is the practical floor below which the "
    "D-term / source-QU separation becomes strongly degenerate even on a bright "
    "source. Both are reference levels on a continuum, not thresholds: see "
    "09-polcal-execution.md for the consequence at each coverage level."
)

# LOW_POL_FRAC_PCT and POL_DATA_EPOCH are re-exported from util.pol_calibrators,
# alongside effective_role_at_band which applies them.
POL_DATA_SOURCE = (
    "NRAO VLA Observing Guide Table 8.2.7 + evlapolcal/index.html (scraped March 2026)"
)


_DATA_DESC_CHUNK_ROWS = 200_000
_STANDARD_ALTAZ_MOUNTS = frozenset({"ALT-AZ", "ALTAZ", "ALT_AZ"})


@dataclass(frozen=True)
class _MountInfo:
    primary_mount: str | None
    unique_mounts: tuple[str, ...]
    non_standard_mounts: tuple[str, ...]
    is_all_equatorial: bool
    is_mixed_equatorial: bool
    is_approx_mount: bool
    warnings: tuple[str, ...]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _read_active_ddids(ms_str: str, expected_n_dd: int | None = None) -> set[int] | None:
    """Return unique DATA_DESC_IDs present in MAIN via bounded chunked reads.

    Returns None when MAIN has no rows, expected_n_dd is 0, or the column
    cannot be read as integers, signalling callers to fall back to all
    DATA_DESCRIPTION rows.
    """
    if expected_n_dd == 0:
        return None

    import numpy as _np

    valid_dds = (
        set(range(expected_n_dd)) if expected_n_dd is not None and expected_n_dd > 0 else None
    )
    active: set[int] = set()
    try:
        with open_table(ms_str) as tb:
            nrows = tb.nrows()
            if not isinstance(nrows, (int, _np.integer)) or isinstance(nrows, bool) or nrows <= 0:
                return None
            total_rows = int(nrows)
            for start in range(0, total_rows, _DATA_DESC_CHUNK_ROWS):
                n = min(_DATA_DESC_CHUNK_ROWS, total_rows - start)
                col = tb.getcol("DATA_DESC_ID", startrow=start, nrow=n)
                arr = _np.asarray(col)
                if arr.ndim == 0 or arr.size == 0 or not _np.issubdtype(arr.dtype, _np.integer):
                    return None
                active.update(int(x) for x in _np.unique(arr))
                if valid_dds is not None and valid_dds <= active:
                    break
    except Exception:
        return None
    return active or None


def _read_n_spw(ms_str: str) -> int | None:
    """Read SPECTRAL_WINDOW row count, returning None if unreadable."""
    try:
        with open_table(ms_str + "/SPECTRAL_WINDOW") as tb:
            nrows = tb.nrows()
    except Exception:
        return None
    if isinstance(nrows, Integral) and not isinstance(nrows, bool) and int(nrows) >= 0:
        return int(nrows)
    return None


def _scan_spws(msmd: object, snum: int) -> set[int] | None:
    """Return SPW IDs observed in scan snum, or None when spwsforscan is unavailable."""
    import numpy as _np

    fn = getattr(msmd, "spwsforscan", None)
    if fn is None:
        return None
    try:
        raw = fn(snum)
    except Exception:
        return None
    if isinstance(raw, _np.ndarray):
        if raw.ndim != 1:
            return None
        if raw.size > 0 and not _np.issubdtype(raw.dtype, _np.integer):
            return None
        return {int(x) for x in raw}
    if isinstance(raw, (list, tuple, set, frozenset)):
        out: set[int] = set()
        for item in raw:
            if isinstance(item, bool) or not isinstance(item, Integral):
                return None
            out.add(int(item))
        return out
    return None


def _read_band_centre_ghz(
    ms_str: str,
    *,
    selected_spws: set[int] | None = None,
    warnings: list[str] | None = None,
) -> tuple[float, list[str]]:
    """
    Return the band centre frequency in GHz across active full-Stokes science
    SPWs (falling back to active SPWs, then all SPWs if active DATA_DESC_ID
    discovery is unavailable). When `selected_spws` is provided, restrict to
    that subset with priority full_pol & selected -> active & selected -> selected.

    Avoids reading SPW 0 alone (on VLA SDMs SPW 0 is often a setup/pointing
    scan at a different band) and excludes unreferenced DATA_DESCRIPTION rows
    retained by mstransform(reindex=False).
    """
    import numpy as _np

    sel_label = format_spw_ranges(selected_spws) if selected_spws is not None else ""
    spw_call = (
        f"tb.open('{ms_str}/SPECTRAL_WINDOW') [spw='{sel_label}']"
        if selected_spws is not None
        else f"tb.open('{ms_str}/SPECTRAL_WINDOW')"
    )
    casa_calls = [
        spw_call,
        f"tb.open('{ms_str}/DATA_DESCRIPTION, POLARIZATION')",
    ]
    active_spws: set[int] | None = None
    full_pol_spws: set[int] = set()
    corr_readable = False
    try:
        with open_table(ms_str + "/DATA_DESCRIPTION") as dd_tb:
            dd_spws = [int(x) for x in dd_tb.getcol("SPECTRAL_WINDOW_ID")]
        active_ddids = _read_active_ddids(ms_str, expected_n_dd=len(dd_spws))
        if active_ddids is not None:
            casa_calls.append(f"tb.open('{ms_str}') -> unique DATA_DESC_ID")
            active_spws = set()
        try:
            from ms_inspect.util.selection import corr_codes_by_ddid

            codes_by_dd = corr_codes_by_ddid(ms_str)
            corr_readable = bool(codes_by_dd)
        except Exception:
            codes_by_dd = []
            corr_readable = False
        cross_codes = {6, 7, 10, 11}
        for ddid, spw_id in enumerate(dd_spws):
            if active_ddids is not None and ddid not in active_ddids:
                continue
            if active_spws is not None:
                active_spws.add(spw_id)
            if ddid < len(codes_by_dd) and any(int(c) in cross_codes for c in codes_by_dd[ddid]):
                full_pol_spws.add(spw_id)
    except Exception:
        active_spws = None
        full_pol_spws = set()
        corr_readable = False

    spw_medians: list[float] = []
    active_spw_medians: list[float] = []
    full_pol_medians: list[float] = []
    with open_table(ms_str + "/SPECTRAL_WINDOW") as tb:
        for sid in range(tb.nrows()):
            if selected_spws is not None and sid not in selected_spws:
                continue
            cf = _np.asarray(tb.getcell("CHAN_FREQ", sid), dtype=float)
            if cf.size == 0:
                continue
            med = float(_np.median(cf))
            spw_medians.append(med)
            if active_spws is not None and sid in active_spws:
                active_spw_medians.append(med)
            if sid in full_pol_spws:
                full_pol_medians.append(med)

    if full_pol_medians:
        chosen = full_pol_medians
    elif active_spw_medians:
        chosen = active_spw_medians
        if selected_spws is not None and warnings is not None:
            active_sel = format_spw_ranges(active_spws & selected_spws) if active_spws else ""
            if corr_readable:
                warnings.append(
                    f"Selected SpW(s) {sel_label} contain no active full-Stokes (4-corr) "
                    f"spectral windows; band_centre_ghz computed from active selected SpW(s) "
                    f"{active_sel} instead (polarization calibration requires full-Stokes)."
                )
            else:
                warnings.append(
                    f"Could not read POLARIZATION setup to verify full-Stokes status for "
                    f"selected SpW(s) {sel_label}; band_centre_ghz computed from active "
                    f"selected SpW(s) {active_sel}."
                )
    else:
        chosen = spw_medians
        if selected_spws is not None and chosen and warnings is not None:
            if active_spws is not None:
                active_ms_label = format_spw_ranges(active_spws) or "none"
                if corr_readable:
                    warnings.append(
                        f"Selected SpW(s) {sel_label} have no active rows in MAIN "
                        f"(active MS SpWs: {active_ms_label}) and no active full-Stokes "
                        "spectral windows; band_centre_ghz computed from SPECTRAL_WINDOW "
                        "metadata."
                    )
                else:
                    warnings.append(
                        f"Selected SpW(s) {sel_label} have no active rows in MAIN "
                        f"(active MS SpWs: {active_ms_label}) and POLARIZATION setup could not "
                        "be verified; band_centre_ghz computed from SPECTRAL_WINDOW metadata."
                    )
            elif corr_readable:
                warnings.append(
                    f"Selected SpW(s) {sel_label} contain no full-Stokes (4-corr) spectral "
                    "windows; band_centre_ghz computed from selected SpW(s) instead "
                    "(polarization calibration requires full-Stokes)."
                )
            else:
                warnings.append(
                    f"Could not read POLARIZATION setup to verify full-Stokes status for "
                    f"selected SpW(s) {sel_label}; band_centre_ghz computed from "
                    "SPECTRAL_WINDOW metadata."
                )

    if not chosen:
        if selected_spws is not None:
            raise ValueError(
                f"Selected SpW(s) {sel_label} have no frequency channels in SPECTRAL_WINDOW."
            )
        raise ValueError("SPECTRAL_WINDOW has no frequency channels.")
    centre_hz = float(_np.median(chosen))
    return centre_hz / 1e9, casa_calls


def _read_fields(
    ms_str: str,
    *,
    selected_spws: set[int] | None = None,
    warnings: list[str] | None = None,
) -> tuple[list[str], list[tuple[float, float]], dict[int, list[float]], list[str]]:
    """
    One msmd pass over the field table.

    Returns (field_names, coords, scan_midpoints_by_field, casa_calls) where
    coords is per-field J2000 (ra_rad, dec_rad) — (nan, nan) when unreadable —
    and scan_midpoints_by_field maps field_id to the midpoint time (MJD
    seconds) of every scan that observed it (filtered to scans intersecting
    `selected_spws` when provided).
    """
    casa_calls = [
        "msmd.fieldnames()",
        "msmd.phasecenter(field_id)",
        "msmd.scannumbers()",
        "msmd.fieldsforscan()",
        "msmd.timesforscans()",
    ]
    if selected_spws is not None:
        casa_calls.append(f"msmd.spwsforscan() [spw='{format_spw_ranges(selected_spws)}']")
    coords: list[tuple[float, float]] = []
    midpoints: dict[int, list[float]] = {}
    spwsforscan_failed: list[int] = []

    with open_msmd(ms_str) as msmd:
        names = list(msmd.fieldnames())
        for fid in range(len(names)):
            try:
                pc = msmd.phasecenter(fid)
                ra = float(pc["m0"]["value"]) % (2 * math.pi)
                dec = float(pc["m1"]["value"])
                coords.append((ra, dec))
            except Exception:
                coords.append((float("nan"), float("nan")))
            midpoints[fid] = []

        for snum in sorted(msmd.scannumbers()):
            if selected_spws is not None:
                scan_spw_set = _scan_spws(msmd, snum)
                if scan_spw_set is None:
                    spwsforscan_failed.append(int(snum))
                elif scan_spw_set.isdisjoint(selected_spws):
                    continue
            try:
                raw_times = msmd.timesforscans([snum])
                t_mid = (float(min(raw_times)) + float(max(raw_times))) / 2.0
                for fid in msmd.fieldsforscan(snum):
                    midpoints.setdefault(int(fid), []).append(t_mid)
            except Exception:
                continue

    if spwsforscan_failed and warnings is not None:
        warnings.append(
            f"msmd.spwsforscan() unavailable for {len(spwsforscan_failed)} scan(s); "
            "included those scans unfiltered for PA-spread computation."
        )

    return names, coords, midpoints, casa_calls


def _read_array_centre(ms_str: str) -> tuple[float, float, float, list[str]]:
    """Return (lat_deg, lon_deg, height_m, casa_calls)."""
    casa_calls = [f"tb.open('{ms_str}/ANTENNA')", "tb.getcol(POSITION)"]
    with open_table(ms_str + "/ANTENNA") as tb:
        positions = tb.getcol("POSITION")  # [3, n_ant]
    mean_x = float(positions[0].mean())
    mean_y = float(positions[1].mean())
    mean_z = float(positions[2].mean())
    lat, lon, height = ecef_to_geodetic(mean_x, mean_y, mean_z)
    return lat, lon, height, casa_calls


def _read_mount_types(ms_str: str) -> list[str]:
    """Read active ANTENNA.MOUNT strings, ignoring FLAG_ROW == True rows when possible."""
    import numpy as _np

    try:
        with open_table(ms_str + "/ANTENNA") as tb:
            raw = tb.getcol("MOUNT")
            entries: list[str] = []
            for item in raw:
                if isinstance(item, bytes):
                    entries.append(item.decode("utf-8", errors="replace").strip())
                elif isinstance(item, str):
                    entries.append(item.strip())
                else:
                    entries.append("")
            if not any(entries):
                return []
            try:
                raw_flags = tb.getcol("FLAG_ROW")
                flag_arr = _np.asarray(raw_flags)
                use_flags = (
                    flag_arr.ndim == 1
                    and flag_arr.size == len(entries)
                    and _np.issubdtype(flag_arr.dtype, _np.bool_)
                )
            except Exception:
                use_flags = False
    except Exception:
        return []

    if use_flags:
        unflagged = [m for m, fl in zip(entries, flag_arr, strict=True) if not bool(fl) and m]
        if unflagged:
            return unflagged
    return [m for m in entries if m]


def _is_equatorial_mount(mount_upper: str) -> bool:
    """Return True for equatorial mount strings (e.g. 'EQUATORIAL', 'EQUATORIAL+...')."""
    return mount_upper.startswith("EQUATORIAL")


def _classify_mounts(raw_mounts: list[str]) -> _MountInfo:
    """Classify normalized ANTENNA.MOUNT values and produce any mount warnings."""
    mounts = [m.upper().strip() for m in raw_mounts if isinstance(m, str) and m.strip()]
    if not mounts:
        return _MountInfo(
            primary_mount=None,
            unique_mounts=(),
            non_standard_mounts=(),
            is_all_equatorial=False,
            is_mixed_equatorial=False,
            is_approx_mount=False,
            warnings=(),
        )

    unique_mounts = tuple(sorted(set(mounts)))
    eq_count = sum(1 for m in mounts if _is_equatorial_mount(m))
    non_std = tuple(
        m for m in unique_mounts if not _is_equatorial_mount(m) and m not in _STANDARD_ALTAZ_MOUNTS
    )

    if eq_count == len(mounts):
        primary = unique_mounts[0]
        return _MountInfo(
            primary_mount=primary,
            unique_mounts=unique_mounts,
            non_standard_mounts=(),
            is_all_equatorial=True,
            is_mixed_equatorial=False,
            is_approx_mount=False,
            warnings=(
                f"Equatorial mount detected ({primary}): antenna feeds do not rotate "
                "with hour angle, so effective pa_spread_deg is 0.0 deg for all fields. "
                "Df+QU is degenerate on equatorial mounts; use an unpolarized leakage "
                "calibrator (poltype='Df') if available.",
            ),
        )

    if eq_count > 0:
        extra = (
            f" Non-standard rotating mounts ({', '.join(non_std)}) also differ from "
            "simple Alt-Az sky-frame PA."
            if non_std
            else ""
        )
        return _MountInfo(
            primary_mount=unique_mounts[0],
            unique_mounts=unique_mounts,
            non_standard_mounts=non_std,
            is_all_equatorial=False,
            is_mixed_equatorial=True,
            is_approx_mount=bool(non_std),
            warnings=(
                f"Mixed antenna mount types detected ({', '.join(unique_mounts)}; "
                f"{eq_count}/{len(mounts)} equatorial): equatorial antennas experience "
                "0.0 deg feed PA rotation while non-equatorial antennas rotate. "
                "Reported pa_spread_deg reflects sky-frame spin-2 PA rotation for "
                f"non-equatorial antennas only.{extra}",
            ),
        )

    if non_std:
        return _MountInfo(
            primary_mount=unique_mounts[0],
            unique_mounts=unique_mounts,
            non_standard_mounts=non_std,
            is_all_equatorial=False,
            is_mixed_equatorial=False,
            is_approx_mount=True,
            warnings=(
                f"Non-standard antenna mount type(s) detected ({', '.join(non_std)}): "
                "sky-frame spin-2 PA spread is an approximation because true feed "
                "rotation differs from simple Alt-Az geometry (e.g. Nasmyth/BWG adds "
                "elevation coupling; X-Y follows X-Y mount kinematics).",
            ),
        )

    return _MountInfo(
        primary_mount=unique_mounts[0],
        unique_mounts=unique_mounts,
        non_standard_mounts=(),
        is_all_equatorial=False,
        is_mixed_equatorial=False,
        is_approx_mount=False,
        warnings=(),
    )


def _is_finite_float(value: object) -> bool:
    """Return True if value converts to a finite float (rejecting bool, NaN, inf)."""
    if isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False


def _spin2_pa_span_deg(pa_values_deg: list[float]) -> float:
    """Effective spin-2 parallactic-angle span in degrees (modulo 180 deg).

    Linear polarization rotates as exp(+-2i * chi), so parallactic angles
    separated by 180 deg yield identical instrumental-frame (Q, U) orientation
    and zero leverage for separating D-terms from source polarization in Df+QU.
    Doubling angles maps the 180-deg spin-2 circle onto 360 deg, so half the
    minimum enclosing circular arc of 2*chi gives the effective spread in [0, 180).
    """
    return 0.5 * circular_span_deg([2.0 * p for p in pa_values_deg])


def _pa_spread_deg(
    ra_rad: float,
    dec_rad: float,
    t_mid_mjd_s_list: list[float],
    lat_deg: float,
    lon_deg: float,
    *,
    equatorial: bool = False,
) -> float | None:
    """
    Compute the effective spin-2 parallactic-angle spread in degrees across scan midpoints.

    Returns None if coordinates or array location are non-finite or fewer than
    2 valid scan times can be evaluated. Returns 0.0 for equatorial mounts
    (feeds do not rotate with hour angle) when >= 2 valid scan times exist.
    Uses bundled IERS tables so offline dates require no network access.
    """
    if not all(_is_finite_float(x) for x in (ra_rad, dec_rad, lat_deg, lon_deg)):
        return None

    if equatorial:
        valid_times = sum(1 for t in t_mid_mjd_s_list if _is_finite_float(t))
        return 0.0 if valid_times >= 2 else None

    import astropy.units as u
    from astropy.time import Time

    pa_values: list[float] = []
    lat_rad = math.radians(lat_deg)

    with bundled_iers():
        for t_mjd_s in t_mid_mjd_s_list:
            if not _is_finite_float(t_mjd_s):
                continue
            try:
                t_unix = mjd_seconds_to_unix(float(t_mjd_s))
                t = Time(t_unix, format="unix", scale="utc")
                lst = t.sidereal_time("apparent", lon_deg * u.deg, model="IAU2000B")
                ha_rad = float(lst.rad) - ra_rad
                pa_sky = math.degrees(
                    math.atan2(
                        math.cos(lat_rad) * math.sin(ha_rad),
                        math.sin(lat_rad) * math.cos(dec_rad)
                        - math.cos(lat_rad) * math.sin(dec_rad) * math.cos(ha_rad),
                    )
                )
                if math.isfinite(pa_sky):
                    pa_values.append(pa_sky)
            except Exception:
                continue

    if len(pa_values) < 2:
        return None
    return _spin2_pa_span_deg(pa_values)


def _df_poltype_from_source_knowledge(role_at_band: str) -> tuple[str | None, str]:
    """
    Which Df poltype the leakage source's *polarisation knowledge* implies.

    Derived from source knowledge only, never from PA coverage: coverage
    determines how well constrained a Df+QU solve is, not which poltype applies.
    Returns (poltype | None, basis string) — the basis is the checkable reason.
    """
    if role_at_band == "leakage_zero_pol":
        return "Df", (
            f"leakage source has fractional polarisation < {LOW_POL_FRAC_PCT}% at the "
            "observed band (effective_role_at_band='leakage_zero_pol'), so its Q and U "
            "are known to be ~0 and need not be solved for"
        )
    if role_at_band in ("angle_known_pol", "known_pol"):
        return "Df+QU", (
            "leakage source is polarized at the observed band "
            f"(effective_role_at_band='{role_at_band}'); before Xf removes the "
            "instrumental R-L phase offset X_0, solving D-terms on a polarized "
            "source requires poltype='Df+QU' (circular basis, with PA coverage) "
            "so apparent (Q', U') is solved jointly with the D-terms rather than "
            "leaking into D"
        )
    if role_at_band == "unknown":
        return "Df+QU", (
            "leakage source polarisation is not known at the observed band "
            "(effective_role_at_band='unknown'), so Q and U must be solved jointly "
            "with the D-terms; see pa_spread_deg for how well constrained that is"
        )
    return None, f"unrecognised effective_role_at_band='{role_at_band}'"


# ---------------------------------------------------------------------------
# Main tool entry point
# ---------------------------------------------------------------------------


def run(ms_path: str, spw: str = "") -> dict:
    """
    Measure the polarisation-calibration conditions of this dataset.

    Inputs:
        ms_path: Path to the Measurement Set.
        spw:     Whole-SpW CASA selection ('' = all; ':' channel specs rejected).

    Returns:
        Standard response envelope with data fields:
          spw, band_centre_ghz, pol_angle_calibrator, leakage_calibrator,
          leakage_cal_candidates, recommended_df_poltype,
          recommended_df_poltype_basis, pa_spread_reference_levels,
          pol_cal_data_epoch, pol_cal_data_source.
    """
    spw = normalize_spw_sel(spw).strip()
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []

    selected_spws: set[int] | None = None
    if spw:
        try:
            unbounded = parse_spw_ids_unbounded(spw, channels="reject")
            n_spw = _read_n_spw(ms_str)
            if n_spw is not None:
                parsed = parse_spw_selection(spw, n_spw, channels="reject", strict_bounds=True)
                selected_spws = None if unbounded is None else set(parsed)
            else:
                selected_spws = None if unbounded is None else set(unbounded)
        except ValueError as exc:
            raise ComputationError(str(exc), ms_path=ms_path) from exc
        if selected_spws is None:
            casa_calls.append(f"spw='{spw}' (all SpWs)")

    # --- Band centre frequency ---
    try:
        if selected_spws is None:
            band_ghz, bw_calls = _read_band_centre_ghz(ms_str)
        else:
            band_ghz, bw_calls = _read_band_centre_ghz(
                ms_str, selected_spws=selected_spws, warnings=warnings
            )
        casa_calls.extend(bw_calls)
        band_ghz_field = field(round(band_ghz, 4), flag="COMPLETE")
    except Exception as e:
        warnings.append(f"Could not read band centre frequency: {e}")
        band_ghz = float("nan")
        band_ghz_field = field(None, flag="UNAVAILABLE", note=str(e))

    # --- Fields, coordinates, scan midpoints, array centre ---
    if selected_spws is None:
        field_names, field_coords, scan_midpoints, fld_calls = _read_fields(ms_str)
    else:
        field_names, field_coords, scan_midpoints, fld_calls = _read_fields(
            ms_str, selected_spws=selected_spws, warnings=warnings
        )
        if not any(scan_midpoints.values()):
            warnings.append(
                f"No scans observed any of the selected SpW(s) {spw!r}; "
                "calibrator identification and PA spreads are unavailable for this selection."
            )
    casa_calls.extend(fld_calls)
    field_ids = list(range(len(field_names)))

    lat, lon, _height, arr_calls = _read_array_centre(ms_str)
    casa_calls.extend(arr_calls)

    raw_mounts = _read_mount_types(ms_str)
    if raw_mounts:
        casa_calls.append("tb.getcol(MOUNT)")
    mount_info = _classify_mounts(raw_mounts)
    warnings.extend(mount_info.warnings)

    # --- Read per-field intents once (for angle-cal ranking and intent fallback) ---
    field_intents: dict[int, set[str]] = {}
    try:
        with open_msmd(ms_str) as msmd:
            casa_calls.append("msmd.intentsforfield()")
            for fid in field_ids:
                try:
                    field_intents[fid] = set(msmd.intentsforfield(fid))
                except Exception:
                    field_intents[fid] = set()
    except Exception:
        field_intents = {fid: set() for fid in field_ids}

    # --- Match observed fields against pol calibrator catalogue ---
    # Skip 0-scan unobserved FIELD rows (VLA SDMs routinely keep unused FIELD
    # entries; picking one would mask an observed pol calibrator or fail solve).
    angle_cal_entry: PolCalEntry | None = None
    angle_cal_name: str | None = None
    angle_cal_field_id: int | None = None
    angle_cal_rank: tuple | None = None

    leakage_cal_entry: PolCalEntry | None = None
    leakage_cal_field_id: int | None = None
    leakage_cal_name: str | None = None

    for fid, fname in zip(field_ids, field_names, strict=False):
        n_field_scans = len(scan_midpoints.get(fid, []))
        if n_field_scans == 0:
            continue
        entry = lookup_pol(fname)
        if entry is None:
            continue
        if "angle" in entry.role:
            entry_props = (
                pol_properties_at_freq(entry, band_ghz) if math.isfinite(band_ghz) else None
            )
            entry_has_angle = entry_props is not None and entry_props.pol_angle_deg is not None
            intents = field_intents.get(fid, set())
            has_pol_angle_intent = any("POL_ANGLE" in i for i in intents)
            rank = (
                1 if entry_has_angle else 0,
                -ord(entry.category[0]) if entry.category else -ord("Z"),
                1 if has_pol_angle_intent else 0,
                1 if entry.stable_pa else 0,
                1 if entry.variability_note is None else 0,
                n_field_scans,
            )
            if angle_cal_rank is None or rank > angle_cal_rank:
                angle_cal_entry = entry
                angle_cal_name = fname
                angle_cal_field_id = fid
                angle_cal_rank = rank
        # A *dedicated* leakage calibrator only: role carries "leakage" and not
        # "angle". Every Category A angle standard also lists "leakage", so
        # accepting the first role match promotes 3C286 the moment it precedes
        # the real leakage cal in field order, which is what happened on
        # a mosaic MS (3C286 at field 0, 3C84 at field 9).
        if "leakage" in entry.role and "angle" not in entry.role and leakage_cal_entry is None:
            leakage_cal_entry = entry
            leakage_cal_field_id = fid
            leakage_cal_name = fname

    # Do NOT auto-promote the angle cal to leakage cal even if its catalogue
    # role includes "leakage". 3C286 and 3C138 are bookend-observed (1-2 scans)
    # so their PA spread is almost always thin, and solving Df before Xf on a
    # polarized source leaks the uncalibrated R-L phase offset into D-terms.
    # The reported leakage calibrator is the separately identified source;
    # every field's PA spread is enumerated in leakage_cal_candidates
    # regardless, for the skill to choose from.

    # --- Fallback: use scan intents when catalogue loop found no angle or dedicated leakage cal ---
    # msmd.intentsforfield() returns the complete intent set for a field, populated
    # even when per-scan STATE-ID linkage is broken.
    if angle_cal_entry is None:
        for fid, fname in zip(field_ids, field_names, strict=False):
            if len(scan_midpoints.get(fid, [])) == 0:
                continue
            intents = field_intents.get(fid, set())
            if not intents or not any("POL_ANGLE" in i for i in intents):
                continue
            entry = lookup_pol(fname)
            if entry is not None and "angle" in entry.role:
                angle_cal_entry = entry
                angle_cal_name = fname
                angle_cal_field_id = fid
                break
            if entry is not None:
                warnings.append(
                    f"Field '{fname}' has CALIBRATE_POL_ANGLE intent and is catalogued as "
                    f"{entry.b1950_name} (category {entry.category}, role={entry.role}), "
                    "which is not a pol-angle standard — pol angle properties unavailable."
                )
            else:
                warnings.append(
                    f"Field '{fname}' has CALIBRATE_POL_ANGLE intent but is not in "
                    "the pol calibrator catalogue — pol angle properties unavailable."
                )

    if leakage_cal_field_id is None:
        leakage_intent_fields = [
            (fid, fname, field_intents.get(fid, set()))
            for fid, fname in zip(field_ids, field_names, strict=False)
            if len(scan_midpoints.get(fid, [])) > 0
            and any("POL_LEAKAGE" in i for i in field_intents.get(fid, set()))
        ]
        if leakage_intent_fields:
            chosen_leak = next(
                (
                    (fid, fname)
                    for fid, fname, intents in leakage_intent_fields
                    if fid != angle_cal_field_id and not any("POL_ANGLE" in i for i in intents)
                ),
                (leakage_intent_fields[0][0], leakage_intent_fields[0][1]),
            )
            leakage_cal_field_id, leakage_cal_name = chosen_leak
            entry = lookup_pol(leakage_cal_name)
            if entry is not None:
                leakage_cal_entry = entry
                warnings.append(
                    f"Leakage calibrator '{leakage_cal_name}' identified from "
                    f"CALIBRATE_POL_LEAKAGE intent (catalogued as {entry.b1950_name}, "
                    f"category {entry.category})."
                )
            else:
                warnings.append(
                    f"Leakage calibrator '{leakage_cal_name}' identified from "
                    "CALIBRATE_POL_LEAKAGE intent; not in catalogue — using PA spread "
                    "from scan times only."
                )

    # --- Pol properties of the angle calibrator at the observed frequency ---
    angle_frac_field = field(None, flag="UNAVAILABLE")
    angle_pa_field = field(None, flag="UNAVAILABLE")
    angle_stable_pa = False
    variability_warn: str | None = None

    if angle_cal_entry is not None and math.isfinite(band_ghz):
        props = pol_properties_at_freq(angle_cal_entry, band_ghz, epoch=POL_DATA_EPOCH)
        if props is not None:
            frac_flag = "INFERRED" if props.frac_pol_upper_limit else "COMPLETE"
            angle_frac_field = field(
                round(props.frac_pol_pct, 2) if props.frac_pol_pct is not None else None,
                flag=frac_flag,
                note="Upper limit only" if props.frac_pol_upper_limit else None,
            )
            pa_flag = "COMPLETE" if props.pol_angle_deg is not None else "UNAVAILABLE"
            angle_pa_field = field(
                round(props.pol_angle_deg, 1) if props.pol_angle_deg is not None else None,
                flag=pa_flag,
                note="PA unstable or unmeasurable at this frequency"
                if props.pol_angle_deg is None
                else None,
            )
        else:
            angle_frac_field = field(
                None,
                flag="UNAVAILABLE",
                note=(
                    f"Frequency {band_ghz:.2f} GHz out of tabulated range for "
                    f"{angle_cal_entry.b1950_name}"
                ),
            )

        angle_stable_pa = angle_cal_entry.stable_pa
        if angle_cal_entry.variability_note:
            variability_warn = angle_cal_entry.variability_note
            warnings.append(
                f"Pol angle calibrator {angle_cal_entry.b1950_name}: "
                f"{angle_cal_entry.variability_note}"
            )

    # --- PA spread for every field, ranked, changing nothing ---
    # Enumerated unconditionally: the identified leakage cal is one row among
    # them, marked as such. Selecting a leakage calibrator is the skill's call.
    candidates: list[dict] = []
    for fid, fname in zip(field_ids, field_names, strict=False):
        t_mids = scan_midpoints.get(fid, [])
        ra_c, dec_c = field_coords[fid] if fid < len(field_coords) else (float("nan"), float("nan"))
        spread_c: float | None = None
        if t_mids and math.isfinite(ra_c) and math.isfinite(dec_c):
            try:
                spread_c = _pa_spread_deg(
                    ra_c,
                    dec_c,
                    t_mids,
                    lat,
                    lon,
                    equatorial=mount_info.is_all_equatorial,
                )
            except Exception as e:
                warnings.append(f"PA spread computation failed for field '{fname}': {e}")
        cat_entry = lookup_pol(fname)
        candidates.append(
            {
                "field_id": fid,
                "name": fname,
                "pa_spread_deg": round(spread_c, 2) if spread_c is not None else None,
                "n_scans": len(t_mids),
                "effective_role_at_band": effective_role_at_band(cat_entry, band_ghz),
                "in_pol_catalogue": cat_entry is not None,
                "is_identified_leakage_cal": fid == leakage_cal_field_id,
                "is_identified_angle_cal": fid == angle_cal_field_id,
            }
        )
    # Rank by PA spread, most coverage first; fields with no computable spread last.
    candidates.sort(key=lambda c: (c["pa_spread_deg"] is None, -(c["pa_spread_deg"] or 0.0)))

    # --- The identified leakage calibrator's own numbers ---
    leakage_row = next((c for c in candidates if c["is_identified_leakage_cal"]), None)
    pa_spread_val = leakage_row["pa_spread_deg"] if leakage_row else None
    n_cal_scans = leakage_row["n_scans"] if leakage_row else 0

    leakage_role_at_band = effective_role_at_band(leakage_cal_entry, band_ghz)

    if pa_spread_val is not None:
        if mount_info.is_all_equatorial:
            pa_spread_field = field(
                pa_spread_val,
                flag="COMPLETE",
                note=(
                    f"Equatorial mount ({mount_info.primary_mount}): feed parallactic "
                    "angle does not rotate with hour angle (0.0 deg)"
                ),
            )
        elif mount_info.is_mixed_equatorial:
            pa_spread_field = field(
                pa_spread_val,
                flag="PARTIAL",
                note=(
                    f"Mixed mount array ({', '.join(mount_info.unique_mounts)}): "
                    "sky-frame spin-2 PA spread applies only to non-equatorial antennas"
                ),
            )
        elif mount_info.is_approx_mount:
            pa_spread_field = field(
                pa_spread_val,
                flag="INFERRED",
                note=(
                    "Approximate sky-frame spin-2 PA spread for non-standard mount(s) "
                    f"({', '.join(mount_info.non_standard_mounts)}); true feed rotation "
                    "may differ from simple Alt-Az"
                ),
            )
        else:
            pa_spread_field = field(pa_spread_val, flag="COMPLETE")
    else:
        pa_spread_field = field(
            None,
            flag="UNAVAILABLE",
            note=(
                "No leakage calibrator identified, fewer than two scans on it, "
                "or its coordinates are invalid"
            ),
        )

    if mount_info.is_all_equatorial:
        pa_spread_note = (
            f"Equatorial mount ({mount_info.primary_mount}): antenna feeds do not rotate "
            "with hour angle, so effective PA spread is 0.0 deg. "
            "PA spread bears on the Df+QU leakage path only (any polarized or "
            "unknown-pol calibrator solved before Xf, circular basis); for a zero-pol "
            "source ('leakage_zero_pol', Q=U=0) Df needs no PA spread."
        )
    else:
        pa_spread_note = (
            "Effective spin-2 (modulo 180 deg) parallactic-angle span "
            "0.5 * circular_span(2 * PA) computed from astropy sky-frame PA; "
            "CASA feed-frame differs by -90 deg for ALT-AZ mounts "
            "but delta is identical in both conventions. "
            "PA spread bears on the Df+QU leakage path only (any polarized "
            "or unknown-pol calibrator solved before Xf, circular basis); "
            "for a zero-pol source ('leakage_zero_pol', Q=U=0) Df needs no "
            "PA spread."
        )

    # --- Df poltype, from source knowledge only ---
    if leakage_cal_field_id is None:
        recommended_df_poltype = None
        recommended_df_poltype_basis = (
            "no leakage calibrator identified from the catalogue or from "
            "CALIBRATE_POL_LEAKAGE intents; see leakage_cal_candidates"
        )
    else:
        recommended_df_poltype, recommended_df_poltype_basis = _df_poltype_from_source_knowledge(
            leakage_role_at_band
        )

    data = {
        "spw": spw,
        "band_centre_ghz": band_ghz_field,
        "pol_angle_calibrator": {
            "available": angle_cal_entry is not None,
            "field_id": angle_cal_field_id,
            "field_name": angle_cal_name,
            "source": angle_cal_entry.b1950_name if angle_cal_entry else None,
            "j2000": angle_cal_entry.j2000_name if angle_cal_entry else None,
            "category": angle_cal_entry.category if angle_cal_entry else None,
            "frac_pol_pct": angle_frac_field,
            "pol_angle_deg": angle_pa_field,
            "stable_pa": angle_stable_pa,
            "variability_warning": variability_warn,
        },
        "leakage_calibrator": {
            "available": leakage_cal_field_id is not None,
            "field_id": leakage_cal_field_id,
            "source": leakage_cal_name,
            "category": leakage_cal_entry.category if leakage_cal_entry else None,
            "effective_role_at_band": leakage_role_at_band,
            "low_pol_frac_pct": LOW_POL_FRAC_PCT,
            "pa_spread_deg": pa_spread_field,
            "pa_spread_note": pa_spread_note,
            "n_calibrator_scans": n_cal_scans,
        },
        "leakage_cal_candidates": candidates,
        "recommended_df_poltype": recommended_df_poltype,
        "recommended_df_poltype_basis": recommended_df_poltype_basis,
        "pa_spread_reference_levels": {
            "nrao_recommended_deg": PA_SPREAD_NRAO_RECOMMENDED_DEG,
            "practical_floor_deg": PA_SPREAD_PRACTICAL_FLOOR_DEG,
            "applies_to": "Df+QU leakage solve (polarized or unknown-pol before Xf)",
            "provenance": PA_SPREAD_PROVENANCE,
        },
        "pol_cal_data_epoch": POL_DATA_EPOCH,
        "pol_cal_data_source": POL_DATA_SOURCE,
    }

    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data=data,
        warnings=warnings,
        casa_calls=casa_calls,
    )
