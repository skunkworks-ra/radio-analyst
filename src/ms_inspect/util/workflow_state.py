"""
util/workflow_state.py — Shared stage-log and target-field state helpers.

Used by both ms_inspect.tools.workflow_status and ms_modify.tclean so target
field probing, flagmanager restore classification, and per-field post-applycal
spectrum-check tracking stay in one place without cross-package private imports.
"""

from __future__ import annotations

from pathlib import Path

from ms_inspect.util.casa_context import open_msmd
from ms_inspect.util.selection import match_field_names

#: Stage names shared across workflow status and pre-imaging guards.
APPLYCAL_STAGE = "applycal"
SPW_AMP_SEVERITY_STAGE = "spw_amp_severity"
POSTCAL_FLAG_STAGE = "postcal_flag"
RFLAG_STAGE = "rflag"
POSTCAL_STAGES = frozenset({SPW_AMP_SEVERITY_STAGE, POSTCAL_FLAG_STAGE, RFLAG_STAGE})
FLAGMANAGER_TASK = "ms_casa_task:flagmanager"

_POSTCAL_RESTORE_EXACT = frozenset({"before_rflag", "before_postcal_flag"})
_POSTCAL_RESTORE_PREFIXES = ("before_rflag_", "before_postcal_flag_", "postcal_")


def entry_measurement(entry: dict) -> dict:
    """Return ``entry['measurement']`` when it is a dict, else an empty dict."""
    m = entry.get("measurement")
    return m if isinstance(m, dict) else {}


def _path_matches(raw: object, target: Path) -> bool:
    """True when ``raw`` is a non-empty path string resolving to ``target``."""
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        return Path(raw).expanduser().resolve() == target
    except Exception:
        return False


def entry_same_ms(entry: dict, target: Path) -> bool:
    """True when a stage-log entry's ``product`` resolves to ``target``."""
    return _path_matches(entry.get("product"), target)


def fields_covered(sel: object, names: list[str]) -> set[int] | None:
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


def is_calflag_apply(entry: dict) -> bool:
    """True for final applymode='calflag' applies (missing/blank defaults to 'calflag')."""
    m = entry_measurement(entry)
    params = entry.get("params") if isinstance(entry.get("params"), dict) else {}
    raw = m.get("applymode")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = params.get("applymode")
    if raw is None:
        raw = "calflag"
    mode = str(raw).strip().lower()
    return mode in ("", "calflag", "calflagstrict")


def applycal_succeeded(entry: dict) -> bool:
    """True for a completed applycal that did not record ``corrected_data=False``.

    applycal records ``exists=True`` on the already-existing MS even when
    ``CORRECTED_DATA`` was not populated; filtering ``corrected_data is not False``
    excludes those failed applies while preserving minimal legacy log lines.
    """
    return (
        entry.get("exists") is True
        and entry.get("stage") == APPLYCAL_STAGE
        and entry_measurement(entry).get("corrected_data") is not False
    )


def flagmanager_restore_version(entry: dict) -> str:
    """Extract flagmanager ``versionname`` from measurement/params, or '' if absent."""
    m = entry_measurement(entry)
    params = entry.get("params") if isinstance(entry.get("params"), dict) else {}
    inner_params = params.get("params") if isinstance(params.get("params"), dict) else {}
    for raw in (m.get("versionname"), params.get("versionname"), inner_params.get("versionname")):
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def is_postcal_flag_restore_version(versionname: str | None) -> bool:
    """True when ``versionname`` names an explicit post-applycal flagging backup.

    Matches only backups created after applycal (``before_rflag``,
    ``before_postcal_flag``, their versioned ``_*`` suffixes, and explicit
    ``postcal_<suffix>`` backups). Pre-applycal backups (``applycal_*``,
    ``pre_selfcal*``, ``before_preflag``, ``before_initial_rflag``, ``Original``),
    ambiguous backups (``flagdata_*``), empty, non-string, and unknown version
    names return False (fail-safe: treated as invalidating applycal).
    """
    if not isinstance(versionname, str):
        return False
    v = versionname.strip().lower()
    if not v:
        return False
    if v in _POSTCAL_RESTORE_EXACT:
        return True
    return any(v.startswith(p) and len(v) > len(p) for p in _POSTCAL_RESTORE_PREFIXES)


def flagmanager_restore_kind(entry: dict, target: Path) -> str | None:
    """Classify a completed flagmanager restore affecting ``target``.

    Returns:
        ``'postcal'`` for an explicit post-applycal flagging backup restore,
        ``'applycal'`` for any other restore (fail-safe invalidation of prior
        applycal state), or ``None`` if the entry is not a completed restore on
        ``target``.
    """
    if entry.get("exists") is not True or entry.get("stage") != FLAGMANAGER_TASK:
        return None
    m = entry_measurement(entry)
    params = entry.get("params") if isinstance(entry.get("params"), dict) else {}
    inner_params = params.get("params") if isinstance(params.get("params"), dict) else {}
    mode = (
        str(m.get("mode") or params.get("mode") or inner_params.get("mode") or "").strip().lower()
    )
    if mode != "restore":
        return None
    affects_target = (
        entry_same_ms(entry, target)
        or _path_matches(params.get("vis"), target)
        or _path_matches(inner_params.get("vis"), target)
    )
    if not affects_target:
        mod = m.get("modifies_in_place")
        if isinstance(mod, list):
            affects_target = any(_path_matches(item, target) for item in mod)
    if not affects_target:
        return None
    if is_postcal_flag_restore_version(flagmanager_restore_version(entry)):
        return "postcal"
    return "applycal"


def probe_target_fields(
    ms_str: str,
) -> tuple[list[str] | None, set[int] | None, str | None, str | None]:
    """(FIELD names, target field ids, error, inference note). Target = any intent containing TARGET.

    With no target intent in the MS, falls back to active scanned fields when
    scans exist (excluding unused 0-scan setup fields), or every field when scan
    metadata is empty or unreadable.
    """
    try:
        with open_msmd(ms_str) as msmd:
            names = [str(n) for n in msmd.fieldnames()]
            ids: set[int] = set()
            for intent in msmd.intents():
                if "TARGET" in str(intent).upper():
                    ids.update(
                        int(x)
                        for x in msmd.fieldsforintent(str(intent))
                        if 0 <= int(x) < len(names)
                    )
            if not ids:
                active_fids: set[int] = set()
                try:
                    scans = [int(s) for s in msmd.scannumbers()]
                    if scans:
                        active_fids = {
                            int(f)
                            for s in scans
                            for f in msmd.fieldsforscan(s)
                            if 0 <= int(f) < len(names)
                        }
                except Exception:
                    active_fids = set()
                if active_fids:
                    return (
                        names,
                        active_fids,
                        None,
                        "no intent containing TARGET in the MS; every active scanned"
                        " field is counted as a target",
                    )
                return (
                    names,
                    set(range(len(names))),
                    None,
                    "no intent containing TARGET in the MS; every field is counted as a target",
                )
    except Exception as exc:
        return None, None, f"{type(exc).__name__}: {exc}", None
    return names, ids, None, None


def target_postcal_checked(
    entries: list[dict], target: Path, names: list[str], target_ids: set[int]
) -> tuple[bool, int, bool]:
    """(postcal covered every target field after its latest applycal, lines without field,
    any active applycal touched a target field).

    Tracks applied and postcal-checked target fields individually so interleaved
    per-field applycal + spectrum checks across a mosaic or multi-target MS do
    not clobber one another, while a re-apply or calonly overwrite invalidates
    only the affected target fields. An applycal flagmanager restore clears all
    target apply and check state; a postcal-only flag restore clears checks while
    preserving active apply state.
    """
    applied_fields: set[int] = set()
    checked_fields: set[int] = set()
    any_apply = False
    unkeyed = 0

    for e in entries:
        restore_kind = flagmanager_restore_kind(e, target)
        if restore_kind == "applycal":
            applied_fields.clear()
            checked_fields.clear()
            any_apply = False
            unkeyed = 0
            continue
        if restore_kind == "postcal":
            checked_fields.clear()
            unkeyed = 0
            continue

        if e.get("exists") is not True or not entry_same_ms(e, target):
            continue

        stage = e.get("stage")
        m = entry_measurement(e)

        if stage == APPLYCAL_STAGE:
            if m.get("corrected_data") is False:
                continue
            fids = fields_covered(m.get("field"), names)
            if not is_calflag_apply(e):
                # calonly overwrites CORRECTED_DATA without applying solution flags.
                if fids is None:
                    applied_fields.clear()
                    checked_fields.clear()
                    unkeyed = 0
                else:
                    touched = fids & target_ids
                    if touched:
                        applied_fields -= touched
                        checked_fields -= touched
                        if not applied_fields:
                            unkeyed = 0
                continue
            if fids is None:
                checked_fields.clear()
                unkeyed = 0
                continue
            touched = fids & target_ids
            if touched:
                if applied_fields <= touched:
                    unkeyed = 0
                any_apply = True
                applied_fields |= touched
                checked_fields -= touched
            continue

        if stage in POSTCAL_STAGES and applied_fields:
            col = str(m.get("datacolumn", "CORRECTED_DATA")).upper()
            if stage == SPW_AMP_SEVERITY_STAGE and col != "CORRECTED_DATA":
                continue
            if "field" not in m:
                unkeyed += 1
                continue
            fids = fields_covered(m.get("field"), names) or set()
            checked_fields |= fids & applied_fields

    checked = bool(target_ids) and target_ids <= checked_fields
    return checked, unkeyed, any_apply
