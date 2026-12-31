"""
util/workflow_state.py — Shared stage-log and target-field state helpers.

Used by both ms_inspect.tools.workflow_status and ms_modify.tclean so target
field probing, observed non-fully-flagged SpW probing, flagmanager restore
classification, and per-(field, spw) applycal / postcal tracking stay in one
place without cross-package private imports.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ms_inspect.util.casa_context import open_msmd, open_table
from ms_inspect.util.formatting import normalize_spw_sel
from ms_inspect.util.selection import (
    format_spw_ranges,
    match_field_names,
    parse_spw_ids_unbounded,
)

#: Stage names shared across workflow status and pre-imaging guards.
APPLYCAL_STAGE = "applycal"
SPW_AMP_SEVERITY_STAGE = "spw_amp_severity"
POSTCAL_FLAG_STAGE = "postcal_flag"
RFLAG_STAGE = "rflag"
POSTCAL_STAGES = frozenset({SPW_AMP_SEVERITY_STAGE, POSTCAL_FLAG_STAGE, RFLAG_STAGE})
FLAGMANAGER_TASK = "ms_casa_task:flagmanager"

_POSTCAL_RESTORE_EXACT = frozenset({"before_rflag", "before_postcal_flag"})
_POSTCAL_RESTORE_PREFIXES = ("before_rflag_", "before_postcal_flag_", "postcal_")
_FLAG_CHUNK = 10_000
_MAX_SYNTHETIC_FIELD_ID = 10_000


@dataclass(frozen=True)
class SpwCoverage:
    """Finite or co-finite set of spectral window IDs.

    When ``all_spws`` is False, ``spws`` holds the covered SpW IDs.
    When ``all_spws`` is True, ``spws`` holds excluded (revoked) SpW IDs so
    ``SpwCoverage(True, frozenset())`` represents unrevoked all-SpW coverage.
    """

    all_spws: bool = False
    spws: frozenset[int] = frozenset()

    @classmethod
    def empty(cls) -> SpwCoverage:
        return _EMPTY_SPW_COV

    @classmethod
    def all(cls) -> SpwCoverage:
        return _ALL_SPW_COV

    @classmethod
    def of(cls, spw_ids: set[int] | frozenset[int] | None) -> SpwCoverage:
        if spw_ids is None:
            return _ALL_SPW_COV
        return cls(False, frozenset(spw_ids))

    def is_empty(self) -> bool:
        return not self.all_spws and not self.spws

    def is_all_unrevoked(self) -> bool:
        return self.all_spws and not self.spws

    def is_partial(self) -> bool:
        """True when coverage is neither empty nor unrevoked all-SpWs."""
        return bool(self.spws)

    def contains(self, spw_id: int) -> bool:
        return (spw_id not in self.spws) if self.all_spws else (spw_id in self.spws)

    def add(self, spw_ids: set[int] | frozenset[int] | None) -> SpwCoverage:
        if spw_ids is None:
            return _ALL_SPW_COV
        if self.all_spws:
            return SpwCoverage(True, self.spws - spw_ids)
        return SpwCoverage(False, self.spws | spw_ids)

    def remove(self, spw_ids: set[int] | frozenset[int] | None) -> SpwCoverage:
        if spw_ids is None:
            return _EMPTY_SPW_COV
        if self.all_spws:
            return SpwCoverage(True, self.spws | spw_ids)
        return SpwCoverage(False, self.spws - spw_ids)

    def union_cov(self, other: SpwCoverage) -> SpwCoverage:
        if self.all_spws and other.all_spws:
            return SpwCoverage(True, self.spws & other.spws)
        if self.all_spws:
            return SpwCoverage(True, self.spws - other.spws)
        if other.all_spws:
            return SpwCoverage(True, other.spws - self.spws)
        return SpwCoverage(False, self.spws | other.spws)

    def intersect(self, spw_ids: set[int] | frozenset[int] | None) -> SpwCoverage:
        if spw_ids is None:
            return self
        if self.all_spws:
            return SpwCoverage(False, frozenset(spw_ids) - self.spws)
        return SpwCoverage(False, self.spws & frozenset(spw_ids))

    def uncovered(self, required: set[int] | frozenset[int]) -> set[int]:
        if self.all_spws:
            return set(required) & set(self.spws)
        return set(required) - set(self.spws)

    def format_covered(self) -> str:
        if self.is_all_unrevoked():
            return "all"
        if self.all_spws:
            return f"all except {format_spw_ranges(self.spws)}"
        if not self.spws:
            return "none"
        return format_spw_ranges(self.spws)


_EMPTY_SPW_COV = SpwCoverage(False, frozenset())
_ALL_SPW_COV = SpwCoverage(True, frozenset())


@dataclass
class ApplycalCoverageState:
    """Active per-field applycal and full-pol SpW coverage on one target MS."""

    any_calflag_apply: bool = False
    ever_calflag_fields: set[int] = field(default_factory=set)
    calflag_by_field: dict[int, SpwCoverage] = field(default_factory=dict)
    pol_by_field: dict[int, SpwCoverage] = field(default_factory=dict)
    unreadable_fields: list[str] = field(default_factory=list)
    unreadable_spws: list[str] = field(default_factory=list)
    unkeyed_pol_applies: int = 0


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


def _read_first_spw_str(dicts: tuple[dict, ...], key: str) -> tuple[bool, str | None, object]:
    """Scan dicts for ``key``; return (found, normalized_or_None_if_malformed, raw_val).

    Returns ``(True, None, raw)`` on a non-string non-None value (malformed),
    ``(True, normalized_non_empty, raw)`` when a non-empty string is found,
    or ``(False, '', None)`` when all dicts omit the key or carry None/blank strings.
    """
    for d in dicts:
        if key not in d or d[key] is None:
            continue
        raw = d[key]
        if not isinstance(raw, str):
            return True, None, raw
        norm = normalize_spw_sel(raw).strip()
        if norm:
            return True, norm, raw
    return False, "", None


def entry_spw_sel(entry: dict) -> str | None:
    """Extract normalized SpW selection from measurement/params, or None if malformed.

    Legacy entries without ``spw`` return ``''`` (all SpWs). A whitespace-only
    ``measurement['spw']`` falls back to ``params['spw']``. For ``postcal_flag``
    entries without ``spw``, combines ``keep_spw`` and ``drop_spw``. Non-string
    non-None values return ``None`` (malformed) rather than coercing via ``str()``.
    """
    m = entry_measurement(entry)
    params = entry.get("params") if isinstance(entry.get("params"), dict) else {}
    inner = params.get("params") if isinstance(params.get("params"), dict) else {}
    dicts = (m, params, inner)

    found, val, _raw = _read_first_spw_str(dicts, "spw")
    if found:
        return val

    if entry.get("stage") == POSTCAL_FLAG_STAGE:
        keep_found, keep_val, _ = _read_first_spw_str(dicts, "keep_spw")
        if keep_found and keep_val is None:
            return None
        drop_found, drop_val, _ = _read_first_spw_str(dicts, "drop_spw")
        if drop_found and drop_val is None:
            return None
        if not keep_found or keep_val == "*":
            return ""
        parts = [p for p in (keep_val, drop_val) if p]
        return normalize_spw_sel(",".join(parts)).strip() if parts else ""

    return ""


def _entry_raw_spw(entry: dict) -> object:
    """Return the raw first non-None ``spw`` value for diagnostic messages."""
    m = entry_measurement(entry)
    params = entry.get("params") if isinstance(entry.get("params"), dict) else {}
    inner = params.get("params") if isinstance(params.get("params"), dict) else {}
    found, _val, raw = _read_first_spw_str((m, params, inner), "spw")
    return raw if found else ""


def parse_entry_spws(
    spw_sel: object,
    *,
    allow_channels: bool = False,
) -> tuple[bool, set[int] | None]:
    """Parse a recorded SpW selection into ``(valid, spw_ids_or_None)``.

    ``(True, None)`` means all SpWs (empty string or wildcard).
    ``(True, set[int])`` means an explicit finite set of SpW IDs.
    ``(False, None)`` means malformed, non-string, or disallowed syntax.
    """
    if not isinstance(spw_sel, str):
        return False, None
    mode = "strip" if allow_channels else "reject"
    try:
        ids = parse_spw_ids_unbounded(spw_sel, channels=mode, allow_wildcard=True)
    except ValueError:
        return False, None
    return True, ids


def build_synthetic_field_names(field_selections: Iterable[object]) -> list[str]:
    """Synthesize a fallback FIELD-name table when MS metadata is unreadable.

    Pads integer field IDs/ranges ``0..max_id`` at their exact numeric indices
    and appends distinct non-digit literal field names after ``max_id``, so
    ``match_field_names`` resolves numeric IDs, ranges, literal names, and empty
    ``''`` selections without conflating digits with names.
    """
    max_id = -1
    literals: list[str] = []
    seen_literals: set[str] = set()
    for raw in field_selections:
        if not isinstance(raw, str):
            continue
        for raw_tok in raw.split(","):
            tok = raw_tok.strip()
            if not tok:
                continue
            if tok.isascii() and tok.isdigit():
                val = int(tok)
                if val <= _MAX_SYNTHETIC_FIELD_ID:
                    max_id = max(max_id, val)
            elif "~" in tok and all(
                p.strip().isascii() and p.strip().isdigit() for p in tok.split("~", 1)
            ):
                lo_s, hi_s = tok.split("~", 1)
                hi_eff = max(int(lo_s.strip()), int(hi_s.strip()))
                if hi_eff <= _MAX_SYNTHETIC_FIELD_ID:
                    max_id = max(max_id, hi_eff)
            elif any(c in tok for c in "*?["):
                continue
            elif tok not in seen_literals:
                seen_literals.add(tok)
                literals.append(tok)
    names = [f"__field_{i}__" for i in range(max_id + 1)]
    names.extend(literals)
    return names or ["__all__"]


def probe_field_spws(
    ms_str: str,
    field_ids: set[int] | None = None,
) -> dict[int, set[int]] | None:
    """Map each field ID to its observed SpW IDs from msmd (intersected with DATA_DESCRIPTION).

    Returns None if msmd is unavailable (no CASA, mock/stub MS).
    """
    try:
        with open_msmd(ms_str) as msmd:
            nfields = int(msmd.nfields())
            fids = (
                sorted(f for f in field_ids if 0 <= f < nfields)
                if field_ids is not None
                else list(range(nfields))
            )
            spws_by_field: dict[int, set[int]] = {}
            for fid in fids:
                try:
                    spws_by_field[fid] = {int(s) for s in msmd.spwsforfield(fid)}
                except Exception:
                    spws_by_field[fid] = set()
    except Exception:
        return None

    try:
        with open_table(ms_str + "/DATA_DESCRIPTION") as tb:
            dd_spws = {int(x) for x in tb.getcol("SPECTRAL_WINDOW_ID")}
        if dd_spws:
            for fid in spws_by_field:
                spws_by_field[fid] &= dd_spws
    except Exception:
        pass
    return spws_by_field


def probe_unflagged_field_spws(
    ms_str: str,
    spws_by_field: dict[int, set[int]],
) -> dict[int, set[int]]:
    """Filter ``spws_by_field`` to SpWs with at least one unflagged visibility row.

    Queries MAIN per ``(field_id, data_desc_id)`` to avoid CASA conformance errors
    when multiple DDIDs for the same SpW differ in channel or correlation count,
    and honors both ``FLAG`` and ``FLAG_ROW``. Degrades cleanly by returning a copy
    of ``spws_by_field`` if DATA_DESCRIPTION or MAIN cannot be read.
    """
    import numpy as np

    if not spws_by_field:
        return {}
    try:
        with open_table(ms_str + "/DATA_DESCRIPTION") as tb:
            dd_to_spw = [int(x) for x in tb.getcol("SPECTRAL_WINDOW_ID")]
    except Exception:
        return {fid: set(spws) for fid, spws in spws_by_field.items()}
    if not dd_to_spw:
        return {fid: set(spws) for fid, spws in spws_by_field.items()}

    spw_to_dds: dict[int, list[int]] = {}
    for ddid, spw_id in enumerate(dd_to_spw):
        spw_to_dds.setdefault(spw_id, []).append(ddid)

    live_by_field: dict[int, set[int]] = {fid: set() for fid in spws_by_field}
    try:
        with open_table(ms_str) as tb:
            cols = set(tb.colnames())
            if "FLAG" not in cols:
                return {fid: set(spws) for fid, spws in spws_by_field.items()}
            has_flag_row = "FLAG_ROW" in cols
            for fid, spws in spws_by_field.items():
                for spw_id in sorted(spws):
                    dds = spw_to_dds.get(spw_id)
                    if not dds:
                        continue
                    live = False
                    for dd in dds:
                        clause = f"FIELD_ID == {fid} && DATA_DESC_ID == {dd}"
                        if has_flag_row:
                            clause += " && !FLAG_ROW"
                        sub = tb.query(clause)
                        try:
                            n = int(sub.nrows())
                            if n == 0:
                                continue
                            for start in range(0, n, _FLAG_CHUNK):
                                nrow = min(_FLAG_CHUNK, n - start)
                                flag = np.asarray(
                                    sub.getcol("FLAG", startrow=start, nrow=nrow), dtype=bool
                                )
                                if flag.size == 0:
                                    continue
                                if has_flag_row:
                                    try:
                                        frow = np.asarray(
                                            sub.getcol("FLAG_ROW", startrow=start, nrow=nrow),
                                            dtype=bool,
                                        )
                                        if frow.size and bool(frow.all()):
                                            continue
                                        if frow.ndim == 1 and frow.shape[0] == flag.shape[-1]:
                                            flag = flag | frow.reshape(
                                                (1,) * (flag.ndim - 1) + (-1,)
                                            )
                                    except Exception:
                                        pass
                                if not bool(flag.all()):
                                    live = True
                                    break
                        finally:
                            sub.close()
                        if live:
                            break
                    if live:
                        live_by_field[fid].add(spw_id)
    except Exception:
        return {fid: set(spws) for fid, spws in spws_by_field.items()}
    return live_by_field


def probe_field_observed_spws(
    ms_str: str,
    field_ids: set[int] | None = None,
) -> dict[int, set[int]] | None:
    """Map each field ID to its observed, non-fully-flagged SpW IDs, or None if unreadable."""
    raw = probe_field_spws(ms_str, field_ids)
    if raw is None:
        return None
    return probe_unflagged_field_spws(ms_str, raw)


def _subtract_from_cov_map(
    cov_map: dict[int, SpwCoverage],
    fids: set[int] | None,
    revoke_spws: set[int] | None,
) -> None:
    """Subtract ``revoke_spws`` (or all SpWs if None) from ``fids`` (or all fields if None)."""
    if fids is None:
        if revoke_spws is None:
            cov_map.clear()
            return
        targets = list(cov_map)
    else:
        targets = [fid for fid in fids if fid in cov_map]
    for fid in targets:
        updated = cov_map[fid].remove(revoke_spws)
        if updated.is_empty():
            del cov_map[fid]
        else:
            cov_map[fid] = updated


def active_applycal_coverage(
    entries: list[dict],
    target: Path,
    names: list[str],
) -> ApplycalCoverageState:
    """Derive active per-field ``calflag`` and full-pol SpW coverage on ``target``.

    Tracks union of applied SpWs on ``calflag``/``calflagstrict``, per-SpW
    revocation on ``calonly`` or non-pol overwrites (preserving disjoint SpWs),
    and full clear on applycal-type ``flagmanager(restore)``. Postcal-only flag
    restores preserve active applycal coverage.
    """
    state = ApplycalCoverageState()

    for e in entries:
        if flagmanager_restore_kind(e, target) == "applycal":
            state.any_calflag_apply = False
            state.ever_calflag_fields.clear()
            state.calflag_by_field.clear()
            state.pol_by_field.clear()
            state.unreadable_fields.clear()
            state.unreadable_spws.clear()
            continue

        if not applycal_succeeded(e):
            continue

        m = entry_measurement(e)
        has_pol_key = "pol_types" in m
        if not has_pol_key:
            state.unkeyed_pol_applies += 1

        if not entry_same_ms(e, target):
            continue

        raw_field = m.get("field")
        fids = fields_covered(raw_field, names)
        spw_sel = entry_spw_sel(e)
        spw_valid, spw_ids = parse_entry_spws(spw_sel, allow_channels=False)
        calflag = is_calflag_apply(e)
        revoke_spws = None if not spw_valid else spw_ids

        if not spw_valid:
            state.unreadable_spws.append(repr(_entry_raw_spw(e)))

        if not calflag:
            if fids is None:
                state.unreadable_fields.append(repr(raw_field))
            _subtract_from_cov_map(state.calflag_by_field, fids, revoke_spws)
            _subtract_from_cov_map(state.pol_by_field, fids, revoke_spws)
            continue

        state.any_calflag_apply = True
        if fids is None:
            state.unreadable_fields.append(repr(raw_field))
        else:
            state.ever_calflag_fields |= fids
            if spw_valid:
                for fid in fids:
                    prev = state.calflag_by_field.get(fid, SpwCoverage.empty())
                    state.calflag_by_field[fid] = prev.add(spw_ids)

        if has_pol_key:
            raw_pol = m.get("pol_types")
            kinds = [str(k).lower() for k in raw_pol] if isinstance(raw_pol, (list, tuple)) else []
            has_all_pol = (
                any(k.startswith("kcross") for k in kinds)
                and any(k.startswith("df") for k in kinds)
                and any(k.startswith("x") for k in kinds)
            )
        else:
            has_all_pol = False

        if has_all_pol:
            if fids is not None and spw_valid:
                for fid in fids:
                    prev = state.pol_by_field.get(fid, SpwCoverage.empty())
                    state.pol_by_field[fid] = prev.add(spw_ids)
        else:
            _subtract_from_cov_map(state.pol_by_field, fids, revoke_spws)

    return state


def evaluate_spw_coverage(
    cov_by_field: dict[int, SpwCoverage],
    field_ids: set[int],
    observed_spws_by_field: dict[int, set[int]] | None = None,
    *,
    required_spws: set[int] | None = None,
    n_spw: int | None = None,
    require_applied_when_empty_obs: bool = False,
) -> tuple[bool, dict[int, set[int] | None]]:
    """Evaluate whether ``cov_by_field`` covers every required SpW on ``field_ids``.

    Returns ``(all_covered, uncovered_by_field)`` where ``uncovered_by_field``
    contains only fields with missing coverage; each value is the concrete set
    of uncovered SpW IDs when known, or ``None`` when the full SpW universe is
    unknown (mock/stub MS without observed SpWs or ``n_spw``).
    """
    if not field_ids:
        return False, {}

    uncovered_by_field: dict[int, set[int] | None] = {}
    all_ms_spws = set(range(n_spw)) if (n_spw is not None and n_spw > 0) else None

    for fid in sorted(field_ids):
        cov = cov_by_field.get(fid, SpwCoverage.empty())
        if cov.is_all_unrevoked():
            continue

        if observed_spws_by_field is not None and fid in observed_spws_by_field:
            obs = observed_spws_by_field[fid]
            eff_req: set[int] | None = obs if required_spws is None else (obs & required_spws)
            if not eff_req:
                if require_applied_when_empty_obs and cov.is_empty():
                    uncovered_by_field[fid] = None
                continue
            missing = cov.uncovered(eff_req)
            if missing:
                uncovered_by_field[fid] = missing
            continue

        if required_spws is not None:
            missing = cov.uncovered(required_spws)
            if missing:
                uncovered_by_field[fid] = missing
        elif all_ms_spws is not None:
            missing = cov.uncovered(all_ms_spws)
            if missing:
                uncovered_by_field[fid] = missing
        else:
            uncovered_by_field[fid] = set(cov.spws) if cov.all_spws else None

    return not uncovered_by_field, uncovered_by_field


def target_postcal_checked(
    entries: list[dict],
    target: Path,
    names: list[str],
    target_ids: set[int],
    *,
    observed_spws_by_field: dict[int, set[int]] | None = None,
    required_spws: set[int] | None = None,
    n_spw: int | None = None,
) -> tuple[bool, int, bool]:
    """(postcal covered every target (field, spw) after its latest applycal,
    lines without field, any active applycal touched a target field).

    Tracks applied and postcal-checked target coverage per ``(field_id, spw_id)``
    so interleaved per-field and per-SpW applycal + spectrum checks do not clobber
    one another, while a re-apply or calonly overwrite invalidates only the
    affected ``(field_id, spw_id)`` pairs. An applycal flagmanager restore clears
    all target apply and check state; a postcal-only flag restore clears checks
    while preserving active apply state.
    """
    applied: dict[int, SpwCoverage] = {}
    checked: dict[int, SpwCoverage] = {}
    any_apply = False
    unkeyed = 0

    for e in entries:
        restore_kind = flagmanager_restore_kind(e, target)
        if restore_kind == "applycal":
            applied.clear()
            checked.clear()
            any_apply = False
            unkeyed = 0
            continue
        if restore_kind == "postcal":
            checked.clear()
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
            spw_sel = entry_spw_sel(e)
            spw_valid, spw_ids = parse_entry_spws(spw_sel, allow_channels=False)
            revoke_spws = None if not spw_valid else spw_ids
            if not is_calflag_apply(e):
                # calonly overwrites CORRECTED_DATA without applying solution flags.
                touched_calonly = None if fids is None else (fids & target_ids)
                if touched_calonly is None or touched_calonly:
                    _subtract_from_cov_map(applied, touched_calonly, revoke_spws)
                    _subtract_from_cov_map(checked, touched_calonly, revoke_spws)
                    if not applied:
                        unkeyed = 0
                continue
            if fids is None:
                _subtract_from_cov_map(checked, None, revoke_spws)
                if revoke_spws is None:
                    unkeyed = 0
                continue
            touched = fids & target_ids
            if touched:
                if not spw_valid:
                    _subtract_from_cov_map(checked, touched, None)
                    continue
                if applied and all(
                    fid in touched
                    and (
                        spw_ids is None
                        or (not applied[fid].all_spws and applied[fid].spws <= spw_ids)
                    )
                    for fid in applied
                ):
                    unkeyed = 0
                any_apply = True
                for fid in touched:
                    applied[fid] = applied.get(fid, SpwCoverage.empty()).add(spw_ids)
                _subtract_from_cov_map(checked, touched, spw_ids)
            continue

        if stage in POSTCAL_STAGES and applied:
            col = str(m.get("datacolumn", "CORRECTED_DATA")).upper()
            if stage == SPW_AMP_SEVERITY_STAGE and col != "CORRECTED_DATA":
                continue
            if "field" not in m:
                unkeyed += 1
                continue
            fids = fields_covered(m.get("field"), names) or set()
            spw_sel = entry_spw_sel(e)
            spw_valid, spw_ids = parse_entry_spws(spw_sel, allow_channels=True)
            if not spw_valid:
                continue
            for fid in fids:
                app_cov = applied.get(fid)
                if app_cov is None:
                    continue
                newly_checked = app_cov.intersect(spw_ids)
                if not newly_checked.is_empty():
                    prev_chk = checked.get(fid, SpwCoverage.empty())
                    checked[fid] = prev_chk.union_cov(newly_checked)

    is_checked, _uncovered = evaluate_spw_coverage(
        checked,
        target_ids,
        observed_spws_by_field,
        required_spws=required_spws,
        n_spw=n_spw,
        require_applied_when_empty_obs=required_spws is None,
    )
    return is_checked, unkeyed, any_apply


def verified_spw_amp_severity_coverage(
    entries: list[dict],
    target: Path,
    names: list[str],
    datacolumn: str = "corrected",
) -> tuple[dict[int, SpwCoverage], SpwCoverage]:
    """Aggregate post-applycal ``spw_amp_severity`` SpW coverage per field.

    When ``names`` is non-empty, empty/missing-field checks are expanded across
    every ``fid in range(len(names))`` so a later ``applycal(field='T1', spw=...)``
    selectively revokes only ``T1`` without disturbing ``T2``. When ``names`` is
    empty (e.g. ``datacolumn='data'`` without FIELD metadata), coverage is
    aggregated into the fallback ``all_fields_cov``.
    """
    expected_col = "CORRECTED_DATA" if str(datacolumn).lower() == "corrected" else "DATA"
    is_corrected = expected_col == "CORRECTED_DATA"
    all_fids = set(range(len(names)))
    per_field: dict[int, SpwCoverage] = {}
    all_fields_cov = SpwCoverage.empty()

    for e in entries:
        if is_corrected:
            restore_kind = flagmanager_restore_kind(e, target)
            if restore_kind in ("applycal", "postcal"):
                per_field.clear()
                all_fields_cov = SpwCoverage.empty()
                continue

        if e.get("exists") is not True or not entry_same_ms(e, target):
            continue

        stage = e.get("stage")
        m = entry_measurement(e)

        if is_corrected and stage == APPLYCAL_STAGE:
            if m.get("corrected_data") is False:
                continue
            spw_sel = entry_spw_sel(e)
            spw_valid, spw_ids = parse_entry_spws(spw_sel, allow_channels=False)
            revoke_spws = None if not spw_valid else spw_ids
            if not names:
                all_fields_cov = all_fields_cov.remove(revoke_spws)
            else:
                fids = fields_covered(m.get("field"), names)
                _subtract_from_cov_map(per_field, fids, revoke_spws)
            continue

        if stage != SPW_AMP_SEVERITY_STAGE:
            continue
        col = str(m.get("datacolumn", "CORRECTED_DATA")).upper()
        if col != expected_col:
            continue
        spw_sel = entry_spw_sel(e)
        spw_valid, spw_ids = parse_entry_spws(spw_sel, allow_channels=True)
        if not spw_valid:
            continue
        if not names:
            all_fields_cov = all_fields_cov.add(spw_ids)
            continue
        raw_field = m.get("field")
        if raw_field is None or (isinstance(raw_field, str) and not raw_field.strip()):
            fids = all_fids
        else:
            fids = fields_covered(raw_field, names)
            if fids is None:
                continue
        for fid in fids:
            prev = per_field.get(fid, SpwCoverage.empty())
            per_field[fid] = prev.add(spw_ids)

    return per_field, all_fields_cov
