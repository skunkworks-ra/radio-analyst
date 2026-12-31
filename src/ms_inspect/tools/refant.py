"""
tools/refant.py — ms_refant

Selects the best reference antenna from a Measurement Set using geometry
and flagging heuristics. Read-only. Algorithm adapted from
evla_pipe.utils.RefAntHeuristics / RefAntGeometry / RefAntFlagging.

Two independent scores, each normalised to [0, n_antennas]:

  Geometry score:
    - Array centre = component-wise median of non-flagged antenna ECEF positions
    - geo_score[ant] = (1 - distance/max_distance) * n_antennas
    - Closest to centre → highest score

  Flagging score:
    - casatasks.flagdata(mode='summary', field=...) → per-antenna unflagged count
    - flag_score[ant] = (good[ant] / max_good) * n_antennas
    - Most unflagged data → highest score

Combined score = geo_score + flag_score (when both enabled). Sort descending.
The full ranked list is returned so the skill can fall back to refant[1].

geo_score's normalisation is set by the single most distant unflagged antenna,
so in an extended configuration it compresses across the whole core: every core
antenna lands close to the top of the [0, n_antennas] range and geo_score
separates them only weakly. The response therefore also carries
`distance_from_centre_m` per antenna and `max_distance_m` at top level —
geo_score's own inputs — so that compression is visible rather than hidden.
Ranking, weighting and sort order are unchanged.

What that means for the combined ranking is NOT established here. geo_score and
flag_score are both normalised to [0, n_antennas], and flag_score compresses in
its own way (good/max_good) whenever antennas have similar flag fractions.
Which term dominates near the top of the ranking depends on the spread of both
on a real dataset, and neither has been measured on one — ms_refant has no
integration coverage.
"""

from __future__ import annotations

import math

import numpy as np

from ms_inspect.util.casa_context import open_table, validate_ms_path
from ms_inspect.util.formatting import normalize_spw_sel, response_envelope

TOOL_NAME = "ms_refant"


# ---------------------------------------------------------------------------
# Score helpers — pure Python / numpy, no CASA dependency
# ---------------------------------------------------------------------------


def _finite_float(val: object) -> float | None:
    """Convert val to a finite float, rejecting bool, None, non-numeric, NaN, and Inf."""
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _pos_finite(val: object) -> bool:
    """Return True if val converts to a strictly positive finite float."""
    f = _finite_float(val)
    return f is not None and f > 0.0


def _geo_distances(positions: np.ndarray, flagged_rows: list[bool]) -> tuple[np.ndarray, float]:
    """
    Distance of each antenna from the array centre, and the normalising maximum.

    These are the *inputs* to _geo_score, returned in the response because
    geo_score alone hides its own compression: the normalisation is set by the
    single most distant unflagged antenna, so in an extended configuration
    every antenna in the core scores near the top of the range while their
    actual separations differ by hundreds of metres. distance_from_centre_m
    preserves that separation.

    Args:
        positions:    Shape (3, n_ant) ECEF XYZ in metres (output of tb.getcol).
        flagged_rows: Length n_ant booleans — True if FLAG_ROW is set.

    Returns:
        (distances, max_dist) — distances shape (n_ant,) in metres, for every
        antenna including flagged ones; max_dist is the maximum over unflagged
        antennas only (0.0 if none are unflagged).
    """
    n_ant = len(flagged_rows)
    active = np.array([not f for f in flagged_rows], dtype=bool)
    if n_ant == 0 or not active.any():
        return np.zeros(n_ant, dtype=np.float64), 0.0

    # positions shape: (3, n_ant) → transpose to (n_ant, 3)
    pos_t = positions.T  # (n_ant, 3)
    centre = np.median(pos_t[active], axis=0)  # (3,)
    distances = np.linalg.norm(pos_t - centre, axis=1)  # (n_ant,)
    return distances, float(distances[active].max())


def _geo_score(positions: np.ndarray, flagged_rows: list[bool]) -> np.ndarray:
    """
    Compute geometry scores for each antenna.

    Args:
        positions:    Shape (3, n_ant) ECEF XYZ in metres (output of tb.getcol).
        flagged_rows: Length n_ant booleans — True if FLAG_ROW is set.

    Returns:
        scores: Shape (n_ant,) float64. Flagged antennas score 0.0.
    """
    n_ant = len(flagged_rows)
    scores = np.zeros(n_ant, dtype=np.float64)

    active = np.array([not f for f in flagged_rows], dtype=bool)
    if n_ant == 0 or not active.any():
        return scores  # empty or all flagged — return zeros

    distances, max_dist = _geo_distances(positions, flagged_rows)

    if max_dist == 0.0:
        # All active antennas at the same position — equal scores
        scores[active] = n_ant
        return scores

    scores[active] = (1.0 - distances[active] / max_dist) * n_ant
    return scores


def _flag_score(
    ant_names: list[str],
    flagdata_summary: dict,
) -> np.ndarray:
    """
    Compute flagging scores from a casatasks.flagdata summary dict.

    Args:
        ant_names:        Antenna names in ANTENNA table order.
        flagdata_summary: Return value of flagdata(mode='summary').
                          Expected to have an 'antenna' sub-dict keyed by name,
                          each value a dict with 'flagged' and 'total' keys.

    Returns:
        scores: Shape (n_ant,) float64.
    """
    n_ant = len(ant_names)
    scores = np.zeros(n_ant, dtype=np.float64)
    if n_ant == 0:
        return scores

    ant_summary = flagdata_summary.get("antenna", {}) if isinstance(flagdata_summary, dict) else {}
    if not isinstance(ant_summary, dict) or not ant_summary:
        return scores

    good = np.zeros(n_ant, dtype=np.float64)
    for i, name in enumerate(ant_names):
        stats = ant_summary.get(name)
        if isinstance(stats, dict):
            total = _finite_float(stats.get("total", 0))
            flagged = _finite_float(stats.get("flagged", 0))
            if total is not None and flagged is not None and total > 0.0:
                good[i] = max(0.0, total - flagged)

    max_good = float(good.max())
    if max_good > 0:
        scores = (good / max_good) * n_ant

    return scores


# ---------------------------------------------------------------------------
# Main tool function
# ---------------------------------------------------------------------------


def run(
    ms_path: str,
    field: str = "",
    use_geometry: bool = True,
    use_flagging: bool = True,
    spw: str = "",
) -> dict:
    """
    Select the best reference antenna from the MS.

    Args:
        ms_path:      Path to Measurement Set (usually a cal_only.ms).
        field:        CASA field selection string for flagging heuristic.
                      Empty string = all fields.
        use_geometry: Score by distance from array centre.
        use_flagging: Score by unflagged data fraction.
        spw:          CASA SpW selection string for flagging heuristic
                      (empty string = all SpWs; ':chan' allowed).

    Returns:
        Standard response envelope with 'refant', 'refant_list', and
        'ranked' array (full per-antenna score breakdown).
    """
    from ms_inspect.util.formatting import field as fmt_field  # avoid name clash

    spw = normalize_spw_sel(spw).strip()
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []

    # ------------------------------------------------------------------
    # Read ANTENNA table: positions, names, FLAG_ROW
    # ------------------------------------------------------------------
    with open_table(ms_str + "/ANTENNA") as tb:
        casa_calls.append("tb.open(ANTENNA) → getcol(NAME, POSITION, FLAG_ROW)")
        ant_names: list[str] = list(tb.getcol("NAME"))
        positions: np.ndarray = tb.getcol("POSITION")  # shape (3, n_ant)
        try:
            flag_row: list[bool] = list(tb.getcol("FLAG_ROW"))
        except Exception:
            flag_row = [False] * len(ant_names)
            warnings.append(
                "FLAG_ROW column absent from ANTENNA subtable — assuming all antennas active."
            )

    n_ant = len(ant_names)

    # Report excluded antennas
    excluded = [ant_names[i] for i, f in enumerate(flag_row) if f]
    if excluded:
        warnings.append(
            f"Antennas excluded (FLAG_ROW=True): {excluded}. "
            "These are removed from the geometry score centre calculation."
        )

    # ------------------------------------------------------------------
    # Geometry score
    # ------------------------------------------------------------------
    if use_geometry:
        geo_scores = _geo_score(positions, flag_row)
        geo_distances, max_distance_m = _geo_distances(positions, flag_row)
    else:
        geo_scores = np.zeros(n_ant, dtype=np.float64)
        geo_distances, max_distance_m = np.zeros(n_ant, dtype=np.float64), 0.0

    # ------------------------------------------------------------------
    # Flagging score
    # ------------------------------------------------------------------
    flag_scores = np.zeros(n_ant, dtype=np.float64)
    if n_ant == 0:
        use_flagging = False
    elif use_flagging:
        fallback_msg = (
            "Falling back to geometry-only scoring."
            if use_geometry
            else "No scoring heuristic remains available."
        )
        try:
            from casatasks import flagdata  # type: ignore[import]

            flagdata_kwargs: dict = dict(
                vis=ms_str,
                mode="summary",
                flagbackup=False,
                savepars=False,
            )
            if field:
                flagdata_kwargs["field"] = field
            if spw:
                flagdata_kwargs["spw"] = spw

            summary = flagdata(**flagdata_kwargs)
            field_sel_str = field if field else "<all fields>"
            spw_sel_str = spw if spw else "<all spws>"
            casa_calls.append(
                f"casatasks.flagdata(vis=..., mode='summary', "
                f"field='{field_sel_str}', spw='{spw_sel_str}')"
            )
            ant_summary = summary.get("antenna") if isinstance(summary, dict) else None
            has_antenna_stats = isinstance(ant_summary, dict) and any(
                isinstance(ant_summary.get(name), dict)
                and _pos_finite(ant_summary[name].get("total"))
                for name in ant_names
            )
            if not has_antenna_stats:
                spw_note = f", spw='{spw}'" if spw else ""
                warnings.append(
                    f"flagdata(mode='summary') returned no per-antenna statistics for "
                    f"field='{field_sel_str}'{spw_note}. {fallback_msg}"
                )
                use_flagging = False
            else:
                flag_scores = _flag_score(ant_names, summary)

        except ImportError:
            warnings.append(
                "casatasks not available — flagging score skipped. "
                + (
                    "Geometry score only."
                    if use_geometry
                    else "No scoring heuristic remains available."
                )
            )
            use_flagging = False
        except Exception as e:
            warnings.append(f"flagdata(mode='summary') failed ({e}). {fallback_msg}")
            use_flagging = False

    # ------------------------------------------------------------------
    # Combined score and ranking
    # ------------------------------------------------------------------
    scored = use_geometry or use_flagging
    combined = geo_scores + flag_scores
    rank_order = np.argsort(combined)[::-1] if scored else np.arange(n_ant)

    ranked = []
    for rank_idx, ant_idx in enumerate(rank_order):
        ranked.append(
            {
                "antenna": ant_names[ant_idx],
                "distance_from_centre_m": (
                    round(float(geo_distances[ant_idx]), 2) if use_geometry else None
                ),
                # null, not 0.0: 0.0 means maximally distant / flagged, null means not measured
                "geo_score": round(float(geo_scores[ant_idx]), 4) if use_geometry else None,
                # null, not 0.0: 0.0 means 100% flagged, null means not measured
                "flag_score": round(float(flag_scores[ant_idx]), 4) if use_flagging else None,
                "combined_score": round(float(combined[ant_idx]), 4) if scored else None,
                "rank": (rank_idx + 1) if scored else None,
                "flag_row": bool(flag_row[ant_idx]),
            }
        )

    refant_list = [r["antenna"] for r in ranked] if scored else []
    best = refant_list[0] if refant_list else None

    # Completeness flag: UNAVAILABLE when empty or unscored, COMPLETE if both
    # heuristics used, PARTIAL/INFERRED when only one ran.
    refant_note: str | None = None
    if n_ant == 0:
        refant_flag = "UNAVAILABLE"
        refant_note = "ANTENNA subtable has no rows."
        warnings.append("ANTENNA subtable is empty — no reference antenna available.")
    elif not scored:
        refant_flag = "UNAVAILABLE"
        refant_note = "Neither geometry nor flagging scoring was available; ranking is unscored."
        if not any("No scoring heuristic remains available" in w for w in warnings):
            warnings.append(
                "Both geometry and flagging heuristics are disabled — ranking is unscored."
            )
    elif use_geometry and use_flagging:
        refant_flag = "COMPLETE"
    elif excluded:
        refant_flag = "PARTIAL"
    else:
        refant_flag = "INFERRED"

    data = {
        "refant": fmt_field(best, flag=refant_flag, note=refant_note),
        "refant_list": fmt_field(refant_list, flag=refant_flag, note=refant_note),
        "n_antennas": n_ant,
        # geo_score is (1 - distance/max_distance_m) * n_antennas, so it
        # saturates near 1 * n_antennas for the whole core whenever
        # max_distance_m is large. These two fields are that computation's
        # inputs; use them when the top of the ranking is closely spaced.
        "max_distance_m": (
            round(float(max_distance_m), 2) if (use_geometry and n_ant > 0) else None
        ),
        "use_geometry": use_geometry,
        "use_flagging": use_flagging,
        "field_selection": field if field else "<all fields>",
        "spw": spw,
        "ranked": ranked,
    }

    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data=data,
        warnings=warnings,
        casa_calls=casa_calls,
    )
