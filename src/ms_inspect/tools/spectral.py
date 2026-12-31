"""
tools/spectral.py — ms_spectral_window_list and ms_correlator_config

Layer 1, Tools 5 & 6.

ms_spectral_window_list: Frequency and channel structure of each SpW.
ms_correlator_config:    Dump time and polarization basis summary.

CASA access:
  msmd.nspw(), msmd.chanfreqs(), msmd.chanwidths(), msmd.bandwidths()
  tb → POLARIZATION, DATA_DESCRIPTION subtables
  msmd.timesforscans()
"""

from __future__ import annotations

import numpy as np

from ms_inspect.util.casa_context import open_msmd, open_table, validate_ms_path, validate_subtable
from ms_inspect.util.conversions import (
    corr_codes_to_labels,
    hz_to_human,
    is_full_stokes,
    polarization_basis,
)
from ms_inspect.util.formatting import field, response_envelope
from ms_inspect.util.science_spw import NoScienceSpwError, select_science_spws
from ms_inspect.util.selection import format_spw_ranges
from ms_inspect.util.telescope import resolve_telescope

TOOL_SPW = "ms_spectral_window_list"
TOOL_CORR = "ms_correlator_config"

_DATA_DESC_CHUNK_ROWS = 200_000


def _read_spw_names(ms_path_str: str) -> dict[int, str]:
    """Read SPECTRAL_WINDOW.NAME per SpW (used for ALMA receiver-band parsing)."""
    try:
        with open_table(ms_path_str + "/SPECTRAL_WINDOW") as tb:
            return {i: str(n).strip() for i, n in enumerate(tb.getcol("NAME"))}
    except Exception:
        return {}


def _read_active_ddids(ms_str: str, expected_n_dd: int | None = None) -> set[int] | None:
    """Return unique DATA_DESC_IDs present in MAIN via bounded chunked reads.

    Returns None when MAIN has no rows, expected_n_dd is 0, or the column
    cannot be read as integers, signalling callers to fall back to all
    DATA_DESCRIPTION rows.
    """
    if expected_n_dd == 0:
        return None

    valid_dds = (
        set(range(expected_n_dd)) if expected_n_dd is not None and expected_n_dd > 0 else None
    )
    active: set[int] = set()
    try:
        with open_table(ms_str) as tb:
            nrows = tb.nrows()
            if not isinstance(nrows, (int, np.integer)) or isinstance(nrows, bool) or nrows <= 0:
                return None
            total_rows = int(nrows)
            for start in range(0, total_rows, _DATA_DESC_CHUNK_ROWS):
                n = min(_DATA_DESC_CHUNK_ROWS, total_rows - start)
                col = tb.getcol("DATA_DESC_ID", startrow=start, nrow=n)
                arr = np.asarray(col)
                if arr.ndim == 0 or arr.size == 0 or not np.issubdtype(arr.dtype, np.integer):
                    return None
                active.update(int(x) for x in np.unique(arr))
                if valid_dds is not None and valid_dds <= active:
                    break
    except Exception:
        return None
    return active or None


def _read_polarization_table(ms_path_str: str) -> tuple[dict[int, list[int]], list[str]]:
    """
    Read POLARIZATION subtable.
    Returns:
        pol_id_to_codes: {pol_id: [corr_type_int, ...]}
        casa_calls:      list of CASA call strings for provenance
    """
    casa_calls = [f"tb.open('{ms_path_str}/POLARIZATION')"]
    pol_id_to_codes: dict[int, list[int]] = {}

    with open_table(ms_path_str + "/POLARIZATION") as tb:
        n_rows = tb.nrows()
        for row in range(n_rows):
            corr_types = tb.getcell("CORR_TYPE", row)
            pol_id_to_codes[row] = list(corr_types)

    return pol_id_to_codes, casa_calls


def _read_data_description_table(ms_path_str: str) -> tuple[dict[int, tuple[int, int]], list[str]]:
    """
    Read DATA_DESCRIPTION subtable.
    Returns:
        dd_to_spw_pol: {dd_id: (spw_id, pol_id)}
        casa_calls
    """
    casa_calls = [f"tb.open('{ms_path_str}/DATA_DESCRIPTION')"]
    dd_to_spw_pol: dict[int, tuple[int, int]] = {}

    with open_table(ms_path_str + "/DATA_DESCRIPTION") as tb:
        spw_ids = tb.getcol("SPECTRAL_WINDOW_ID")
        pol_ids = tb.getcol("POLARIZATION_ID")
        for dd_id, (spw_id, pol_id) in enumerate(zip(spw_ids, pol_ids, strict=False)):
            dd_to_spw_pol[dd_id] = (int(spw_id), int(pol_id))

    return dd_to_spw_pol, casa_calls


def run_spectral_window_list(ms_path: str) -> dict:
    """
    Return frequency and channel structure for all spectral windows.
    """
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []

    profile = resolve_telescope(ms_str)
    spw_names = _read_spw_names(ms_str)

    # Read polarization and data_description tables
    validate_subtable(p, "POLARIZATION")
    validate_subtable(p, "DATA_DESCRIPTION")

    pol_id_to_codes, pol_calls = _read_polarization_table(ms_str)
    dd_to_spw_pol, dd_calls = _read_data_description_table(ms_str)
    casa_calls.extend(pol_calls + dd_calls)

    active_ddids = _read_active_ddids(ms_str, expected_n_dd=len(dd_to_spw_pol))
    if active_ddids is not None:
        casa_calls.append(f"tb.open('{ms_str}') -> unique DATA_DESC_ID")

    # Build spw_id → pol_id mapping, preferring active DDIDs when available.
    spw_to_pol: dict[int, int] = {}
    if active_ddids is not None:
        for dd_id, (spw_id, pol_id) in dd_to_spw_pol.items():
            if dd_id in active_ddids and spw_id not in spw_to_pol:
                spw_to_pol[spw_id] = pol_id
    for _dd_id, (spw_id, pol_id) in dd_to_spw_pol.items():
        if spw_id not in spw_to_pol:
            spw_to_pol[spw_id] = pol_id

    with open_msmd(ms_str) as msmd:
        casa_calls.append("msmd.open()")
        n_spw = msmd.nspw()
        casa_calls.append("msmd.nspw()")

        active_spws: set[int] | None = None
        if active_ddids is not None:
            active_spws_found = {
                spw_id
                for dd_id, (spw_id, _) in dd_to_spw_pol.items()
                if dd_id in active_ddids and 0 <= spw_id < n_spw
            }
            if active_spws_found:
                active_spws = active_spws_found
            else:
                warnings.append(
                    "MAIN DATA_DESC_ID values did not match any valid DATA_DESCRIPTION "
                    "spectral window; falling back to all spectral windows."
                )

        spws_out: list[dict] = []
        intents_per_spw: dict[int, list[str]] = {}
        n_chan_per_spw: dict[int, int] = {}

        for spw_id in range(n_spw):
            chan_freqs = np.asarray(msmd.chanfreqs(spw_id))  # Hz
            chan_widths = np.asarray(msmd.chanwidths(spw_id))  # Hz (signed)
            n_chan = len(chan_freqs)

            casa_calls.append(f"msmd.chanfreqs({spw_id}), msmd.chanwidths({spw_id})")

            n_chan_per_spw[spw_id] = n_chan
            # Intents drive the science-window selection below. An MS with no
            # STATE table raises here; that is a legitimate state, and the
            # selection falls back to structure and says so.
            try:
                intents_per_spw[spw_id] = sorted(msmd.intentsforspw(spw_id))
            except Exception:
                intents_per_spw[spw_id] = []

            # Channel widths: take absolute value (can be negative = decreasing freq)
            abs_widths = np.abs(chan_widths)

            # Detect non-uniform channel widths
            width_uniform = bool(np.allclose(abs_widths, abs_widths[0], rtol=1e-3))
            chan_width_hz = float(abs_widths[0])

            freq_min = float(chan_freqs.min())
            freq_max = float(chan_freqs.max())
            freq_centre = float(chan_freqs.mean())
            total_bw = float(abs_widths.sum())

            spw_name = (spw_names.get(spw_id) or "").strip() or None
            band_name = profile.band_label(freq_centre, spw_name) if profile else None
            band_flag = "COMPLETE" if (profile and band_name) else "UNAVAILABLE"

            # Single-channel SpW (frequency-averaged)
            if n_chan == 1:
                warnings.append(
                    f"SpW {spw_id} has only 1 channel ({hz_to_human(freq_centre)}). "
                    "This is a frequency-averaged SpW — per-channel bandpass calibration is not possible."
                )

            # Correlations for this SpW
            pol_id = spw_to_pol.get(spw_id)
            if pol_id is not None and pol_id in pol_id_to_codes:
                codes = pol_id_to_codes[pol_id]
                labels = corr_codes_to_labels(codes)
                corr_field = field(labels, flag="COMPLETE")
            else:
                labels = []
                corr_field = field(
                    None, flag="UNAVAILABLE", note=f"No DATA_DESCRIPTION row maps to SpW {spw_id}"
                )

            record: dict = {
                "spw_id": spw_id,
                "spw_name": spw_name,
                "centre_freq_hz": field(round(freq_centre, 2)),
                "centre_freq_human": hz_to_human(freq_centre),
                "freq_min_hz": field(round(freq_min, 2)),
                "freq_max_hz": field(round(freq_max, 2)),
                "total_bw_hz": field(round(total_bw, 2)),
                "total_bw_human": hz_to_human(total_bw),
                "n_channels": field(n_chan),
                "channel_width_hz": field(round(chan_width_hz, 2)),
                "channel_width_human": hz_to_human(chan_width_hz),
                "channel_width_uniform": width_uniform,
                "correlations": corr_field,
                "band_name": field(
                    band_name, flag=band_flag, note=None if profile else "Telescope unknown"
                ),
                "has_data": (active_spws is None) or (spw_id in active_spws),
            }

            if not width_uniform:
                warnings.append(
                    f"SpW {spw_id} has non-uniform channel widths "
                    f"(min {hz_to_human(float(abs_widths.min()))}, "
                    f"max {hz_to_human(float(abs_widths.max()))}). "
                    "This is unusual — verify the data origin."
                )
                record["channel_width_hz"] = field(
                    round(chan_width_hz, 2),
                    flag="PARTIAL",
                    note="Non-uniform widths; value is width of first channel",
                )

            spws_out.append(record)

    # Which windows may appear in the suggested calibration strings.
    #
    # ALMA only. Offering every window here is actively harmful: on a real Band 6
    # dataset the 56 windows include 32 water-vapour windows, 8 pointing windows
    # and 8 atmospheric windows, and the pointing ones are indistinguishable from
    # science windows on every measure except intent. Pasting the unrestricted
    # string into bandpass or gaincal solves on all of them.
    science_selection: dict | None = None
    suggest_spws: set[int] | None = None
    if profile and profile.canonical == "ALMA":
        try:
            sel = select_science_spws(
                n_chan=n_chan_per_spw,
                intents_per_spw=intents_per_spw,
                spw_names={k: (v or "").strip() for k, v in spw_names.items()},
                spws_with_data={s for s, _ in dd_to_spw_pol.values()},
            )
            suggest_spws = set(sel.science)
            science_selection = sel.as_dict()
            warnings.extend(sel.warnings)
        except NoScienceSpwError as exc:
            # Keep the listing useful, but do not let the strings look trustworthy.
            warnings.append(
                f"SCIENCE WINDOW SELECTION FAILED — the suggested channel strings "
                f"below cover EVERY spectral window, including water-vapour, "
                f"pointing and atmospheric windows. Do not paste them into "
                f"bandpass or gaincal without checking. Reason: {exc}"
            )
            science_selection = {"error": str(exc)}

    spw_id_list = [r["spw_id"] for r in spws_out]
    if active_spws is not None:
        inactive_spws = sorted(set(spw_id_list) - active_spws)
        if inactive_spws:
            warnings.append(
                f"SpW(s) {format_spw_ranges(inactive_spws)} have no rows in MAIN "
                "(has_data=False, e.g. from mstransform(reindex=False)) and are "
                "excluded from suggested SPW/channel strings."
            )

    effective_active = active_spws if active_spws else set(spw_id_list)
    if suggest_spws is not None:
        active_science = suggest_spws & effective_active
        if active_science:
            suggest_spws = active_science
        elif active_spws is not None:
            warnings.append(
                f"ALMA science SpW(s) {format_spw_ranges(suggest_spws)} have no active "
                f"rows in MAIN (active SpWs: {format_spw_ranges(active_spws)}); keeping "
                "unfiltered science SpW selection in suggested strings."
            )

    # Build suggested channel selection strings over active (or active ALMA science) SpWs.
    target_channel_spws = suggest_spws if suggest_spws is not None else effective_active
    center_parts: list[str] = []
    wide_parts: list[str] = []
    for spw_rec in spws_out:
        sid = spw_rec["spw_id"]
        if sid not in target_channel_spws:
            continue
        n_chan = (
            spw_rec["n_channels"]["value"]
            if isinstance(spw_rec["n_channels"], dict)
            else spw_rec["n_channels"]
        )
        if n_chan < 7:
            center_parts.append(f"{sid}:0~{n_chan - 1}")
        else:
            c0 = int(n_chan * 0.425)
            c1 = max(c0 + 2, int(n_chan * 0.575) - 1)
            center_parts.append(f"{sid}:{c0}~{c1}")
        if n_chan < 10:
            wide_parts.append(f"{sid}:0~{n_chan - 1}")
        else:
            w0 = max(1, int(n_chan * 0.05))
            w1 = int(n_chan * 0.95) - 1
            wide_parts.append(f"{sid}:{w0}~{w1}")

    all_spw_string = format_spw_ranges(effective_active)

    suggested: dict = {
        "center_channels_string": ",".join(center_parts),
        "wide_channels_string": ",".join(wide_parts),
        "all_spw_string": all_spw_string,
        "inner_fraction_center": 0.15,
        "inner_fraction_wide": 0.90,
    }
    if suggest_spws is not None:
        # Say what the strings cover. Without this, a restricted string and an
        # unrestricted one are indistinguishable to the caller.
        suggested["restricted_to_science_spws"] = sorted(suggest_spws)
        suggested["science_spw_string"] = ",".join(str(s) for s in sorted(suggest_spws))

    data = {
        "n_spw": n_spw,
        "telescope": profile.canonical if profile else "UNKNOWN",
        "spectral_windows": spws_out,
        "suggested": suggested,
    }
    if science_selection is not None:
        data["science_spw_selection"] = science_selection

    return response_envelope(
        tool_name=TOOL_SPW,
        ms_path=ms_path,
        data=data,
        warnings=warnings,
        casa_calls=casa_calls,
    )


def run_correlator_config(ms_path: str) -> dict:
    """
    Return correlator dump time, polarization basis, and full-Stokes flag.
    """
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []

    # Read polarization products, restricted to POLARIZATION_IDs referenced by
    # active DATA_DESCRIPTION rows (CASA split/mstransform(reindex=False)
    # retains unused DATA_DESCRIPTION and POLARIZATION rows when splitting
    # 2-corr SPWs out of a mixed MS).
    validate_subtable(p, "POLARIZATION")
    pol_id_to_codes, pol_calls = _read_polarization_table(ms_str)
    casa_calls.extend(pol_calls)

    active_pol_ids: set[int] | None = None
    if (p / "DATA_DESCRIPTION").is_dir():
        dd_to_spw_pol, dd_calls = _read_data_description_table(ms_str)
        casa_calls.extend(dd_calls)
        dd_rows_used = dd_to_spw_pol
        used_active_ddids = False
        active_ddids = _read_active_ddids(ms_str, expected_n_dd=len(dd_to_spw_pol))
        if active_ddids is not None:
            casa_calls.append(f"tb.open('{ms_str}') -> unique DATA_DESC_ID")
            filtered_dd = {
                dd_id: pair for dd_id, pair in dd_to_spw_pol.items() if dd_id in active_ddids
            }
            if filtered_dd:
                dd_rows_used = filtered_dd
                used_active_ddids = True
            else:
                warnings.append(
                    "MAIN DATA_DESC_ID values did not match any DATA_DESCRIPTION row; "
                    "falling back to all DATA_DESCRIPTION rows."
                )
        referenced = {pol_id for _, pol_id in dd_rows_used.values() if pol_id in pol_id_to_codes}
        if referenced:
            active_pol_ids = referenced
            unreferenced = sorted(set(pol_id_to_codes) - referenced)
            if unreferenced:
                source_desc = (
                    "any active MAIN DATA_DESC_ID / DATA_DESCRIPTION row"
                    if used_active_ddids
                    else "DATA_DESCRIPTION"
                )
                warnings.append(
                    f"POLARIZATION subtable has {len(unreferenced)} unreferenced row(s) "
                    f"({unreferenced}) not cited by {source_desc}; excluded from "
                    "polarization_basis, full_stokes, and n_pol_setups."
                )

    pol_rows_used = (
        {pid: pol_id_to_codes[pid] for pid in sorted(active_pol_ids)}
        if active_pol_ids is not None
        else pol_id_to_codes
    )

    # Collect all unique correlation labels across active pol IDs
    all_labels: list[str] = []
    for codes in pol_rows_used.values():
        all_labels.extend(corr_codes_to_labels(codes))
    unique_labels = sorted(set(all_labels))

    pol_basis = polarization_basis(unique_labels)
    full_stokes = is_full_stokes(unique_labels)

    if len(pol_rows_used) > 1:
        warnings.append(
            f"Multiple active POLARIZATION table rows ({len(pol_rows_used)}). "
            "Different SpWs may have different correlation products."
        )

    # Dump (integration) time — use first science scan if possible
    dump_time_s: float | None = None
    dump_flag = "COMPLETE"
    dump_note = None

    with open_msmd(ms_str) as msmd:
        casa_calls.append("msmd.open()")

        n_fields = len(msmd.fieldnames())
        n_scans = len(msmd.scannumbers())
        n_spw = msmd.nspw()
        casa_calls.append("msmd.fieldnames(), msmd.scannumbers(), msmd.nspw()")

        # Try to get dump time from first scan.
        # NOTE: msmd.exposuretime(scan=...) hard-segfaults CASA 6.7.x on some
        # MSs, taking the whole process down (uncatchable), so we
        # derive the dump time from the times array instead.
        try:
            scan_nums = sorted(msmd.scannumbers())
            times = np.unique(np.asarray(msmd.timesforscans([scan_nums[0]]), dtype=float))
            casa_calls.append(f"msmd.timesforscans([{scan_nums[0]}])")
            steps = np.diff(times)
            steps = steps[steps > 0]
            if steps.size:
                dump_time_s = float(np.median(steps))
            else:
                dump_flag = "UNAVAILABLE"
                dump_note = "Only one integration timestamp in first scan; cannot derive dump time."
                warnings.append(dump_note)
        except Exception as e:
            dump_flag = "UNAVAILABLE"
            dump_note = f"Could not retrieve dump time: {e}"
            warnings.append(dump_note)

    # Compute corrstring_casa
    if "RR" in unique_labels and "LL" in unique_labels:
        corrstring_casa = "RR,LL"
    elif "XX" in unique_labels and "YY" in unique_labels:
        corrstring_casa = "XX,YY"
    else:
        corrstring_casa = ""
        warnings.append(
            "Could not determine corrstring_casa: neither RR,LL nor XX,YY found in correlation products."
        )

    data = {
        "dump_time_s": field(
            round(dump_time_s, 3) if dump_time_s else None, flag=dump_flag, note=dump_note
        ),
        "polarization_basis": field(pol_basis),
        "correlation_products": field(unique_labels),
        "corrstring_casa": corrstring_casa,
        "full_stokes": field(
            full_stokes,
            note=(
                "All four correlation products present"
                if full_stokes
                else "Not full-Stokes — polarisation imaging limited"
            ),
        ),
        "n_pol_setups": len(pol_rows_used),
        "n_fields": n_fields,
        "n_scans": n_scans,
        "n_spw": n_spw,
    }

    return response_envelope(
        tool_name=TOOL_CORR,
        ms_path=ms_path,
        data=data,
        warnings=warnings,
        casa_calls=casa_calls,
    )
