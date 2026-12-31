"""
tools/workflow_status.py — ms_workflow_status

Rolls up the state of an MS + workdir into a single next-step label.

The stage state comes from workdir/stage_log.jsonl, which the generated
scripts append to as they complete — not from a fixed list of caltable names,
since the caltable path is an argument to every writing tool and belongs to
the caller.

Two kinds of fact, kept apart on purpose:

- The stage log says which stages COMPLETED. It is history, written by the job
  that did the work. Nothing else can supply this — an MS on disk does not
  record which tool produced it.
- The MS probes (intents, CORRECTED_DATA) say what is TRUE NOW. A live read
  beats a log line if someone deleted a column after the fact.

A workdir with no stage log reads as nothing done. That is deliberate: the
system assumes the reduction is driven end to end by these tools. It does mean
a workdir created before the stage log existed cannot be resumed here.

With stokes='IQUV' the chain gains two steps between the target applycal and
the first image, by the same presence rule: 'polcal' until a cross-hand delay
(gaincal, gaintype KCROSS), a leakage solve (polcal, poltype Df*), and an
absolute EVPA solve (polcal, poltype Xf) are recorded, then
'applycal_pol_target' until an applycal on the target MS records all three
kinds of table in pol_types. The solve kind comes from the keys the tools
record, never from a filename.

The target steps count by field. An applycal, polarisation apply or postcal
check on the target MS counts only for the fields its recorded ``field``
selection names, and the step is done when those fields together cover every
target field (fields with an OBSERVE_TARGET intent; every field when the MS has
no such intent). A calibrator-only applycal on the full MS therefore does not
satisfy the target step. This is still a presence rule: it reads which fields
were recorded, never the measured values.
"""

from __future__ import annotations

from pathlib import Path

from ms_inspect.util.calibrators import role_from_intents
from ms_inspect.util.casa_context import open_msmd, open_table
from ms_inspect.util.formatting import field, response_envelope
from ms_inspect.util.selection import format_spw_ranges
from ms_inspect.util.stage_log import STAGE_LOG_NAME, completed_stages, products_for, read_stage_log
from ms_inspect.util.workflow_state import (
    APPLYCAL_STAGE as _APPLYCAL,
)
from ms_inspect.util.workflow_state import (
    POSTCAL_STAGES as _POSTCAL_STAGES,
)
from ms_inspect.util.workflow_state import (
    SpwCoverage,
    active_applycal_coverage,
    entry_spw_sel,
    evaluate_spw_coverage,
    probe_field_observed_spws,
)
from ms_inspect.util.workflow_state import (
    entry_measurement as _measurement,
)
from ms_inspect.util.workflow_state import (
    entry_same_ms as _same_ms,
)
from ms_inspect.util.workflow_state import (
    flagmanager_restore_kind as _flagmanager_restore_kind,
)
from ms_inspect.util.workflow_state import (
    probe_target_fields as _probe_target_fields,
)
from ms_inspect.util.workflow_state import (
    target_postcal_checked as _target_postcal_checked,
)

TOOL_NAME = "ms_workflow_status"

#: Stage names as the writing tools record them.
_IMPORT = "import_asdm"
_INTENTS = "set_intents"
_PREFLAG = "preflag"
_PRIORCALS = "priorcals"
_SETJY = "setjy"
_SETJY_POLCAL = "setjy_polcal"
_INITIAL_BANDPASS = "initial_bandpass"
_INITIAL_RFLAG = "initial_rflag"
_TCLEAN = "tclean"

#: Final-solve stages. Multi-calibrator reductions require all three; single-calibrator
#: reductions (no transfer calibrator for fluxscale) complete with bandpass + final
#: amplitude-and-phase gaincal (gaintype='G', calmode='ap').
_FINAL_SOLVES = ("gaincal", "bandpass", "fluxscale")

#: Polarisation steps, by the kind each recorded line names.
_POL_KCROSS = "Kcross"
_POL_DTERMS = "Df"
_POL_XF = "Xf"
_POLCAL = "polcal"
_GAINCAL = "gaincal"
_CAL_ROLES = frozenset(
    {
        "flux",
        "amplitude",
        "bandpass",
        "phase",
        "delay",
        "polangle",
        "polleakage",
        "polarization",
    }
)


def _is_flagmanager_restore(entry: dict, target: Path) -> bool:
    """True when a completed flagmanager restore invalidates prior applycal state on ``target``."""
    return _flagmanager_restore_kind(entry, target) == "applycal"


def _has_final_ap_gain_solve(entries: list[dict]) -> tuple[bool, int]:
    """(latest gaincal(gaintype='G', calmode='ap') succeeded, unkeyed G-solve count).

    Tracks the latest entry per canonical product path so a failed retry
    (exists=False) invalidates an earlier success on the same caltable.
    """
    latest_by_product: dict[str, dict] = {}
    for entry in entries:
        if entry.get("stage") != _GAINCAL:
            continue
        prod = entry.get("product")
        if isinstance(prod, str) and prod.strip():
            try:
                key = str(Path(prod).expanduser().resolve())
            except Exception:
                key = prod.strip()
        else:
            key = f"__anon_{len(latest_by_product)}"
        latest_by_product[key] = entry

    has_ap = False
    unkeyed_g = 0
    for entry in latest_by_product.values():
        if entry.get("exists") is not True:
            continue
        m = _measurement(entry)
        params = entry.get("params") if isinstance(entry.get("params"), dict) else {}
        gt = str(m.get("gaintype") or params.get("gaintype") or "").strip().upper()
        cm = str(m.get("calmode") or params.get("calmode") or "").strip().lower()
        if gt == "G":
            if cm == "ap":
                has_ap = True
            elif not cm:
                unkeyed_g += 1
    return has_ap, unkeyed_g


def _probe_calibrator_count(
    target_ms: Path,
    ms_valid: bool,
    cal_ms: Path,
    calibrators_ms_present: bool,
    inplace_cal_mode: bool,
    target_names: list[str] | None,
    target_ids: set[int] | None,
    target_fields_note: str | None,
) -> int | None:
    """Count distinct calibrator field names. None when ambiguous or unreadable."""
    probe_path: Path | None = None
    is_cal_split = False
    if calibrators_ms_present and not inplace_cal_mode and (cal_ms / "FIELD").exists():
        probe_path = cal_ms
        is_cal_split = True
    elif ms_valid and (target_ms / "FIELD").exists():
        probe_path = target_ms

    if probe_path is not None:
        try:
            with open_msmd(str(probe_path)) as msmd:
                names = [str(n) for n in msmd.fieldnames()]
                scans = [int(s) for s in msmd.scannumbers()]
                if scans:
                    active_fids = {int(f) for s in scans for f in msmd.fieldsforscan(s)}
                else:
                    active_fids = set(range(len(names)))
                cal_names: set[str] = set()
                has_explicit_cal_intent = False
                for fid in active_fids:
                    if not (0 <= fid < len(names)):
                        continue
                    is_target_fid = (
                        not is_cal_split
                        and target_fields_note is None
                        and target_ids is not None
                        and fid in target_ids
                    )
                    try:
                        f_intents = [str(x) for x in msmd.intentsforfield(fid)]
                    except Exception:
                        f_intents = []
                    non_unspec = [
                        i
                        for i in f_intents
                        if i.strip() and i.split("#", 1)[0].strip().upper() != "UNSPECIFIED"
                    ]
                    if non_unspec:
                        roles = set(role_from_intents(non_unspec))
                        if not (roles & _CAL_ROLES):
                            continue
                        has_explicit_cal_intent = True
                    elif is_target_fid or (not is_cal_split and target_fields_note is not None):
                        continue
                    cal_names.add(names[fid])
                if (
                    not is_cal_split
                    and target_fields_note is not None
                    and not has_explicit_cal_intent
                ):
                    return None
                return len(cal_names)
        except Exception:
            pass
    if target_fields_note is None and target_names is not None and target_ids is not None:
        non_target = set(range(len(target_names))) - target_ids
        return len({target_names[i] for i in non_target if 0 <= i < len(target_names)})
    return None


def _pol_solves_state(entries: list[dict]) -> tuple[list[str], int]:
    """(pol solves completed, unkeyed solve line count).

    Tracks the latest entry per canonical product path for gaincal/polcal solves
    so a failed retry (exists=False) invalidates an earlier success on that
    caltable.
    """
    latest_solve_by_key: dict[tuple[str, str], dict] = {}
    unkeyed = 0

    for idx, e in enumerate(entries):
        stage = e.get("stage")
        if stage not in (_GAINCAL, _POLCAL):
            continue
        prod = e.get("product")
        if isinstance(prod, str) and prod.strip():
            try:
                prod_key = str(Path(prod).expanduser().resolve())
            except Exception:
                prod_key = prod.strip()
        else:
            prod_key = f"__anon_{idx}"
        latest_solve_by_key[(stage, prod_key)] = e

    solves: set[str] = set()
    for e in latest_solve_by_key.values():
        if e.get("exists") is not True:
            continue
        stage = e.get("stage")
        m = _measurement(e)
        params = e.get("params") if isinstance(e.get("params"), dict) else {}
        if stage == _GAINCAL:
            raw_gt = m.get("gaintype")
            if raw_gt is None or (isinstance(raw_gt, str) and not raw_gt.strip()):
                raw_gt = params.get("gaintype")
            gt = raw_gt.strip().upper() if isinstance(raw_gt, str) else ""
            if not gt:
                unkeyed += 1
            elif gt == "KCROSS":
                solves.add(_POL_KCROSS)
        elif stage == _POLCAL:
            raw_pt = m.get("poltype")
            if raw_pt is None or (isinstance(raw_pt, str) and not raw_pt.strip()):
                raw_pt = params.get("poltype")
            pt = raw_pt.strip() if isinstance(raw_pt, str) else ""
            if not pt:
                unkeyed += 1
            elif pt.lower().startswith("df"):
                solves.add(_POL_DTERMS)
            elif pt.upper().startswith("X"):
                solves.add(_POL_XF)

    order = (_POL_KCROSS, _POL_DTERMS, _POL_XF)
    return [k for k in order if k in solves], unkeyed


def _format_uncalibrated_spw_map(
    uncovered_by_field: dict[int, set[int] | None],
    cov_by_field: dict[int, SpwCoverage],
    names: list[str],
) -> dict[str, list[int] | str]:
    """Format uncovered target SpWs per field name without producing empty-range strings."""
    out: dict[str, list[int] | str] = {}
    for fid, missing in uncovered_by_field.items():
        fname = names[fid] if fid < len(names) else str(fid)
        if missing is not None:
            out[fname] = sorted(missing)
        else:
            cov = cov_by_field.get(fid, SpwCoverage.empty())
            if cov.is_empty():
                out[fname] = "all (none applied)"
            else:
                out[fname] = f"unknown (only SpWs '{cov.format_covered()}' applied)"
    return out


def _format_partial_spw_warning(
    label: str,
    uncovered_by_field: dict[int, set[int] | None],
    cov_by_field: dict[int, SpwCoverage],
    names: list[str],
) -> str:
    """Build a concise warning summarizing partial SpW coverage across target fields."""
    details: list[str] = []
    for fid, missing in uncovered_by_field.items():
        fname = names[fid] if fid < len(names) else str(fid)
        cov = cov_by_field.get(fid, SpwCoverage.empty())
        if missing is not None:
            details.append(
                f"{fname!r}: covered {cov.format_covered()}, "
                f"uncalibrated '{format_spw_ranges(missing)}'"
            )
        elif cov.is_empty():
            details.append(f"{fname!r}: none applied")
        else:
            details.append(
                f"{fname!r}: only SpWs '{cov.format_covered()}' applied (MS SpW probe unavailable)"
            )
    return f"Partial {label} SpW coverage on target field(s): {'; '.join(details)}."


def _initial_rflag_mode(entries: list[dict]) -> str | None:
    """``mode`` of the latest completed initial_rflag line: 'skipped_no_model', else 'flagged'."""
    mode: str | None = None
    for e in entries:
        if e.get("exists") is True and e.get("stage") == _INITIAL_RFLAG:
            mode = str(_measurement(e).get("mode") or "flagged")
    return mode


def _preflag_was_inplace(entries: list[dict]) -> bool:
    """True when the latest completed preflag entry recorded ``do_split=False``."""
    inplace = False
    for e in entries:
        if e.get("exists") is not True or e.get("stage") != _PREFLAG:
            continue
        m = e.get("measurement")
        inplace = isinstance(m, dict) and m.get("do_split") is False
    return inplace


def _initial_bandpass_on(entries: list[dict], target: Path) -> bool:
    """True when a completed initial_bandpass entry wrote ``CORRECTED_DATA`` to ``target``."""
    for e in entries:
        if e.get("exists") is not True or e.get("stage") != _INITIAL_BANDPASS:
            continue
        product = e.get("product")
        if isinstance(product, str) and Path(product).expanduser().resolve() == target:
            return True
    return False


def _probe_corrected(ms_str: str) -> tuple[bool | None, str | None]:
    """Is CORRECTED_DATA present. None (with a reason) if the probe failed.

    The MAIN table always exists on a valid MS, so an exception here is a real
    read failure — a lock, a permission, a half-written table — and must not be
    reported as an absent column.
    """
    try:
        with open_table(ms_str) as tb:
            return "CORRECTED_DATA" in set(tb.colnames()), None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def run(ms_path: str, workdir: str, stokes: str = "I") -> dict:
    # 1. MS valid.
    #
    # Probed, not validated — an absent path is the import_asdm stage, not an
    # error. Every tool that operates ON an MS still validates.
    p = Path(ms_path).expanduser().resolve()
    ms_str = str(p)
    wd = Path(workdir)
    casa_calls: list[str] = []
    warnings: list[str] = []
    if stokes not in ("I", "IQUV"):
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(f"stokes must be 'I' or 'IQUV', not {stokes!r}", ms_path=ms_path)
    pol = stokes == "IQUV"

    ms_valid = (p / "table.info").exists()
    if not ms_valid:
        warnings.append(
            f"'{p}' is not a Measurement Set"
            f" ({'path does not exist' if not p.exists() else 'no table.info'});"
            " reporting the import stage rather than the MS state."
        )

    # ---------------------------------------------------------------- history
    entries = read_stage_log(wd)
    done = completed_stages(entries)
    if not entries:
        warnings.append(
            f"No {STAGE_LOG_NAME} in {wd}. Every stage reads as not yet run."
            " A workdir written before the stage log existed cannot be resumed here."
        )

    # ------------------------------------------------------------- live state
    #
    # Calibration runs on calibrators.ms; the target applycal writes CORRECTED
    # to the MS this tool was given. Both are reported, never merged — they
    # answer different questions.
    calibrators_ms = wd / "calibrators.ms"
    calibrators_ms_present = calibrators_ms.exists() and (calibrators_ms / "table.info").exists()

    corrected_target: bool | None = False
    corrected_target_error: str | None = None
    if ms_valid:
        corrected_target, corrected_target_error = _probe_corrected(ms_str)
        casa_calls.append("tb.open(MAIN) for colnames — target MS")

    corrected_calibrators: bool | None = False
    corrected_calibrators_error: str | None = None
    if calibrators_ms_present:
        corrected_calibrators, corrected_calibrators_error = _probe_corrected(str(calibrators_ms))
        casa_calls.append("tb.open(MAIN) for colnames — calibrators.ms")

    # An absent STATE subtable legitimately means set_intents has not run. A
    # STATE that exists but cannot be read means the PROBE failed, and must not
    # be reported as "not populated" — that would drive the recommendation to
    # re-run set_intents over data that may already have intents.
    intents_populated: bool | None = False
    intents_error: str | None = None
    if (p / "STATE").exists():
        try:
            with open_table(ms_str + "/STATE") as tb:
                casa_calls.append("tb.open(STATE)")
                intents_populated = tb.nrows() > 0
        except Exception as exc:
            intents_populated = None
            intents_error = f"{type(exc).__name__}: {exc}"

    # ------------------------------------------------------------- derivation
    #
    # A failed probe stops the derivation there rather than falling through:
    # below a failed probe every later answer would be inferred from an unknown.
    final_solves_done = [s for s in _FINAL_SOLVES if s in done]
    setjy_done = (_SETJY in done) or (_SETJY_POLCAL in done)
    target_names: list[str] | None = None
    target_ids: set[int] | None = None
    target_fields_error: str | None = None
    target_fields_note: str | None = None
    if ms_valid:
        target_names, target_ids, target_fields_error, target_fields_note = _probe_target_fields(
            ms_str
        )
        casa_calls.append("msmd.fieldnames/intents/fieldsforintent — target fields")
    preflag_inplace = _preflag_was_inplace(entries)
    inplace_cal_mode = preflag_inplace and not calibrators_ms_present
    calibrator_count = _probe_calibrator_count(
        p,
        ms_valid,
        calibrators_ms,
        calibrators_ms_present,
        inplace_cal_mode,
        target_names,
        target_ids,
        target_fields_note,
    )
    fluxscale_required = calibrator_count != 1
    has_ap_gain, unkeyed_g_solves = _has_final_ap_gain_solve(entries)
    final_solves_complete = len(final_solves_done) == len(_FINAL_SOLVES) or (
        not fluxscale_required and "bandpass" in done and has_ap_gain
    )
    names_ = target_names or []
    ids_ = target_ids or set()
    apply_state = active_applycal_coverage(entries, p, names_)
    any_target_apply = apply_state.any_calflag_apply
    unreadable_apply = apply_state.unreadable_fields
    unreadable_apply_spws = apply_state.unreadable_spws

    has_partial_calflag = any(
        (cov := apply_state.calflag_by_field.get(fid)) is not None and cov.is_partial()
        for fid in ids_
    )
    has_partial_pol = pol and any(
        (pcov := apply_state.pol_by_field.get(fid)) is not None and pcov.is_partial()
        for fid in ids_
    )
    has_scoped_postcal = any_target_apply and any(
        e.get("exists") is True
        and _same_ms(e, p)
        and e.get("stage") in _POSTCAL_STAGES
        and entry_spw_sel(e) not in ("", "*")
        for e in entries
    )

    observed_spws_by_field: dict[int, set[int]] | None = None
    n_spw_fallback: int | None = None
    if (
        ms_valid
        and target_fields_error is None
        and ids_
        and (has_partial_calflag or has_partial_pol or has_scoped_postcal)
    ):
        observed_spws_by_field = probe_field_observed_spws(ms_str, ids_)
        casa_calls.append("msmd.spwsforfield + MAIN FLAG — observed target SpWs")
        if observed_spws_by_field is None and (p / "SPECTRAL_WINDOW").exists():
            try:
                with open_table(ms_str + "/SPECTRAL_WINDOW") as tb:
                    n_spw_fallback = int(tb.nrows())
            except Exception:
                n_spw_fallback = None

    target_applied, uncovered_target_by_field = evaluate_spw_coverage(
        apply_state.calflag_by_field,
        ids_,
        observed_spws_by_field,
        n_spw=n_spw_fallback,
        require_applied_when_empty_obs=True,
    )
    target_postcal_checked, unkeyed_postcal, _ = _target_postcal_checked(
        entries,
        p,
        names_,
        ids_,
        observed_spws_by_field=observed_spws_by_field,
        n_spw=n_spw_fallback,
    )
    pol_solves_done, unkeyed_pol_solves = _pol_solves_state(entries)
    unkeyed = unkeyed_pol_solves + apply_state.unkeyed_pol_applies
    pol_applied_target, uncovered_pol_by_field = evaluate_spw_coverage(
        apply_state.pol_by_field,
        ids_,
        observed_spws_by_field,
        n_spw=n_spw_fallback,
        require_applied_when_empty_obs=True,
    )
    has_any_pol_on_target = any(
        not apply_state.pol_by_field.get(fid, SpwCoverage.empty()).is_empty() for fid in ids_
    )
    uncalibrated_target_spws = (
        _format_uncalibrated_spw_map(
            uncovered_target_by_field, apply_state.calflag_by_field, names_
        )
        if (has_partial_calflag and not target_applied)
        else {}
    )
    uncalibrated_pol_target_spws = (
        _format_uncalibrated_spw_map(uncovered_pol_by_field, apply_state.pol_by_field, names_)
        if (pol and has_partial_pol and not pol_applied_target)
        else {}
    )
    pol_solved = (
        _POL_KCROSS in pol_solves_done
        and _POL_DTERMS in pol_solves_done
        and _POL_XF in pol_solves_done
    )
    cal_corrected = corrected_target if inplace_cal_mode else corrected_calibrators
    initial_bp_on_target = inplace_cal_mode and _initial_bandpass_on(entries, p)
    preflag_missing = _PREFLAG not in done or (
        not calibrators_ms_present and not preflag_inplace and _PRIORCALS not in done
    )

    missing_precal_steps: list[str] = []
    if _INTENTS not in done and intents_populated is False:
        missing_precal_steps.append("set_intents")
    if preflag_missing:
        missing_precal_steps.append("preflag")
    if _PRIORCALS not in done:
        missing_precal_steps.append("priorcals")
    if not setjy_done and _INITIAL_BANDPASS not in done:
        missing_precal_steps.append("setjy")
    if _INITIAL_BANDPASS not in done:
        missing_precal_steps.append("initial_bandpass")
    if _INITIAL_RFLAG not in done or cal_corrected is False:
        missing_precal_steps.append("initial_rflag")

    if _IMPORT not in done and not ms_valid:
        next_step = _IMPORT
    elif intents_populated is None:
        next_step = "probe_failed_intents"
    elif _INTENTS not in done and not intents_populated:
        next_step = _INTENTS
    elif preflag_missing:
        next_step = "apply_preflag"
    elif _PRIORCALS not in done:
        next_step = "generate_priorcals"
    elif not setjy_done and _INITIAL_BANDPASS not in done:
        next_step = "setjy"
    elif _INITIAL_BANDPASS not in done:
        next_step = _INITIAL_BANDPASS
    elif cal_corrected is None:
        next_step = (
            "probe_failed_corrected_target"
            if inplace_cal_mode
            else "probe_failed_corrected_calibrators"
        )
    elif _INITIAL_RFLAG not in done or not cal_corrected:
        next_step = "apply_initial_rflag_then_applycal"
    elif not final_solves_complete:
        next_step = "delay_bandpass_gain"
    elif corrected_target is None:
        next_step = "probe_failed_corrected_target"
    elif target_fields_error is not None:
        next_step = "probe_failed_target_fields"
    elif not target_applied or not corrected_target:
        next_step = "applycal_target"
    elif pol and not pol_solved:
        next_step = "polcal"
    elif pol and not pol_applied_target:
        next_step = "applycal_pol_target"
    elif not target_postcal_checked and _TCLEAN not in done:
        next_step = "postcal_target_rfi"
    elif _TCLEAN not in done:
        next_step = "first_image"
    else:
        next_step = "selfcal_or_done"

    if intents_error is not None:
        warnings.append(f"STATE subtable exists but could not be read: {intents_error}")
    if corrected_target_error is not None:
        warnings.append(f"Target MS MAIN table could not be read: {corrected_target_error}")
    if corrected_calibrators_error is not None:
        warnings.append(
            f"calibrators.ms MAIN table could not be read: {corrected_calibrators_error}"
        )

    if target_fields_error is not None:
        warnings.append(f"Target fields could not be read from the MS: {target_fields_error}")
    if unreadable_apply:
        warnings.append(
            f"applycal line(s) on {ms_str} record a field selection that matches no field"
            f" in the MS ({', '.join(unreadable_apply)}). They do not count toward the target."
        )
    if unreadable_apply_spws:
        warnings.append(
            f"applycal line(s) on {ms_str} record an unreadable SpW selection"
            f" ({', '.join(unreadable_apply_spws)}). They do not count toward SpW coverage."
        )
    if uncalibrated_target_spws:
        warnings.append(
            _format_partial_spw_warning(
                "applycal",
                uncovered_target_by_field,
                apply_state.calflag_by_field,
                names_,
            )
        )
    if uncalibrated_pol_target_spws:
        warnings.append(
            _format_partial_spw_warning(
                "polarization applycal",
                uncovered_pol_by_field,
                apply_state.pol_by_field,
                names_,
            )
        )
    if unkeyed_postcal:
        warnings.append(
            f"{unkeyed_postcal} postcal line(s) in {STAGE_LOG_NAME} do not record the field"
            " they ran on. They were written by an older tool and do not count toward the"
            " target spectrum check."
        )

    if not fluxscale_required and not final_solves_complete and unkeyed_g_solves:
        warnings.append(
            f"{unkeyed_g_solves} gaincal(gaintype='G') line(s) in {STAGE_LOG_NAME} do not record"
            " calmode (written by an older tool) and cannot confirm a final calmode='ap' gain"
            " solve on a single-calibrator MS."
        )

    if pol and unkeyed:
        warnings.append(
            f"{unkeyed} gaincal/polcal/applycal line(s) in {STAGE_LOG_NAME} do not record"
            " the solve kind (gaintype, poltype, pol_types). They were written by an older"
            " tool and do not count toward the polarisation steps."
        )

    # The log is history and the MS is now. Where they disagree, say so rather
    # than pick a winner: a stage recorded complete whose product no longer
    # shows in the MS is a real event the next reader needs to see.
    if (
        _PREFLAG in done
        and not calibrators_ms_present
        and not preflag_inplace
        and _PRIORCALS not in done
    ):
        warnings.append(
            f"preflag is recorded complete in the stage log, but calibrators.ms is not present in {wd}."
        )
    if (any_target_apply or (_APPLYCAL in done and not calibrators_ms_present)) and (
        corrected_target is False
    ):
        warnings.append(
            "applycal is recorded complete in the stage log, but CORRECTED_DATA is not"
            f" present on {ms_str}. The log is history; the MS is current state."
        )
    unverified_target_corrected = (
        bool(entries)
        and corrected_target is True
        and not any_target_apply
        and not initial_bp_on_target
    )
    if unverified_target_corrected:
        warnings.append(
            f"CORRECTED_DATA is present on {ms_str}, but {STAGE_LOG_NAME} has no completed"
            " applycal entry for this MS (for example after a failed applycal scratch-column"
            " creation or an upstream split)."
        )

    data = {
        "ms_valid": field(ms_valid),
        "stage_log_present": field(bool(entries)),
        "stages_completed": sorted(done),
        "products_recorded": {stage: products_for(entries, stage) for stage in sorted(done)},
        "intents_populated": (
            field(None, "UNAVAILABLE", note=f"STATE read failed: {intents_error}")
            if intents_populated is None
            else field(intents_populated)
        ),
        "calibrators_ms_present": field(calibrators_ms_present),
        "corrected_populated_target": (
            field(None, "UNAVAILABLE", note=f"MAIN colnames read failed: {corrected_target_error}")
            if corrected_target is None
            else field(
                False,
                "SUSPECT",
                note=(
                    "CORRECTED_DATA column exists on the target MS, but stage_log.jsonl has no"
                    " completed applycal entry for this MS."
                ),
            )
            if unverified_target_corrected
            else field(False)
            if (initial_bp_on_target and not any_target_apply)
            else field(
                False,
                "PARTIAL",
                note=(
                    "CORRECTED_DATA column exists on the target MS, but the recorded applycal"
                    " field/SpW selections do not cover every target field and observed"
                    " unflagged SpW (see target_applied_all_fields and uncalibrated_target_spws)."
                ),
            )
            if (corrected_target is True and any_target_apply and not target_applied)
            else field(corrected_target)
        ),
        "corrected_populated_calibrators": (
            field(
                None,
                "UNAVAILABLE",
                note=f"MAIN colnames read failed: {corrected_calibrators_error}",
            )
            if corrected_calibrators is None
            else field(corrected_calibrators)
        ),
        "missing_precal_steps": missing_precal_steps,
        "initial_rflag_mode": _initial_rflag_mode(entries),
        "final_solves_completed": final_solves_done,
        "fluxscale_required": (
            field(
                fluxscale_required,
                "INFERRED",
                note="calibrator count unavailable; assuming multi-calibrator MS requires fluxscale",
            )
            if calibrator_count is None
            else field(fluxscale_required)
        ),
        "target_fields": (
            field(None, "UNAVAILABLE", note=f"msmd read failed: {target_fields_error}")
            if target_fields_error is not None
            else field(
                [names_[i] for i in sorted(ids_) if i < len(names_)],
                "INFERRED" if target_fields_note else "COMPLETE",
                note=target_fields_note,
            )
        ),
        "target_applied_all_fields": (
            field(None, "UNAVAILABLE", note="target fields unknown: probe failed")
            if target_fields_error is not None
            else field(target_applied)
        ),
        "uncalibrated_target_spws": uncalibrated_target_spws,
        "target_spectrum_checked": (
            field(None, "UNAVAILABLE", note="target fields unknown: probe failed")
            if target_fields_error is not None
            else field(target_postcal_checked)
        ),
        "stokes": stokes,
        "workdir": str(wd),
        "next_recommended_step": next_step,
    }
    if pol:
        data["polcal_solves_completed"] = pol_solves_done
        data["pol_applied_target"] = (
            field(True)
            if pol_applied_target
            else field(
                False,
                "PARTIAL",
                note=(
                    "Polarization applycal does not cover every target field and observed"
                    " unflagged SpW (see uncalibrated_pol_target_spws)."
                ),
            )
            if has_any_pol_on_target
            else field(False)
        )
        data["uncalibrated_pol_target_spws"] = uncalibrated_pol_target_spws
    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data=data,
        warnings=warnings,
        casa_calls=casa_calls,
    )
