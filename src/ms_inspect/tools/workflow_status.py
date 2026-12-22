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
from ms_inspect.util.selection import match_field_names
from ms_inspect.util.stage_log import STAGE_LOG_NAME, completed_stages, products_for, read_stage_log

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
_APPLYCAL = "applycal"
_SPW_AMP_SEVERITY = "spw_amp_severity"
_POSTCAL_FLAG = "postcal_flag"
_RFLAG = "rflag"
_POSTCAL_STAGES = frozenset({_SPW_AMP_SEVERITY, _POSTCAL_FLAG, _RFLAG})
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
_FLAGMANAGER_TASK = "ms_casa_task:flagmanager"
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


def _measurement(entry: dict) -> dict:
    m = entry.get("measurement")
    return m if isinstance(m, dict) else {}


def _same_ms(entry: dict, target: Path) -> bool:
    product = entry.get("product")
    if not isinstance(product, str):
        return False
    try:
        return Path(product).expanduser().resolve() == target
    except Exception:
        return False


def _fields_covered(sel: object, names: list[str]) -> set[int] | None:
    """Field ids a recorded ``field`` selection covers. None when it cannot be read.

    An empty selection selects every field, as it does in CASA.
    """
    if not isinstance(sel, str):
        return None
    if not sel.strip():
        return set(range(len(names)))
    try:
        return set(match_field_names(names, sel))
    except ValueError:
        return None


def _probe_target_fields(
    ms_str: str,
) -> tuple[list[str] | None, set[int] | None, str | None, str | None]:
    """(FIELD names, target field ids, error, inference note). Target = any intent containing TARGET.

    With no target intent in the MS, every field is a target: the coverage
    rule then asks that every field was applied, which is the safe reading.
    """
    try:
        with open_msmd(ms_str) as msmd:
            names = [str(n) for n in msmd.fieldnames()]
            ids: set[int] = set()
            for intent in msmd.intents():
                if "TARGET" in str(intent).upper():
                    ids.update(int(x) for x in msmd.fieldsforintent(str(intent)))
    except Exception as exc:
        return None, None, f"{type(exc).__name__}: {exc}", None
    if not ids:
        return (
            names,
            set(range(len(names))),
            None,
            "no intent containing TARGET in the MS; every field is counted as a target",
        )
    return names, ids, None, None


def _is_calflag_apply(entry: dict) -> bool:
    """True for final applymode='calflag' applies (missing key defaults to 'calflag')."""
    mode = str(_measurement(entry).get("applymode", "calflag")).strip().lower()
    return mode in ("", "calflag", "calflagstrict")


def _is_flagmanager_restore(entry: dict, target: Path) -> bool:
    """True when a completed ms_casa_task:flagmanager restored flags on ``target``."""
    if entry.get("exists") is not True or entry.get("stage") != _FLAGMANAGER_TASK:
        return False
    m = _measurement(entry)
    params = entry.get("params") if isinstance(entry.get("params"), dict) else {}
    inner_params = params.get("params") if isinstance(params.get("params"), dict) else {}
    mode = (
        str(m.get("mode") or params.get("mode") or inner_params.get("mode") or "").strip().lower()
    )
    if mode != "restore":
        return False
    if _same_ms(entry, target):
        return True
    mod = m.get("modifies_in_place")
    if isinstance(mod, list):
        for item in mod:
            if isinstance(item, str):
                try:
                    if Path(item).expanduser().resolve() == target:
                        return True
                except Exception:
                    pass
    return False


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
                if not is_cal_split and target_fields_note is None and target_ids is not None:
                    active_fids -= target_ids
                cal_names: set[str] = set()
                has_explicit_cal_intent = False
                for fid in active_fids:
                    if not (0 <= fid < len(names)):
                        continue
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
                    elif not is_cal_split and target_fields_note is not None:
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


def _pol_state(
    entries: list[dict], target: Path, names: list[str], target_ids: set[int]
) -> tuple[list[str], bool, int]:
    """(pol solves completed, pol apply on every target field recorded, lines without keys).

    A gaincal, polcal or applycal line written before these tools recorded the
    solve kind has no key to read. It does not count, and it is counted so the
    caller can say so.
    """
    solves: set[str] = set()
    covered: set[int] = set()
    unkeyed = 0
    for e in entries:
        if _is_flagmanager_restore(e, target):
            covered.clear()
            continue
        if e.get("exists") is not True:
            continue
        stage, m = e.get("stage"), _measurement(e)
        if stage == _GAINCAL:
            if "gaintype" not in m:
                unkeyed += 1
            elif str(m["gaintype"]).upper() == "KCROSS":
                solves.add(_POL_KCROSS)
        elif stage == _POLCAL:
            poltype = str(m.get("poltype", ""))
            if "poltype" not in m:
                unkeyed += 1
            elif poltype.lower().startswith("df"):
                solves.add(_POL_DTERMS)
            elif poltype.upper().startswith("X"):
                solves.add(_POL_XF)
        elif stage == _APPLYCAL:
            if "pol_types" not in m:
                unkeyed += 1
                continue
            if not _same_ms(e, target) or not _is_calflag_apply(e):
                continue
            kinds = [str(k).lower() for k in m.get("pol_types") or []]
            if (
                any(k.startswith("kcross") for k in kinds)
                and any(k.startswith("df") for k in kinds)
                and any(k.startswith("x") for k in kinds)
            ):
                covered |= _fields_covered(m.get("field"), names) or set()
    order = (_POL_KCROSS, _POL_DTERMS, _POL_XF)
    applied = bool(target_ids) and target_ids <= covered
    return [k for k in order if k in solves], applied, unkeyed


def _target_applied(
    entries: list[dict], target: Path, names: list[str], target_ids: set[int]
) -> tuple[bool, bool, list[str]]:
    """(any applycal on ``target``, every target field applied, unreadable selections).

    The first value is the plain presence answer, kept for the log-versus-MS
    warnings. The second is the gate: the recorded ``field`` selections of the
    completed applycal entries on ``target`` must together cover every target field.
    """
    any_apply = False
    covered: set[int] = set()
    unreadable: list[str] = []
    for e in entries:
        if _is_flagmanager_restore(e, target):
            any_apply = False
            covered.clear()
            continue
        if e.get("exists") is not True or e.get("stage") != _APPLYCAL:
            continue
        if not _same_ms(e, target) or not _is_calflag_apply(e):
            continue
        any_apply = True
        sel = _measurement(e).get("field")
        ids = _fields_covered(sel, names)
        if ids is None:
            unreadable.append(repr(sel))
            continue
        covered |= ids
    return any_apply, bool(target_ids) and target_ids <= covered, unreadable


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


def _target_postcal_checked(
    entries: list[dict], target: Path, names: list[str], target_ids: set[int]
) -> tuple[bool, int, bool]:
    """(postcal covered every target field after the last target applycal, lines without field,
    any applycal touched a target field).

    Presence only: a check counts because it ran on those fields, whatever it
    measured. Judging the measured values is the caller's job. A postcal line
    without a recorded ``field`` (written by an older tool) does not count, and
    is counted so the caller can say so.
    """
    last_applycal_idx: int | None = None
    for idx, e in enumerate(entries):
        if e.get("exists") is not True or e.get("stage") != _APPLYCAL:
            continue
        if not _same_ms(e, target):
            continue
        # A calibrator-only re-apply does not change target CORRECTED_DATA, so it
        # does not invalidate a postcal check already done on the target.
        if (_fields_covered(_measurement(e).get("field"), names) or set()) & target_ids:
            last_applycal_idx = idx
    if last_applycal_idx is None:
        return False, 0, False
    covered: set[int] = set()
    unkeyed = 0
    for e in entries[last_applycal_idx + 1 :]:
        if e.get("exists") is not True or e.get("stage") not in _POSTCAL_STAGES:
            continue
        if not _same_ms(e, target):
            continue
        m = _measurement(e)
        col = str(m.get("datacolumn", "CORRECTED_DATA")).upper()
        if e.get("stage") == _SPW_AMP_SEVERITY and col != "CORRECTED_DATA":
            continue
        if "field" not in m:
            unkeyed += 1
            continue
        covered |= _fields_covered(m.get("field"), names) or set()
    return bool(target_ids) and target_ids <= covered, unkeyed, True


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
    any_target_apply, target_applied, unreadable_apply = _target_applied(entries, p, names_, ids_)
    target_postcal_checked, unkeyed_postcal, _ = _target_postcal_checked(entries, p, names_, ids_)
    pol_solves_done, pol_applied_target, unkeyed = _pol_state(entries, p, names_, ids_)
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
                    " field selections do not cover every target field"
                    " (see target_applied_all_fields)."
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
        data["pol_applied_target"] = field(pol_applied_target)
    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data=data,
        warnings=warnings,
        casa_calls=casa_calls,
    )
