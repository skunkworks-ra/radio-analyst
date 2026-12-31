"""
setjy_polcal.py — ms_setjy_polcal

Sets the full polarization model (Stokes I + polindex + polangle) for a
polarization angle calibrator using setjy(standard='manual').

Two data sources, combined (mirrors the NRAO CASA polarization guide):
  - Stokes I (flux at reffreq + spix): probed from CASA's own Perley-Butler
    flux standard. setjy(standard='Perley-Butler 2017', usescratch=False)
    returns the model flux per SPW; we run it per SPW (equipartitioning a wide
    SPW into chunks no smaller than min_chunk_mhz) and fit log10(S) vs
    log10(f/f_ref). The pol-property catalogue tables (e.g. the 2019 NRAO
    epoch) carry NO Stokes I, so it cannot come from there.
  - polindex / polangle: fit from the pol-property catalogue (pure numpy,
    no CASA), embedded into the script as literal coefficient lists.

Logic:
  1. Fit polindex/polangle from the catalogue (generation time, no CASA).
  2. Generate a self-contained script that, at run time:
       a. discovers the calibrator's SPWs via msmd and builds probe selections
          (each chunk ≥ min_chunk_mhz),
       b. runs setjy(standard='Perley-Butler 2017', usescratch=False) per chunk
          and harvests Stokes I,
       c. fits flux@reffreq + spix,
       d. runs setjy(standard='manual', ...) with the fitted I/spix and the
          embedded polindex/polangle.
  3. Optionally run the same probe→fit→apply in-process when execute=True.

CASA coefficient convention (ascending order):
  polindex = [c0, c1, c2, ...]   where c0 = fractional pol at reffreq
  polangle = [c0, c1, c2, ...]   where c0 = pol angle (radians) at reffreq
"""

from __future__ import annotations

from datetime import UTC
from pathlib import Path

from ms_inspect.exceptions import ComputationError
from ms_inspect.util.casa_context import open_table, validate_ms_path
from ms_inspect.util.conversions import (
    corr_codes_to_labels,
    is_full_stokes,
    mjd_seconds_to_unix,
)
from ms_inspect.util.formatting import field as fmt_field
from ms_inspect.util.formatting import normalize_spw_sel, response_envelope
from ms_inspect.util.logs import write_script
from ms_inspect.util.polcal_setjy_fit import (
    fit_pol_terms_from_catalogue,
    fit_stokes_i_adaptive,
    resolve_epoch,
)
from ms_inspect.util.selection import (
    format_spw_ranges,
    parse_spw_ids_unbounded,
    parse_spw_selection,
)
from ms_modify.pathguard import next_script_path

TOOL_NAME = "ms_setjy_polcal"

_PB_STANDARD = "Perley-Butler 2017"
_DEFAULT_MIN_CHUNK_MHZ = 32.0


def _escape_docstring_token(text: str) -> str:
    """Escape characters that could break or trigger warnings inside a triple-quoted docstring."""
    return (
        text.replace("\\", "\\\\")
        .replace('"""', '\\"\\"\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )


def _full_pol_spw_ids(ms_str: str) -> set[int]:
    """Return SPW IDs whose DATA_DESCRIPTION points to a full-Stokes POLARIZATION row."""
    try:
        from ms_inspect.util.selection import corr_codes_by_ddid

        codes_by_dd = corr_codes_by_ddid(ms_str)
        with open_table(ms_str + "/DATA_DESCRIPTION") as dd_tb:
            dd_spws = [int(x) for x in dd_tb.getcol("SPECTRAL_WINDOW_ID")]
        return {
            spw_id
            for spw_id, codes in zip(dd_spws, codes_by_dd, strict=False)
            if is_full_stokes(corr_codes_to_labels(codes))
        }
    except Exception:
        return set()


def _parse_spw_filter(spw_sel: str, n_spw: int) -> set[int]:
    if not spw_sel:
        return set(range(n_spw))
    return set(
        parse_spw_selection(
            spw_sel,
            n_spw=n_spw,
            channels="reject",
            allow_wildcard=True,
            strict_bounds=True,
        )
    )


def _is_wildcard_spw(spw: str) -> bool:
    """True when a normalized SpW selection contains a wildcard '*' token."""
    return any(tok.strip() == "*" for tok in spw.split(","))


def _resolve_polcal_spw_selection(
    ms_str: str,
    spw: str,
    n_spw: int,
) -> tuple[list[int] | None, list[int]]:
    """Resolve effective full-Stokes SpWs and any dropped non-full-Stokes SpWs.

    When the MS contains full-Stokes (4-correlation) SpWs, all selections
    (including empty ``''`` and wildcard ``'*'``) are intersected with them so
    2-correlation SpWs are never overwritten with a 4-correlation polarization
    model. On 2-correlation-only MSs where no full-Stokes SpWs exist, empty and
    wildcard-all selections return ``(None, [])`` while explicit selections are
    preserved as-is.
    """
    full_pol = {i for i in _full_pol_spw_ids(ms_str) if 0 <= i < n_spw}
    if spw:
        try:
            allowed = _parse_spw_filter(spw, n_spw)
        except ValueError as exc:
            raise ComputationError(
                f"Invalid spw selection for {TOOL_NAME}: {exc}",
                ms_path=ms_str,
            ) from None
    else:
        allowed = set(range(n_spw))

    if full_pol:
        intersected = sorted(allowed & full_pol)
        dropped = sorted(allowed - full_pol)
        if not intersected:
            raise ComputationError(
                f"spw={spw!r} selects no full-Stokes (4-correlation) SpWs "
                f"(requested: {format_spw_ranges(allowed)}, full-Stokes SpWs in MS: "
                f"{format_spw_ranges(full_pol)}). Polarization calibration models "
                "require full-Stokes SpWs.",
                ms_path=ms_str,
            )
        return intersected, dropped
    if spw and not _is_wildcard_spw(spw):
        return sorted(i for i in allowed if 0 <= i < n_spw), []
    return None, []


def _select_polcal_spw_ids_and_dropped(
    ms_str: str,
    spw: str = "",
) -> tuple[list[int] | None, list[int]]:
    """Return ``(selected_spw_ids, dropped_non_full_pol)``; re-raises ComputationError."""
    try:
        with open_table(ms_str + "/SPECTRAL_WINDOW") as tb:
            n_spw = int(tb.nrows())
        return _resolve_polcal_spw_selection(ms_str, spw, n_spw)
    except ComputationError:
        raise
    except Exception:
        return None, []


def _select_polcal_spw_ids(ms_str: str, spw: str = "") -> list[int] | None:
    """Return sorted SPW IDs to include in polarization model fits and probes."""
    selected, _dropped = _select_polcal_spw_ids_and_dropped(ms_str, spw=spw)
    return selected


def _read_band_range_ghz(ms_str: str, spw: str = "") -> tuple[float, float]:
    """Return (lo, hi) GHz across selected/full-Stokes SPWs.

    setjy spix/polindex/polangle are per-band local expansions, so the fits must
    be restricted to the observed full-Stokes science band -- not a 2-corr setup
    SPW at another band or the catalogue's full 1-48 GHz span.
    """
    import numpy as np

    los: list[float] = []
    his: list[float] = []
    with open_table(ms_str + "/SPECTRAL_WINDOW") as tb:
        n_spw = int(tb.nrows())
        selected, _dropped = _resolve_polcal_spw_selection(ms_str, spw, n_spw)
        allowed = selected if selected is not None else list(range(n_spw))
        for i in sorted(allowed):
            if i < 0 or i >= n_spw:
                continue
            cf = tb.getcell("CHAN_FREQ", i)
            if len(cf) == 0:
                continue
            los.append(float(np.min(cf)))
            his.append(float(np.max(cf)))
    if not los:
        raise ValueError(f"No spectral window channels matched spw={spw!r}.")
    return min(los) / 1e9, max(his) / 1e9


def _read_obs_year(ms_str: str) -> float | None:
    """Return the decimal observation year from OBSERVATION.TIME_RANGE, or None."""
    from datetime import datetime

    try:
        with open_table(ms_str + "/OBSERVATION") as tb:
            tr = tb.getcell("TIME_RANGE", 0)  # MJD seconds [start, end]
        mid_unix = mjd_seconds_to_unix((float(tr[0]) + float(tr[1])) / 2.0)
        dt = datetime.fromtimestamp(mid_unix, tz=UTC)
        y0 = datetime(dt.year, 1, 1, tzinfo=UTC)
        y1 = datetime(dt.year + 1, 1, 1, tzinfo=UTC)
        return dt.year + (dt - y0).total_seconds() / (y1 - y0).total_seconds()
    except Exception:
        return None


def _build_script(
    ms_str: str,
    field: str,
    calibrator: str,
    reffreq_ghz: float,
    polindex: list[float],
    polangle: list[float],
    min_chunk_mhz: float,
    workdir: str = "",
    spw: str = "",
    allowed_spws: list[int] | None = None,
) -> str:
    """Return a self-contained CASA setjy script for polarization model setting."""
    from ms_inspect.util.stage_log import RECORD_STAGE_SNIPPET as record

    record_line = (
        f'_record_stage({workdir!r}, "setjy_polcal", ms_path, '
        f'{{"field": {field!r}, "spw": {spw!r}, "flux_jy": round(flux_at_ref, 4), '
        f'"reffreq_ghz": reffreq_ghz}})\n'
        if workdir
        else ""
    )
    spw_arg_line = f"    spw={spw!r},\n" if spw else ""
    cal_doc = _escape_docstring_token(str(calibrator))
    field_doc = repr(field).replace('"""', r"\"\"\"")
    return f"""\
#!/usr/bin/env python
\"\"\"
Auto-generated by ms_setjy_polcal (ms_modify).
Run with: python setjy_polcal.py

Polarization angle calibrator: {cal_doc} (field {field_doc})
Reference frequency: {reffreq_ghz} GHz

Stokes I (flux@reffreq + spix) is probed from CASA's Perley-Butler 2017 flux
standard at run time. polindex/polangle below were fit from the pol-property
catalogue at generation time and are fixed.
\"\"\"
import numpy as np
from casatools import msmetadata
from casatasks import setjy

{record}

ms_path = {ms_str!r}
field = {field!r}
reffreq_ghz = {reffreq_ghz!r}
min_chunk_mhz = {min_chunk_mhz!r}
allowed_spws = {allowed_spws!r}

# Polarization terms (ascending order), from the catalogue:
polindex = {polindex!r}
polangle = {polangle!r}


def _probe_selections():
    \"\"\"Discover SPWs for the field and split wide SPWs into chunks >= min_chunk_mhz.

    Returns a list of (spw_selection_string, mean_freq_ghz).
    \"\"\"
    msmd = msmetadata()
    msmd.open(ms_path)
    try:
        spws = sorted(int(s) for s in msmd.spwsforfield(field))
        if allowed_spws is not None:
            spws = [s for s in spws if s in set(allowed_spws)]
        sels = []
        for spw in spws:
            chan_hz = np.asarray(msmd.chanfreqs(spw), dtype=float)
            nchan = chan_hz.size
            if nchan == 0:
                continue
            total_mhz = (chan_hz.max() - chan_hz.min()) / 1e6
            nchunks = max(1, int(total_mhz // min_chunk_mhz))
            nchunks = min(nchunks, nchan)  # never more chunks than channels
            edges = np.linspace(0, nchan, nchunks + 1, dtype=int)
            for i in range(nchunks):
                c0, c1 = int(edges[i]), int(edges[i + 1]) - 1
                if c1 < c0:
                    continue
                sels.append((f"{{spw}}:{{c0}}~{{c1}}", float(chan_hz[c0:c1 + 1].mean()) / 1e9))
        return sels
    finally:
        msmd.close()


def _extract_stokes_i(ret):
    \"\"\"Pull the Stokes I flux density (fluxd[0]) from a setjy return dict.\"\"\"
    for key, val in ret.items():
        if not isinstance(val, dict):
            continue
        for subkey, sub in val.items():
            if isinstance(sub, dict) and "fluxd" in sub:
                return float(sub["fluxd"][0])
    raise RuntimeError(f"Could not find fluxd in setjy return: {{ret!r}}")


# --- Probe Perley-Butler Stokes I per chunk ---
selections = _probe_selections()
if not selections:
    raise RuntimeError(
        f"Perley-Butler probe found no spectral window chunks for field {{field!r}} "
        f"(allowed_spws={{allowed_spws!r}})."
    )
freqs_ghz, fluxes_jy = [], []
for sel, fghz in selections:
    ret = setjy(
        vis=ms_path,
        field=field,
        spw=sel,
        standard={_PB_STANDARD!r},
        usescratch=False,
    )
    fluxes_jy.append(_extract_stokes_i(ret))
    freqs_ghz.append(fghz)

freqs = np.asarray(freqs_ghz, dtype=float)
flux = np.asarray(fluxes_jy, dtype=float)

# --- Fit log-polynomial Stokes I (degree adapts to number of samples) ---
x = np.log10(freqs / reffreq_ghz)
y = np.log10(flux)
deg = min(2, freqs.size - 1)
A = np.vander(x, deg + 1, increasing=True)
coeffs, _, _, _ = np.linalg.lstsq(A, y, rcond=None)
flux_at_ref = float(10.0 ** coeffs[0])
spix = [float(c) for c in coeffs[1:]] if deg >= 1 else [0.0]

print(f"Probed {{freqs.size}} freq points; I@{{reffreq_ghz}}GHz = {{flux_at_ref:.4f}} Jy, spix = {{spix}}")

# --- Apply the full polarized manual model ---
setjy(
    vis=ms_path,
    field={field!r},
{spw_arg_line}    standard="manual",
    fluxdensity=[flux_at_ref, 0, 0, 0],
    spix=spix,
    reffreq=f"{{reffreq_ghz}}GHz",
    polindex=polindex,
    polangle=polangle,
    scalebychan=True,
    usescratch=True,
)
{record_line}print("setjy polcal complete.")
"""


def _probe_stokes_i_in_process(
    ms_str: str,
    field: str,
    min_chunk_mhz: float,
    allowed_spws: list[int] | None = None,
) -> tuple[list[float], list[float], list[str]]:
    """Run the Perley-Butler probe in-process. Returns (freqs_ghz, flux_jy, casa_calls)."""
    import numpy as np
    from casatasks import setjy

    from ms_inspect.util.casa_context import open_msmd

    casa_calls: list[str] = []
    selections: list[tuple[str, float]] = []
    with open_msmd(ms_str) as msmd:
        spws = sorted(int(s) for s in msmd.spwsforfield(field))
        if allowed_spws is not None:
            spws = [s for s in spws if s in set(allowed_spws)]
        for spw in spws:
            chan_hz = np.asarray(msmd.chanfreqs(spw), dtype=float)
            nchan = chan_hz.size
            if nchan == 0:
                continue
            total_mhz = (chan_hz.max() - chan_hz.min()) / 1e6
            nchunks = max(1, int(total_mhz // min_chunk_mhz))
            nchunks = min(nchunks, nchan)
            edges = np.linspace(0, nchan, nchunks + 1, dtype=int)
            for i in range(nchunks):
                c0, c1 = int(edges[i]), int(edges[i + 1]) - 1
                if c1 < c0:
                    continue
                selections.append((f"{spw}:{c0}~{c1}", float(chan_hz[c0 : c1 + 1].mean()) / 1e9))

    freqs: list[float] = []
    fluxes: list[float] = []
    for sel, fghz in selections:
        ret = setjy(vis=ms_str, field=field, spw=sel, standard=_PB_STANDARD, usescratch=False)
        casa_calls.append(
            f"casatasks.setjy(field='{field}', spw='{sel}', standard='{_PB_STANDARD}')"
        )
        fluxes.append(_extract_stokes_i_dict(ret))
        freqs.append(fghz)
    return freqs, fluxes, casa_calls


def _extract_stokes_i_dict(ret: dict) -> float:
    """Pull Stokes I (fluxd[0]) from a setjy return dict (in-process variant)."""
    for val in ret.values():
        if not isinstance(val, dict):
            continue
        for sub in val.values():
            if isinstance(sub, dict) and "fluxd" in sub:
                return float(sub["fluxd"][0])
    raise ComputationError(f"Could not find fluxd in setjy return: {ret!r}")


def run(
    ms_path: str,
    field: str,
    workdir: str,
    reffreq_ghz: float | None = None,
    calibrator_name: str | None = None,
    epoch: str | None = None,
    pol_freq_range_lo_ghz: float | None = None,
    pol_freq_range_hi_ghz: float | None = None,
    polindex_deg: int = 3,
    polangle_deg: int = 4,
    min_chunk_mhz: float = _DEFAULT_MIN_CHUNK_MHZ,
    execute: bool = False,
    spw: str = "",
) -> dict:
    """
    Set the full polarization model for a polarization angle calibrator.

    Stokes I (flux + spectral index) is probed from CASA's Perley-Butler 2017
    flux standard at run time; polindex/polangle are fit from the pol-property
    catalogue. See module docstring for the rationale.

    Args:
        ms_path:              Path to the Measurement Set.
        field:                CASA field selection string (e.g. '3C48').
        workdir:              Existing directory to write setjy_polcal.py into.
        reffreq_ghz:          Reference frequency (GHz) for the polynomial expansion.
                              Default None: the band centre, midway between the
                              lowest and highest channel of all spectral windows.
        calibrator_name:      Catalogue name to look up (defaults to field if None).
        epoch:                Catalogue epoch key. Default None auto-selects the
                              epoch nearest the observation date (latest if no
                              obs date is supplied).
        pol_freq_range_lo_ghz: Lower bound (GHz) to restrict pol fits.
        pol_freq_range_hi_ghz: Upper bound (GHz) to restrict pol fits.
        polindex_deg:          Degree of polindex polynomial (default 3).
        polangle_deg:          Degree of polangle polynomial (default 4).
        min_chunk_mhz:         Minimum width (MHz) of each Perley-Butler probe
                               chunk when equipartitioning a wide SPW (default 32).
        execute:               If False (default), write script only.
                               If True, run the probe→fit→apply in-process.

    Returns:
        Standard response envelope with script_path, calibrator, reffreq_ghz,
        polindex/polangle coefficient arrays, and (when execute=True) the
        probed flux_jy and spix.
    """
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []

    workdir_path = Path(workdir)
    if not workdir_path.exists():
        raise ComputationError(
            f"workdir does not exist: {workdir}. Create it before calling this tool.",
            ms_path=ms_path,
        )

    spw = normalize_spw_sel(spw or "").strip()
    if spw:
        try:
            parse_spw_ids_unbounded(spw, channels="reject", allow_wildcard=True)
        except ValueError as exc:
            raise ComputationError(
                f"Invalid spw selection for {TOOL_NAME}: {exc}",
                ms_path=ms_path,
            ) from None

    lookup_name = calibrator_name or field

    # Restrict all fits to the observed full-Stokes / selected band (spix/polindex/polangle
    # are per-band local expansions about reffreq, not global wideband fits).
    is_all_spw = not spw or _is_wildcard_spw(spw)
    selected_spws, dropped_non_full_pol = _select_polcal_spw_ids_and_dropped(ms_str, spw=spw)
    if dropped_non_full_pol and selected_spws:
        effective_spw = format_spw_ranges(selected_spws)
        scope_prefix = "MS includes" if is_all_spw else f"Explicit spw={spw!r} included"
        warnings.append(
            f"{scope_prefix} non-full-Stokes SpW(s) "
            f"{format_spw_ranges(dropped_non_full_pol)}; restricted polarization fit "
            f"and model to full-Stokes SpW(s) {effective_spw}."
        )
    else:
        effective_spw = "" if is_all_spw else spw

    try:
        band_lo, band_hi = (
            _read_band_range_ghz(ms_str, spw=effective_spw)
            if effective_spw
            else _read_band_range_ghz(ms_str)
        )
        casa_calls.append("tb.open(SPECTRAL_WINDOW) → CHAN_FREQ (band range)")
    except ComputationError:
        raise
    except Exception as exc:
        band_lo = band_hi = None
        warnings.append(
            f"Could not read spectral window band range ({exc}); "
            "fits will use the full catalogue range (NOT per-band)."
        )

    flux_freq_range = (band_lo, band_hi) if band_lo is not None else None

    if reffreq_ghz is None:
        if band_lo is None:
            raise ComputationError(
                "reffreq_ghz not given and the band centre could not be read from "
                "SPECTRAL_WINDOW; pass reffreq_ghz.",
                ms_path=ms_path,
            )
        reffreq_ghz = round((band_lo + band_hi) / 2.0, 6)
        spw_scope_label = "selected SpWs" if effective_spw else "all SpWs"
        reffreq_source = f"band centre from SPECTRAL_WINDOW ({spw_scope_label})"
    else:
        reffreq_source = "caller"

    # Explicit caller override for the pol fits; otherwise the band plus the
    # nearest catalogue node on each side of it.
    if pol_freq_range_lo_ghz is not None and pol_freq_range_hi_ghz is not None:
        pol_freq_range: tuple[float, float] | None = (pol_freq_range_lo_ghz, pol_freq_range_hi_ghz)
        bracket_range = False
    else:
        pol_freq_range = flux_freq_range
        bracket_range = True

    if band_lo is not None and not (band_lo <= reffreq_ghz <= band_hi):
        warnings.append(
            f"reffreq {reffreq_ghz} GHz is outside the observed band "
            f"({band_lo:.3f}–{band_hi:.3f} GHz); spix is extrapolated."
        )

    obs_year = _read_obs_year(ms_str)
    if obs_year is not None:
        casa_calls.append("tb.open(OBSERVATION) → TIME_RANGE (obs epoch)")

    # --- Pol terms from the catalogue (no CASA) ---
    # Resolve epoch to the concrete catalogue key actually used (so the response
    # reports e.g. '2019' rather than the caller's None). Leave epoch untouched
    # when the calibrator is absent — the fitter raises the clean lookup KeyError.
    from ms_inspect.util.pol_calibrators import effective_role_at_band, lookup_pol

    _entry = lookup_pol(lookup_name)
    if _entry is not None:
        epoch = resolve_epoch(_entry, epoch, obs_year)
        rows = _entry.epochs.get(epoch) or []
        has_any_polangle = any(r.pol_angle_deg is not None for r in rows)
        if rows and not has_any_polangle:
            role_str = "/".join(_entry.role) if _entry.role else "unknown"
            unpol_desc = (
                "unpolarized / low-polarization leakage calibrator"
                if _entry.single_scan_sufficient or _entry.role == ["leakage"]
                else "source with no tabulated polarization-angle (EVPA) nodes"
            )
            raise ComputationError(
                f"Calibrator {lookup_name!r} ({_entry.b1950_name}/{_entry.j2000_name}, "
                f"role={role_str}) is an {unpol_desc} in the catalogue (0 polarization-angle "
                f"nodes for epoch {epoch!r}) and should not be passed to ms_setjy_polcal. "
                "ms_setjy_polcal applies only to polarized position-angle calibrators with "
                "known EVPA (unpolarized leakage calibrators use Stokes I ms_setjy only).",
                ms_path=ms_path,
            )
        if rows and pol_freq_range is not None:
            lo, hi = pol_freq_range
            in_band_pa = [r for r in rows if r.pol_angle_deg is not None and lo <= r.freq_ghz <= hi]
            if (
                not in_band_pa
                and effective_role_at_band(_entry, reffreq_ghz, epoch=epoch) == "leakage_zero_pol"
            ):
                raise ComputationError(
                    f"Calibrator {lookup_name!r} ({_entry.b1950_name}/{_entry.j2000_name}) is "
                    f"unpolarized in the catalogue across {lo:.3f}--{hi:.3f} GHz (0 in-band "
                    f"polarization-angle nodes for epoch {epoch!r}) and should not be passed to "
                    "ms_setjy_polcal (unpolarized leakage calibrators use Stokes I ms_setjy only).",
                    ms_path=ms_path,
                )
    fit_nodes: dict = {}
    try:
        polindex, polangle = fit_pol_terms_from_catalogue(
            lookup_name,
            reffreq_ghz=reffreq_ghz,
            epoch=epoch,
            pol_freq_range_ghz=pol_freq_range,
            polindex_deg=polindex_deg,
            polangle_deg=polangle_deg,
            obs_epoch_year=obs_year,
            bracket_range=bracket_range,
            nodes_out=fit_nodes,
        )
    except KeyError as exc:
        raise ComputationError(f"Calibrator lookup failed: {exc}", ms_path=ms_path) from exc
    except ValueError as exc:
        raise ComputationError(f"Polarization fitting failed: {exc}", ms_path=ms_path) from exc

    script_path = str(next_script_path(workdir_path, "setjy_polcal.py"))
    script_content = _build_script(
        ms_str,
        field,
        lookup_name,
        reffreq_ghz,
        polindex,
        polangle,
        min_chunk_mhz,
        workdir=str(workdir_path),
        spw=effective_spw,
        allowed_spws=selected_spws,
    )
    write_script(script_path, script_content)
    casa_calls.append(f"write_script → {script_path}")

    # The fitter clamps each degree down to (in-band node count - 1) when the
    # requested degree exceeds the available nodes; the returned coefficient list
    # length encodes the effective degree. Surface it so a clamp is visible.
    eff_polindex_deg = len(polindex) - 1
    eff_polangle_deg = len(polangle) - 1
    if eff_polindex_deg < polindex_deg or eff_polangle_deg < polangle_deg:
        warnings.append(
            f"Fit degree clamped to in-band node count: "
            f"polindex {polindex_deg}→{eff_polindex_deg}, "
            f"polangle {polangle_deg}→{eff_polangle_deg} "
            f"(requested degree exceeded the available fit nodes; fit range {pol_freq_range}"
            f"{', plus the nearest node each side' if bracket_range else ''})."
        )

    base_data: dict = {
        "script_path": fmt_field(script_path),
        "calibrator": fmt_field(lookup_name),
        "spw": effective_spw,
        "epoch": epoch,
        "reffreq_ghz": reffreq_ghz,
        "reffreq_source": reffreq_source,
        "band_range_ghz": [band_lo, band_hi] if band_lo is not None else None,
        "min_chunk_mhz": min_chunk_mhz,
        "polindex": fmt_field(polindex),
        "polindex_c0": round(polindex[0], 6),
        "polindex_deg_used": eff_polindex_deg,
        "polangle": fmt_field(polangle),
        "polangle_c0_rad": round(polangle[0], 6),
        "polangle_deg_used": eff_polangle_deg,
        "pol_freq_range_ghz": list(pol_freq_range) if pol_freq_range else None,
        "pol_fit_bracketed": bracket_range,
        "pol_fit_nodes_ghz": fit_nodes,
        "stokes_i_source": "Perley-Butler 2017 (probed at run time)",
    }

    if not execute:
        warnings.append(
            f"Script written to {script_path}. Run it externally with CASA: it probes "
            "Perley-Butler Stokes I per SPW, fits flux/spix, then sets the manual model."
        )
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=ms_path,
            data=base_data,
            warnings=warnings,
            casa_calls=casa_calls,
        )

    # --- execute=True: probe → fit → apply in-process ---
    try:
        from casatasks import setjy  # type: ignore[import]  # noqa: F401
    except ImportError:
        from ms_inspect.exceptions import CASANotAvailableError

        raise CASANotAvailableError(
            "casatasks is not installed or cannot be imported.",
            ms_path=ms_path,
        ) from None

    freqs, fluxes, probe_calls = _probe_stokes_i_in_process(
        ms_str, field, min_chunk_mhz, allowed_spws=selected_spws
    )
    casa_calls.extend(probe_calls)
    if not freqs:
        raise ComputationError(
            f"Perley-Butler probe returned no flux samples for field {field!r}.",
            ms_path=ms_path,
        )

    flux_at_ref, spix = fit_stokes_i_adaptive(freqs, fluxes, reffreq_ghz)
    if len(freqs) < 3:
        warnings.append(
            f"Only {len(freqs)} frequency sample(s) probed; spectral index fit is "
            f"degree {min(2, len(freqs) - 1)} (spix={spix}). Widen the band or lower "
            "min_chunk_mhz for a better Stokes I slope."
        )

    from casatasks import setjy  # type: ignore[import]

    spw_log = f", spw={effective_spw!r}" if effective_spw else ""
    casa_calls.append(
        f"casatasks.setjy(field='{field}'{spw_log}, standard='manual', reffreq={reffreq_ghz}GHz)"
    )
    setjy_kwargs: dict = {
        "vis": ms_str,
        "field": field,
        "standard": "manual",
        "fluxdensity": [flux_at_ref, 0, 0, 0],
        "spix": spix,
        "reffreq": f"{reffreq_ghz}GHz",
        "polindex": polindex,
        "polangle": polangle,
        "scalebychan": True,
        "usescratch": True,
    }
    if effective_spw:
        setjy_kwargs["spw"] = effective_spw
    setjy(**setjy_kwargs)
    from ms_inspect.util.stage_log import record_stage

    record_stage(
        str(workdir_path),
        "setjy_polcal",
        ms_str,
        {
            "field": field,
            "spw": effective_spw,
            "flux_jy": round(flux_at_ref, 4),
            "reffreq_ghz": reffreq_ghz,
        },
    )
    base_data["executed"] = True
    base_data["flux_jy"] = fmt_field(round(flux_at_ref, 4))
    base_data["spix"] = fmt_field(spix)
    base_data["n_probe_points"] = len(freqs)
    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data=base_data,
        warnings=warnings,
        casa_calls=casa_calls,
    )
