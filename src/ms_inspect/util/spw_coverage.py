"""
util/spw_coverage.py — Solve-vs-target spectral-window coverage guardrail.

A calibration solve (bandpass / delay / gain) produces a caltable that is later
applied to the science target and the phase-transfer calibrators. If the field
solved on does not carry the spectral windows those downstream fields need, the
applied solution flags the uncovered SpWs — and the failure typically surfaces
several stages later (e.g. as fluxscale "Cannot find solutions for transfer
field(s)") rather than at solve time.

The pathological case (observed in practice): a single source recorded
under two field IDs with *disjoint* SpWs — 3C286 as field 0 (SpWs 0,1) and field
1 (SpWs 2-9) — where the target lives only in 2-9. Solving the bandpass on field
0 silently flagged everything downstream.

This module surfaces the cal-field-vs-target SpW sets at solve time. The set math
(`evaluate_coverage`) is pure and CASA-free; `check_spw_coverage` is the thin
msmd wrapper used by the ms_modify solve tools.

Policy:
  * SpW-coverage mismatches are WARN-only (returned to the caller's warnings[]).
  * A target SpW that is fully flagged on every target/transfer field was
    dropped on purpose; it is left out of the check and named in a note.
  * If the target/transfer fields cannot be inferred from intents and the caller
    passed no explicit target_fields, the wrapper STOPS (raises ComputationError)
    rather than guessing — the agent surfaces it to the user.
  * If msmd cannot be opened at all (no CASA, stub MS, script-generation on a
    path without metadata), the check degrades silently to no warnings.
"""

from __future__ import annotations

import logging

from ms_inspect.exceptions import ComputationError
from ms_inspect.util.casa_context import open_msmd, open_table
from ms_inspect.util.conversions import corr_codes_to_labels, is_full_stokes
from ms_inspect.util.formatting import normalize_field_sel
from ms_inspect.util.selection import (
    corr_codes_by_ddid,
    match_field_names,
    parse_spw_ids_unbounded,
)

logger = logging.getLogger(__name__)

# CASA intent substrings that mark a field whose data the solve will be applied
# to: the science target and the phase calibrator (whose gains transfer to the
# target). Matched case-insensitively against msmd.intentsforfield().
_TARGET_INTENT_TOKENS = ("TARGET",)  # OBSERVE_TARGET#ON_SOURCE
_TRANSFER_INTENT_TOKENS = ("CALIBRATE_PHASE",)  # phase ref transferred to target


# ---------------------------------------------------------------------------
# Pure set math — no CASA
# ---------------------------------------------------------------------------


def evaluate_coverage(
    solve_spws: set[int],
    target_spws: set[int],
    selected_spws: set[int] | None,
    solve_label: str,
    target_label: str,
) -> list[str]:
    """Compare solve-field SpW coverage against the target's SpWs.

    When `selected_spws` is explicitly given, both solve and target SpWs are
    scoped to `selected_spws` so deliberate subset calibrations (e.g. excluding
    spectral-line or setup SpWs under do_split=False) do not trigger false-alarm
    warnings to widen the selection. Still warns if the solve field loses all
    SpWs, if the selection has zero overlap with target SpWs, or if the solve
    field lacks any target SpW inside the selection.

    Args:
        solve_spws:    SpWs the solve field(s) actually carry (no spw selection
                       applied yet).
        target_spws:   Union of SpWs over the science-target / transfer fields.
        selected_spws: Top-level SpW IDs from an explicit `spw` selection, or
                       None when the caller selected all SpWs.
        solve_label:   Human label for the solve field(s) (for the message).
        target_label:  Human label for the target/transfer field(s).

    Returns:
        List of warning strings (possibly empty). Never raises.
    """
    warnings: list[str] = []

    effective_solve = solve_spws if selected_spws is None else (solve_spws & selected_spws)
    effective_target = target_spws if selected_spws is None else (target_spws & selected_spws)

    if not effective_solve:
        warnings.append(
            f"SpW selection leaves no SpWs to solve on field(s) {solve_label} "
            f"(field carries {sorted(solve_spws)}, selection kept "
            f"{sorted(selected_spws) if selected_spws is not None else 'all'}). "
            "The solve will produce no usable solutions."
        )
        return warnings

    if selected_spws is not None and target_spws and not effective_target:
        warnings.append(
            f"SpW selection {sorted(selected_spws)} has no overlap with target/transfer "
            f"field(s) {target_label} (which carry SpWs {sorted(target_spws)}). "
            "Solutions from this solve will not apply to the target."
        )
        return warnings

    uncovered = effective_target - effective_solve
    if uncovered:
        warnings.append(
            f"SpW coverage gap: solve field(s) {solve_label} cover SpWs "
            f"{sorted(effective_solve)}, but target/transfer field(s) {target_label} need "
            f"SpWs {sorted(effective_target)}. SpWs {sorted(uncovered)} are uncovered — "
            "applying these solutions will flag those SpWs on the downstream fields. "
            "Solve on a field that shares the target's SpWs."
        )

    return warnings


# ---------------------------------------------------------------------------
# msmd wrapper
# ---------------------------------------------------------------------------

_FLAG_CHUNK = 10_000


def _fully_flagged_spws(ms_path: str, field_ids: set[int], spws: set[int]) -> set[int]:
    """Of `spws`, those with no unflagged sample on any of `field_ids`.

    Reads FLAG in row chunks and stops at the first unflagged sample, so an
    SpW with live data costs one chunk. Only called on SpWs that would
    otherwise raise a coverage warning.
    """
    if not spws or not field_ids:
        return set()
    with open_table(ms_path + "/DATA_DESCRIPTION") as tb:
        dd_spw = [int(x) for x in tb.getcol("SPECTRAL_WINDOW_ID")]
    fields = ",".join(str(f) for f in sorted(field_ids))
    out: set[int] = set()
    with open_table(ms_path) as tb:
        for spw in sorted(spws):
            dds = [i for i, s in enumerate(dd_spw) if s == spw]
            if not dds:
                continue
            ddl = ",".join(str(d) for d in dds)
            sub = tb.query(f"FIELD_ID IN [{fields}] && DATA_DESC_ID IN [{ddl}]")
            try:
                n = int(sub.nrows())
                if n == 0:
                    continue
                live = False
                for start in range(0, n, _FLAG_CHUNK):
                    flag = sub.getcol("FLAG", startrow=start, nrow=min(_FLAG_CHUNK, n - start))
                    if not flag.all():
                        live = True
                        break
                if not live:
                    out.add(spw)
            finally:
                sub.close()
    return out


def _full_stokes_spws(ms_path: str) -> set[int] | None:
    """SpW IDs with full-Stokes (4-correlation) cross-hands, or None if unreadable."""
    try:
        with open_table(ms_path + "/DATA_DESCRIPTION") as tb:
            dd_spw = [int(x) for x in tb.getcol("SPECTRAL_WINDOW_ID")]
        codes_by_dd = corr_codes_by_ddid(ms_path)
    except Exception:
        logger.debug("Full-Stokes SpW probe failed for %s", ms_path)
        return None
    return {
        spw_id
        for spw_id, codes in zip(dd_spw, codes_by_dd, strict=False)
        if is_full_stokes(corr_codes_to_labels(codes))
    }


def _resolve_field_ids(msmd, field_sel: str, nfields: int) -> set[int]:
    """Resolve a CASA field selection (names, wildcards, IDs, ranges) to field IDs."""
    sel = normalize_field_sel(field_sel or "").strip()
    if not sel or sel == "*":
        return set(range(nfields))
    names: list[str] | None = None
    try:
        names = [str(n) for n in msmd.fieldnames()]
    except Exception:
        names = None

    ids: set[int] = set()
    for raw_tok in sel.split(","):
        tok = raw_tok.strip()
        if not tok:
            continue
        if names is not None:
            try:
                ids.update(match_field_names(names, tok))
                continue
            except ValueError:
                exact = [i for i, nm in enumerate(names) if nm == tok]
                if exact:
                    ids.update(exact)
                    continue
        if tok.isascii() and tok.isdigit():
            fid = int(tok)
            if 0 <= fid < nfields:
                ids.add(fid)
        else:
            try:
                ids.update(int(i) for i in msmd.fieldsforname(tok) if 0 <= int(i) < nfields)
            except Exception:
                logger.debug("fieldsforname(%r) failed; ignoring token", tok)
    return ids


def _intent_targets(msmd, all_ids: set[int], solve_ids: set[int]) -> set[int]:
    """Infer target/transfer field IDs from intents, excluding the solve fields."""
    tokens = tuple(t.upper() for t in (_TARGET_INTENT_TOKENS + _TRANSFER_INTENT_TOKENS))
    targets: set[int] = set()
    for fid in all_ids:
        try:
            intents = msmd.intentsforfield(fid)
        except Exception:
            continue
        joined = " ".join(str(i).upper() for i in intents)
        if any(tok in joined for tok in tokens):
            targets.add(fid)
    return targets - solve_ids


def check_spw_coverage(
    ms_path: str,
    solve_field: str,
    spw_sel: str,
    target_fields: str = "",
    require_cross_hands: bool = False,
) -> list[str]:
    """Warn when the solve field's SpWs don't cover the target's SpWs.

    Args:
        ms_path:             MS the solve runs on.
        solve_field:         CASA field selection being solved on.
        spw_sel:             CASA spw selection for the solve ('' = all).
        target_fields:       Optional explicit CASA field selection for the
                             science-target / transfer fields. Empty = infer
                             from intents.
        require_cross_hands: When True (for polcal / KCROSS), scope coverage
                             to full-Stokes (4-correlation) SpWs on mixed-pol
                             MSs, or warn if the MS has no full-Stokes SpWs.

    Returns:
        Warning strings for the caller's warnings[] (possibly empty).

    Raises:
        ComputationError: target/transfer fields could not be inferred from
            intents and no explicit target_fields was given (STOP-and-ask).
    """
    prefix_warnings: list[str] = []
    try:
        with open_msmd(ms_path) as msmd:
            nfields = int(msmd.nfields())
            all_ids = set(range(nfields))
            solve_ids = _resolve_field_ids(msmd, solve_field, nfields)

            if target_fields and target_fields.strip():
                target_ids = _resolve_field_ids(msmd, target_fields, nfields) - solve_ids
                inferred = False
            else:
                target_ids = _intent_targets(msmd, all_ids, solve_ids)
                inferred = True

            if not target_ids:
                if inferred:
                    raise ComputationError(
                        "Cannot infer the science-target / transfer fields from "
                        "intents (no OBSERVE_TARGET or CALIBRATE_PHASE found, or they "
                        "coincide with the solve field). Cannot verify SpW coverage — "
                        "pass target_fields explicitly (e.g. the science target and "
                        "phase-calibrator field names).",
                        ms_path=ms_path,
                    )
                # Explicit target_fields resolved to nothing useful → nothing to check.
                return []

            def _spws(ids: set[int]) -> set[int]:
                out: set[int] = set()
                for fid in ids:
                    try:
                        out.update(int(s) for s in msmd.spwsforfield(fid))
                    except Exception:
                        continue
                return out

            solve_spws = _spws(solve_ids)
            target_spws = _spws(target_ids)
            solve_label = solve_field or "(all)"
            target_label = (
                target_fields.strip()
                if (target_fields and target_fields.strip())
                else f"{sorted(target_ids)} (inferred from intents)"
            )

            if require_cross_hands:
                full_pol_spws = _full_stokes_spws(ms_path)
                if full_pol_spws is not None:
                    if full_pol_spws:
                        orig_target_spws = set(target_spws)
                        orig_solve_spws = set(solve_spws)
                        target_spws &= full_pol_spws
                        solve_spws &= full_pol_spws
                        if orig_target_spws and not target_spws:
                            prefix_warnings.append(
                                f"Target/transfer field(s) {target_label} carry no full-Stokes "
                                f"(4-correlation) SpWs (target carries {sorted(orig_target_spws)}, "
                                f"full-Stokes SpWs in MS: {sorted(full_pol_spws)}); cross-hand / "
                                "polarization calibration requires full-Stokes correlations."
                            )
                        if orig_solve_spws and not solve_spws:
                            prefix_warnings.append(
                                f"Solve field(s) {solve_label} carry no full-Stokes "
                                f"(4-correlation) SpWs (solve carries {sorted(orig_solve_spws)}, "
                                f"full-Stokes SpWs in MS: {sorted(full_pol_spws)}); cross-hand / "
                                "polarization calibration requires full-Stokes correlations."
                            )
                    else:
                        prefix_warnings.append(
                            "No spectral windows in this MS carry full-Stokes (4-correlation) "
                            "cross-hands; cross-hand / polarization calibration requires "
                            "full-Stokes correlations."
                        )

            try:
                selected_spws = parse_spw_ids_unbounded(spw_sel, channels="strip")
            except ValueError as exc:
                prefix_warnings.append(
                    f"Could not parse spw={spw_sel!r} for SpW-coverage check ({exc}); "
                    f"verify manually that solve field(s) {solve_label} (SpWs "
                    f"{sorted(solve_spws)}) cover target/transfer field(s) {target_label} "
                    f"(SpWs {sorted(target_spws)})."
                )
                return prefix_warnings

            effective_solve = solve_spws if selected_spws is None else (solve_spws & selected_spws)
            effective_target = (
                target_spws if selected_spws is None else (target_spws & selected_spws)
            )
            try:
                dropped = _fully_flagged_spws(
                    ms_path, target_ids, effective_target - effective_solve
                )
            except Exception:
                # FLAG unreadable: check every SpW rather than lose the check.
                logger.debug("Fully-flagged SpW probe failed for %s", ms_path)
                dropped = set()
            target_spws -= dropped
    except ComputationError:
        raise
    except Exception:
        # No CASA, stub MS, or metadata unavailable — degrade to no check.
        logger.debug("SpW coverage check skipped: msmd unavailable for %s", ms_path)
        return []

    out = prefix_warnings + evaluate_coverage(
        solve_spws, target_spws, selected_spws, solve_label, target_label
    )
    if dropped:
        out.append(
            f"SpWs {sorted(dropped)} are fully flagged on target/transfer field(s) "
            f"{target_label}; left out of the coverage check."
        )
    return out
