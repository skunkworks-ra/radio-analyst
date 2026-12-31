"""
reduction_log.py — ms_reduction_log

A place to shuttle KNOWN-GOOD calls as a reduction proceeds. After a tool call
succeeds, append it here with the exact parameters that worked, the salient
output, and why it was done. The accumulated log is the replayable "working
path" through the data — the canonical recipe for this dataset, and the
artifact a cheaper model (or a future run) can replay step by step.

Only validated calls should be shuttled in: failed attempts and dead ends stay
out, so the ledger is the clean path, not the search for it.

Storage is a JSON-lines file `reduction_log.jsonl` in the workdir — one record
per line, append-only, trivially diffable and greppable.

Actions:
  append  — record one working call (tool, params, outputs, rationale, rule,
            script_path). `tool` is the write tool's own name, or 'manual' for
            work done off the tools; anything else is refused, so render can
            map every entry. A call not run with execute=True must name the
            script that was actually run; its sha256 is stored with it.
  render  — emit the ordered recipe and a replay Python script: each entry with
            a script re-runs that script (hash checked first), the rest call run()
  list    — compact summary (step, tool, rationale) of the recorded path
"""

from __future__ import annotations

import functools
import glob
import hashlib
import importlib
import inspect
import json
from datetime import UTC, datetime
from pathlib import Path

from ms_inspect.util.formatting import field as fmt_field
from ms_inspect.util.formatting import normalize_spw_sel, response_envelope
from ms_inspect.util.logs import write_script
from ms_inspect.util.selection import (
    format_spw_ranges,
    parse_spw_ids_unbounded,
    spw_sel_covers,
    spw_sels_may_overlap,
)
from ms_inspect.util.stage_log import read_stage_log

TOOL_NAME = "ms_reduction_log"

_LOG_NAME = "reduction_log.jsonl"


def _log_path(workdir: str) -> Path:
    return Path(workdir) / _LOG_NAME


def _read_records(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records: list[dict] = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


# Maps the recorded tool name to the package module whose run() implements it.
# Steps whose tool name is not in this registry are emitted as MANUAL markers
# (e.g. ad-hoc casatasks bypasses), so the script is honest about what it can
# and cannot replay automatically.
_RUN_REGISTRY: dict[str, str] = {
    "ms_sdm_summary": "ms_create.sdm_summary",
    "ms_import_asdm": "ms_create.import_asdm",
    # Replay on an MS that already carries intents is refused by the tool itself.
    "ms_set_intents": "ms_modify.intents",
    "ms_apply_preflag": "ms_modify.preflag",
    "ms_generate_priorcals": "ms_modify.priorcals",
    "ms_initial_bandpass": "ms_modify.initial_bandpass",
    "ms_apply_initial_rflag": "ms_modify.initial_rflag",
    "ms_setjy": "ms_modify.setjy",
    "ms_setjy_polcal": "ms_modify.setjy_polcal",
    "ms_gaincal": "ms_modify.gaincal",
    "ms_bandpass": "ms_modify.bandpass",
    "ms_fluxscale": "ms_modify.fluxscale",
    "ms_polcal": "ms_modify.polcal",
    "ms_applycal": "ms_modify.applycal",
    "ms_apply_rflag": "ms_modify.rflag",
    "ms_postcal_flag": "ms_modify.postcal_flag",
    "ms_flag_caltable": "ms_modify.flag_caltable",
    "ms_flag_data": "ms_modify.flag_data",
    "ms_tclean": "ms_modify.tclean",
    "ms_make_mask": "ms_modify.make_mask",
    "ms_casa_task": "ms_modify.casa_task",
    "ms_casa_tool": "ms_modify.casa_tool",
}

_STAGE_TO_TOOL: dict[str, str] = {
    "import_asdm": "ms_import_asdm",
    "set_intents": "ms_set_intents",
    "intents": "ms_set_intents",
    "preflag": "ms_apply_preflag",
    "priorcals": "ms_generate_priorcals",
    "initial_bandpass": "ms_initial_bandpass",
    "initial_rflag": "ms_apply_initial_rflag",
    "setjy": "ms_setjy",
    "setjy_polcal": "ms_setjy_polcal",
    "gaincal": "ms_gaincal",
    "bandpass": "ms_bandpass",
    "fluxscale": "ms_fluxscale",
    "polcal": "ms_polcal",
    "applycal": "ms_applycal",
    "rflag": "ms_apply_rflag",
    "postcal_flag": "ms_postcal_flag",
    "flag_caltable": "ms_flag_caltable",
    "flag_data": "ms_flag_data",
    "tclean": "ms_tclean",
    "make_mask": "ms_make_mask",
}

_MULTI_PRODUCT_STAGES = frozenset({"import_asdm", "preflag", "priorcals", "initial_bandpass"})
# Read-only check stages recorded in stage_log.jsonl for workflow state only;
# they do not mutate data and should not appear as replay steps.
_NON_MUTATING_STAGES = frozenset({"spw_amp_severity"})
_PRODUCT_SOLVE_STAGES = frozenset(
    {
        "import_asdm",
        "set_intents",
        "preflag",
        "priorcals",
        "initial_bandpass",
        "gaincal",
        "bandpass",
        "fluxscale",
        "polcal",
        "make_mask",
    }
)
_ORPHANABLE_CALTABLE_STAGES = frozenset({"gaincal", "bandpass", "fluxscale", "polcal"})
_APPLYCAL_STATE_PRESERVING_STAGES = frozenset(
    {
        "tclean",
        "make_mask",
        "setjy",
        "setjy_polcal",
        "gaincal",
        "bandpass",
        "fluxscale",
        "polcal",
        "priorcals",
        "flag_caltable",
    }
)
_CASA_FIELD_META_CHARS = frozenset("*?~><^/;!&|()[]\"'")
_MODEL_STAGES = frozenset({"setjy", "setjy_polcal"})
_MODEL_CONSUMER_STAGES = frozenset(
    {"initial_bandpass", "initial_rflag", "gaincal", "bandpass", "polcal", "postcal_flag"}
)
_INPLACE_MS_MUTATOR_STAGES = frozenset(
    {
        "initial_rflag",
        "rflag",
        "postcal_flag",
        "flag_data",
        "setjy",
        "setjy_polcal",
        "applycal",
    }
)
_SCRIPTLESS_TOOLS = frozenset({"ms_casa_tool", "ms_sdm_summary"})
_CASA_TASK_CORRECTED_CONSUMERS = frozenset(
    {
        "statwt",
        "split",
        "mstransform",
        "uvsub",
        "uvcontsub",
        "uvcontsub_old",
        "cvel",
        "cvel2",
        "phaseshift",
        "fixvis",
        "hanningsmooth",
        "flagcmd",
        "concat",
        "virtualconcat",
        "exportuvfits",
        "exportasdm",
    }
)


# What append accepts: the replayable write tools, and 'manual' for off-tool work
# (a hand-edited or hand-written script).
_APPENDABLE = frozenset(_RUN_REGISTRY) | {"manual"}


@functools.cache
def _run_supports_execute(tool: str) -> bool:
    mod_name = _RUN_REGISTRY.get(tool)
    if not mod_name:
        return False
    try:
        mod = importlib.import_module(mod_name)
        sig = inspect.signature(mod.run)
    except Exception:
        return tool not in _SCRIPTLESS_TOOLS
    return "execute" in sig.parameters


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canon_path(raw: str, wd: Path) -> str:
    if not raw or not str(raw).strip():
        return ""
    p = Path(str(raw)).expanduser()
    if p.is_absolute():
        return str(p.resolve())
    wd_abs = wd.expanduser().resolve()
    in_wd = wd_abs / p
    if in_wd.exists():
        return str(in_wd.resolve())
    in_cwd = p.resolve()
    if in_cwd.exists():
        return str(in_cwd)
    if (wd_abs.parent / p).exists():
        return str((wd_abs.parent / p).resolve())
    return str(in_wd.resolve())


def _is_ms_path(p: str) -> bool:
    return p.rstrip("/").lower().endswith((".ms", ".mms"))


def _ms_parent_paths(p: str) -> list[str]:
    return [str(anc) for anc in Path(p).parents if _is_ms_path(anc.name)]


def _add_ms_target(raw: str, wd: Path, out: set[str]) -> None:
    cp = _canon_path(raw, wd)
    if not cp:
        return
    out.add(cp)
    out.update(_ms_parent_paths(cp))


def _is_empty_priorcals(grp: list[dict], prods_c: tuple[str, ...], wd: Path) -> bool:
    """True when a priorcals group produced zero caltables (product is the MS or empty)."""
    if str(grp[0].get("stage", "")) != "priorcals":
        return False
    meas = grp[-1].get("measurement") if isinstance(grp[-1].get("measurement"), dict) else {}
    if meas.get("n_priorcals") == 0:
        return True
    if not prods_c:
        return True
    params = grp[-1].get("params") if isinstance(grp[-1].get("params"), dict) else {}
    ms_c = _canon_path(str(params.get("ms_path", "")), wd)
    return all(_is_ms_path(p) or (bool(ms_c) and p == ms_c) for p in prods_c)


def _flagmanager_restore_version(params: dict, meas: dict) -> str:
    """Return the non-empty string versionname of a flagmanager entry, else empty string."""
    inner = params.get("params") if isinstance(params.get("params"), dict) else {}
    for d in (meas, params, inner):
        val = d.get("versionname")
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _is_postcal_flag_restore_version(versionname: str | None) -> bool:
    """True for explicit post-applycal flagging backups (never applycal rollbacks).

    Empty or unrecognized version names return False so they conservatively
    follow the applycal-rollback path.
    """
    if not isinstance(versionname, str):
        return False
    ver = versionname.strip().lower()
    if not ver:
        return False
    if ver in ("before_rflag", "before_postcal_flag"):
        return True
    return any(
        ver.startswith(prefix) and len(ver) > len(prefix)
        for prefix in ("before_rflag_", "before_postcal_flag_", "postcal_")
    )


def _is_skipped_initial_rflag(stg: str, params: dict | None, meas: dict | None) -> bool:
    if stg != "initial_rflag":
        return False
    p = params if isinstance(params, dict) else {}
    m = meas if isinstance(meas, dict) else {}
    return (
        p.get("skip_no_model") is True
        or str(m.get("mode") or "").strip().lower() == "skipped_no_model"
    )


def _parse_plain_field_tokens(sel: str | None) -> frozenset[str] | None:
    """Return literal field-name tokens if ``sel`` has no wildcards or numeric IDs, else None."""
    if not isinstance(sel, str):
        return None
    stripped = sel.strip()
    if not stripped:
        return None
    tokens: set[str] = set()
    for raw_tok in stripped.split(","):
        tok = raw_tok.strip()
        if not tok or tok.isdigit() or any(ch in _CASA_FIELD_META_CHARS for ch in tok):
            return None
        tokens.add(tok)
    return frozenset(tokens) if tokens else None


def _field_sels_may_overlap(a: str | None, b: str | None) -> bool:
    """Fail-safe field overlap check: False only when both are disjoint plain literal name sets."""
    ta = _parse_plain_field_tokens(a)
    tb = _parse_plain_field_tokens(b)
    if ta is None or tb is None:
        return True
    return not ta.isdisjoint(tb)


def _field_sel_covers(superset_sel: str | None, target_sel: str | None) -> bool:
    """True when ``superset_sel`` is guaranteed to cover every field selected by ``target_sel``."""
    if isinstance(superset_sel, str) and not superset_sel.strip():
        return True
    if (
        superset_sel is not None
        and target_sel is not None
        and superset_sel.strip() == target_sel.strip()
    ):
        return True
    tsup = _parse_plain_field_tokens(superset_sel)
    ttgt = _parse_plain_field_tokens(target_sel)
    return tsup is not None and ttgt is not None and ttgt <= tsup


def _group_field_sel(grp: list[dict]) -> str | None:
    from ms_inspect.util.formatting import normalize_field_sel

    params = grp[-1].get("params") if isinstance(grp[-1].get("params"), dict) else {}
    inner = params.get("params") if isinstance(params.get("params"), dict) else {}
    meas = grp[-1].get("measurement") if isinstance(grp[-1].get("measurement"), dict) else {}
    for d in (params, inner, meas):
        if "field" in d and d["field"] is not None:
            return normalize_field_sel(str(d["field"]))
    return None


def _canonicalize_spw_sel(raw: str) -> str:
    """Canonicalize a CASA SpW string: ''/'*' -> '', whole-SpW lists -> compact ranges."""
    norm = normalize_spw_sel(raw).strip()
    if not norm or norm == "*":
        return ""
    try:
        ids = parse_spw_ids_unbounded(norm, channels="reject", allow_wildcard=True)
    except ValueError:
        return norm
    if ids is None:
        return ""
    return format_spw_ranges(ids)


def _read_first_spw_key(dicts: tuple[dict, ...], key: str) -> tuple[bool, str | None]:
    """Scan dicts for ``key``; return (found, value_or_None_on_malformed).

    Non-string non-None values return ``(True, None)`` (malformed sentinel).
    Whitespace-only strings fall through to later dicts.
    """
    for d in dicts:
        if key not in d or d[key] is None:
            continue
        raw = d[key]
        if not isinstance(raw, str):
            return True, None
        norm = normalize_spw_sel(raw).strip()
        if norm:
            return True, norm
    return False, ""


def _group_spw_sel(grp: list[dict]) -> str | None:
    """Extract canonical SpW selection for a stage-log group, or None if malformed.

    Reads ``measurement['spw']`` before ``params['spw']`` / ``inner['spw']``
    (falling back past whitespace-only measurement values), handles
    ``postcal_flag``'s ``keep_spw``/``drop_spw`` and ``initial_bandpass``'s
    ``all_spw``, and treats missing entries as ``''`` (all SpWs).
    """
    stg = str(grp[0].get("stage", ""))
    params = grp[-1].get("params") if isinstance(grp[-1].get("params"), dict) else {}
    inner = params.get("params") if isinstance(params.get("params"), dict) else {}
    meas = grp[-1].get("measurement") if isinstance(grp[-1].get("measurement"), dict) else {}
    dicts = (meas, params, inner)

    found, val = _read_first_spw_key(dicts, "spw")
    if found:
        return None if val is None else _canonicalize_spw_sel(val)

    if stg == "postcal_flag":
        keep_found, keep_val = _read_first_spw_key(dicts, "keep_spw")
        if keep_found and keep_val is None:
            return None
        drop_found, drop_val = _read_first_spw_key(dicts, "drop_spw")
        if drop_found and drop_val is None:
            return None
        if not keep_found or keep_val == "*":
            return ""
        parts = [p for p in (keep_val, drop_val) if p]
        return _canonicalize_spw_sel(",".join(parts)) if parts else ""

    if stg == "initial_bandpass":
        ib_found, ib_val = _read_first_spw_key(dicts, "all_spw")
        if ib_found:
            return None if ib_val is None else _canonicalize_spw_sel(ib_val)

    return ""


def _spw_may_overlap_safe(a: str | None, b: str | None) -> bool:
    """Fail-safe SpW overlap check treating malformed ``None`` as overlapping everything."""
    if a is None or b is None:
        return True
    return spw_sels_may_overlap(a, b)


def _spw_covers_safe(covering: str | None, covered: str | None) -> bool:
    """Fail-safe SpW cover check treating malformed ``None`` as never covering/dropping."""
    if covering is None or covered is None:
        return False
    return spw_sel_covers(covering, covered)


def _has_consumer_between(
    entries: list[tuple[int, str | None, str | None]],
    lo: int,
    hi: int,
    field_sel: str | None = None,
    spw_sel: str | None = "",
) -> bool:
    return any(
        lo < x < hi
        and _field_sels_may_overlap(f_sel, field_sel)
        and _spw_may_overlap_safe(s_sel, spw_sel)
        for x, f_sel, s_sel in entries
    )


def _normalize_csv_tokens(raw: str) -> str:
    from ms_inspect.util.formatting import normalize_field_sel

    norm = normalize_field_sel(raw)
    if not norm.strip():
        return ""
    return ",".join(tok.strip() for tok in norm.split(","))


def _applycal_canonical_sig(grp: list[dict], prods_c: tuple[str, ...], wd: Path) -> tuple | None:
    """Canonical semantic signature of an applycal group for no-op duplicate collapse.

    Returns None when MS, field, or gaintable is missing so sparse records are never collapsed.
    """
    params = grp[-1].get("params") if isinstance(grp[-1].get("params"), dict) else {}
    meas = grp[-1].get("measurement") if isinstance(grp[-1].get("measurement"), dict) else {}
    ms_c = prods_c[0] if prods_c else _canon_path(str(params.get("ms_path", "")), wd)
    raw_field = params.get("field") if "field" in params else meas.get("field")
    raw_gts = params.get("gaintable")
    gts = (
        raw_gts
        if isinstance(raw_gts, (list, tuple))
        else ([raw_gts] if isinstance(raw_gts, str) and raw_gts else [])
    )
    if not ms_c or raw_field is None or not gts:
        return None
    gts_c = tuple(_canon_path(g, wd) for g in gts if isinstance(g, str) and g)
    if len(gts_c) != len(gts):
        return None
    n = len(gts_c)
    raw_gf = params.get("gainfield")
    gf = (
        tuple(_normalize_csv_tokens(str(x)) for x in raw_gf)
        if isinstance(raw_gf, (list, tuple)) and raw_gf
        else ("",) * n
    )
    raw_interp = params.get("interp")
    interp = (
        tuple(str(x).strip().lower() for x in raw_interp)
        if isinstance(raw_interp, (list, tuple)) and raw_interp
        else ("linear",) * n
    )
    raw_spwmap = params.get("spwmap")
    if isinstance(raw_spwmap, (list, tuple)) and raw_spwmap:
        rows: list[tuple] = []
        for row in raw_spwmap:
            if isinstance(row, (list, tuple)):
                rows.append(tuple(row))
            else:
                rows.append((row,))
        spwmap: tuple = () if all(len(r) == 0 for r in rows) else tuple(rows)
    else:
        spwmap = ()
    norm_spw = _group_spw_sel(grp)
    if norm_spw is None:
        return None
    calwt = bool(params.get("calwt", False))
    applymode = str(meas.get("applymode") or params.get("applymode") or "calflag").strip().lower()
    parang = bool(meas["parang"] if "parang" in meas else params.get("parang", True))
    ignored = {
        "ms_path",
        "field",
        "spw",
        "gaintable",
        "gainfield",
        "interp",
        "spwmap",
        "calwt",
        "applymode",
        "parang",
        "flagbackup",
        "workdir",
        "execute",
    }
    extra_keys = sorted(
        k for k in params if k not in ignored and params[k] not in (None, False, "", {}, [])
    )
    extras = tuple((k, json.dumps(params[k], sort_keys=True, default=str)) for k in extra_keys)
    return (
        ms_c,
        _normalize_csv_tokens(str(raw_field)),
        norm_spw,
        gts_c,
        gf,
        interp,
        spwmap,
        calwt,
        applymode,
        parang,
        extras,
    )


def _stage_to_tool(stage: str) -> str:
    if stage.startswith("ms_casa_task:"):
        return "ms_casa_task"
    if stage == "ms_casa_tool" or stage.startswith("ms_casa_tool:"):
        return "ms_casa_tool"
    return _STAGE_TO_TOOL.get(stage, stage)


def _casa_tool_inputs_and_outputs(params: dict, wd: Path) -> tuple[set[str], set[str]]:
    """Return canonical (external_inputs, created_outputs) for an ms_casa_tool call list."""
    ext_in: set[str] = set()
    created: set[str] = set()
    calls = params.get("calls")
    if not isinstance(calls, list):
        return ext_in, created

    for call in calls:
        if not isinstance(call, dict):
            continue
        method = str(call.get("method") or "")
        raw_args = call.get("args")
        raw_kw = call.get("kwargs") if isinstance(call.get("kwargs"), dict) else {}
        if method in ("copy", "create", "fromascii", "fromfits"):
            dest: object = ""
            if isinstance(raw_args, dict):
                dest = (
                    raw_args.get("newtablename")
                    or raw_args.get("tablename")
                    or raw_kw.get("newtablename")
                    or raw_kw.get("tablename")
                    or ""
                )
            elif isinstance(raw_args, (list, tuple)):
                dest = (
                    raw_kw.get("newtablename")
                    or raw_kw.get("tablename")
                    or (raw_args[0] if raw_args else "")
                )
            else:
                dest = raw_kw.get("newtablename") or raw_kw.get("tablename") or ""
            if isinstance(dest, str) and dest:
                dc = _canon_path(dest, wd)
                if dc:
                    created.add(dc)
        elif method == "open":
            tbl: object = ""
            open_keys = ("tablename", "thems", "filename", "infile", "msfile")
            if isinstance(raw_args, dict):
                tbl = next(
                    (raw_args[k] for k in open_keys if raw_args.get(k)),
                    "",
                ) or next((raw_kw[k] for k in open_keys if raw_kw.get(k)), "")
            elif isinstance(raw_args, (list, tuple)):
                tbl = next((raw_kw[k] for k in open_keys if raw_kw.get(k)), "") or (
                    raw_args[0] if raw_args else ""
                )
            else:
                tbl = next((raw_kw[k] for k in open_keys if raw_kw.get(k)), "")
            if isinstance(tbl, str) and tbl:
                tc = _canon_path(tbl, wd)
                if (
                    tc
                    and tc not in created
                    and not any(str(anc) in created for anc in Path(tc).parents)
                ):
                    ext_in.add(tc)
    return ext_in, created


def _group_input_caltables(grp: list[dict], prods_canon: tuple[str, ...], wd: Path) -> set[str]:
    """Return canonical caltable paths consumed as inputs by ``grp``."""
    stg = str(grp[0].get("stage", ""))
    params = grp[-1].get("params") if isinstance(grp[-1].get("params"), dict) else {}
    inner = params.get("params") if isinstance(params.get("params"), dict) else {}
    prods_set = set(prods_canon)
    out: set[str] = set()

    for pdict in (params, inner):
        for key in ("gaintable", "priorcals"):
            val = pdict.get(key)
            items = (
                val
                if isinstance(val, (list, tuple))
                else ([val] if isinstance(val, str) and val else [])
            )
            for item in items:
                if isinstance(item, str) and item:
                    ct_c = _canon_path(item, wd)
                    if ct_c and ct_c not in prods_set:
                        out.add(ct_c)
        if stg == "fluxscale" or stg.startswith("ms_casa_task:"):
            for key in ("caltable", "tablein"):
                val = pdict.get(key)
                if isinstance(val, str) and val:
                    ct_c = _canon_path(val, wd)
                    if ct_c and ct_c not in prods_set:
                        out.add(ct_c)

    if stg == "ms_casa_tool" or stg.startswith("ms_casa_tool:"):
        ext_in, _ = _casa_tool_inputs_and_outputs(params, wd)
        for tc in ext_in:
            if not _is_ms_path(tc) and not _ms_parent_paths(tc) and tc not in prods_set:
                out.add(tc)
    return out


def _group_ms_targets(grp: list[dict], wd: Path) -> set[str]:
    """Return canonical Measurement Set paths touched or read as input by ``grp``."""
    head = grp[0]
    tail = grp[-1]
    stg = str(head.get("stage", ""))
    params = tail.get("params") if isinstance(tail.get("params"), dict) else {}
    inner_params = params.get("params") if isinstance(params.get("params"), dict) else {}
    out: set[str] = set()

    for pdict in (params, inner_params):
        for key in ("ms_path", "vis"):
            val = pdict.get(key)
            if isinstance(val, str) and val:
                _add_ms_target(val, wd, out)
            elif isinstance(val, (list, tuple)):
                for item in val:
                    if isinstance(item, str) and item:
                        _add_ms_target(item, wd, out)

    if stg == "ms_casa_tool" or stg.startswith("ms_casa_tool:"):
        ext_in, _ = _casa_tool_inputs_and_outputs(params, wd)
        for tc in ext_in:
            _add_ms_target(tc, wd, out)

    for g in grp:
        meas = g.get("measurement")
        if isinstance(meas, dict):
            mip = meas.get("modifies_in_place")
            if isinstance(mip, (list, tuple)):
                for item in mip:
                    if isinstance(item, str) and (
                        _is_ms_path(item) or bool(_ms_parent_paths(item))
                    ):
                        _add_ms_target(item, wd, out)
        prod = g.get("product")
        if (
            isinstance(prod, str)
            and prod
            and (
                stg in _INPLACE_MS_MUTATOR_STAGES
                or (
                    (
                        not stg.startswith(("ms_casa_task:", "ms_casa_tool"))
                        or stg == "ms_casa_task:flagmanager"
                    )
                    and (_is_ms_path(prod) or bool(_ms_parent_paths(prod)))
                )
            )
        ):
            _add_ms_target(prod, wd, out)
    out.discard("")
    return out


def _group_recreated_ms(grp: list[dict], prods_canon: tuple[str, ...], wd: Path) -> set[str]:
    """Return canonical MS paths freshly created/split from scratch by ``grp``."""
    stg = str(grp[0].get("stage", ""))
    params = grp[-1].get("params") if isinstance(grp[-1].get("params"), dict) else {}
    if stg == "import_asdm":
        return {p for p in prods_canon if _is_ms_path(p)}
    if stg == "preflag":
        src_ms = _canon_path(str(params.get("ms_path", "")), wd)
        if src_ms:
            return {p for p in prods_canon if p != src_ms}
        if len(prods_canon) >= 2:
            return {prods_canon[-1]}
    return set()


def _is_corrected_consumer(stg: str, params: dict, meas: dict | None = None) -> bool:
    """True when ``stg`` consumes ``CORRECTED_DATA`` to mutate visibilities or model."""
    meas_d = meas if isinstance(meas, dict) else {}
    if stg == "initial_rflag":
        return not _is_skipped_initial_rflag(stg, params, meas_d)
    if stg in ("rflag", "postcal_flag"):
        return str(params.get("datacolumn", "corrected")).lower() != "data"
    if stg == "tclean":
        return str(params.get("savemodel", "none")).lower() != "none"
    if stg == "ms_casa_tool" or stg.startswith("ms_casa_tool:"):
        return params.get("allow_write") is not False or bool(meas_d.get("written_paths"))
    if stg.startswith("ms_casa_task:"):
        task_name = stg.split(":", 1)[1]
        if task_name not in _CASA_TASK_CORRECTED_CONSUMERS:
            return False
        inner = params.get("params") if isinstance(params.get("params"), dict) else params
        return str(inner.get("datacolumn", "")).lower() != "data"
    return False


def _is_model_consumer(stg: str, params: dict | None = None, meas: dict | None = None) -> bool:
    if stg == "initial_rflag":
        return not _is_skipped_initial_rflag(stg, params, meas)
    if stg in _MODEL_CONSUMER_STAGES:
        return True
    if stg == "rflag":
        dc = str((params or {}).get("datacolumn", "corrected")).lower()
        return dc in ("residual", "residual_data", "model", "model_data")
    if stg == "ms_casa_tool" or stg.startswith("ms_casa_tool:"):
        return True
    if stg.startswith("ms_casa_task:"):
        task_name = stg.split(":", 1)[1]
        return task_name in _CASA_TASK_CORRECTED_CONSUMERS or task_name == "blcal"
    return False


def _has_idx_between(indices: list[int], lo: int, hi: int) -> bool:
    return any(lo < x < hi for x in indices)


def _strip_unsupported_execute(records: list[dict]) -> list[dict]:
    out: list[dict] = []
    for rec in records:
        r_copy = dict(rec)
        t_name = str(r_copy.get("tool") or "")
        if (
            t_name in _RUN_REGISTRY
            and not _run_supports_execute(t_name)
            and isinstance(r_copy.get("params"), dict)
            and "execute" in r_copy["params"]
        ):
            p_copy = dict(r_copy["params"])
            p_copy.pop("execute", None)
            r_copy["params"] = p_copy
        out.append(r_copy)
    return out


def load_effective_records(wd: Path) -> list[dict]:
    """Derive ordered, deduplicated replay records from stage_log.jsonl + reduction_log.jsonl."""
    from ms_inspect.util.formatting import normalize_field_sel

    manual_records = _strip_unsupported_execute(_read_records(wd / _LOG_NAME))
    stage_entries = [
        e
        for e in read_stage_log(wd)
        if e.get("exists") is True and e.get("stage") and e.get("stage") not in _NON_MUTATING_STAGES
    ]
    if not stage_entries:
        return manual_records

    # 1. Group consecutive multi-product lines emitted by the same script/call.
    groups: list[list[dict]] = []
    for entry in stage_entries:
        if groups:
            prev = groups[-1][-1]
            prev_products = {
                _canon_path(str(g.get("product", "")), wd) for g in groups[-1] if g.get("product")
            }
            entry_prod_c = _canon_path(str(entry.get("product", "")), wd)
            same_script = (
                bool(entry.get("script_path"))
                and entry.get("script_path") == prev.get("script_path")
                and entry.get("script_sha256") == prev.get("script_sha256")
                and entry.get("stage") == prev.get("stage")
                and entry_prod_c not in prev_products
            )
            same_inproc_multi = (
                not entry.get("script_path")
                and not prev.get("script_path")
                and entry.get("stage") in _MULTI_PRODUCT_STAGES
                and entry.get("stage") == prev.get("stage")
                and entry.get("params") == prev.get("params")
                and entry_prod_c not in prev_products
            )
            if same_script or same_inproc_multi:
                groups[-1].append(entry)
                continue
        groups.append([entry])

    group_prods_canon: list[tuple[str, ...]] = []
    group_input_cts: list[set[str]] = []
    last_recreate_idx: dict[str, int] = {}
    first_preflag_src_idx: dict[str, int] = {}
    last_preflag_src_idx: dict[str, int] = {}
    for idx, grp in enumerate(groups):
        prods_c = tuple(
            p_c
            for g in grp
            if g.get("product")
            for p_c in (_canon_path(str(g.get("product", "")), wd),)
            if p_c
        )
        group_prods_canon.append(prods_c)
        group_input_cts.append(_group_input_caltables(grp, prods_c, wd))
        for new_ms in _group_recreated_ms(grp, prods_c, wd):
            last_recreate_idx[new_ms] = idx
        if str(grp[0].get("stage", "")) == "preflag":
            pf_params = grp[-1].get("params") if isinstance(grp[-1].get("params"), dict) else {}
            pf_src = _canon_path(str(pf_params.get("ms_path", "")), wd) or (
                prods_c[0] if prods_c else ""
            )
            if pf_src:
                first_preflag_src_idx.setdefault(pf_src, idx)
                last_preflag_src_idx[pf_src] = idx

    # Forward invalidity pre-pass: any step whose input MS is recreated from scratch
    # later (import_asdm / preflag retry), or whose flags on src_ms were rolled back
    # by a later preflag retry restoring 'before_preflag', cannot run before the retry.
    wiped_indices: set[int] = set()
    preflag_retried_srcs = {
        m
        for m, last_i in last_preflag_src_idx.items()
        if first_preflag_src_idx.get(m, last_i) < last_i
    }
    if last_recreate_idx or preflag_retried_srcs:
        invalid_paths: set[str] = set()

        def _path_is_invalid(p_c: str) -> bool:
            if not p_c:
                return False
            if p_c in invalid_paths:
                return True
            return any(str(anc) in invalid_paths for anc in Path(p_c).parents)

        def _rolled_back_by_preflag_retry(p_c: str, stage_name: str, step_idx: int) -> bool:
            if stage_name in ("set_intents", "intents", "priorcals", "setjy", "setjy_polcal"):
                return False
            candidates = [p_c] + _ms_parent_paths(p_c)
            return any(
                c in preflag_retried_srcs
                and first_preflag_src_idx[c] < step_idx < last_preflag_src_idx[c]
                for c in candidates
            )

        for idx, grp in enumerate(groups):
            stg = str(grp[0].get("stage", ""))
            params = grp[-1].get("params") if isinstance(grp[-1].get("params"), dict) else {}
            meas = (
                grp[-1].get("measurement") if isinstance(grp[-1].get("measurement"), dict) else {}
            )
            prods_c = group_prods_canon[idx]

            if stg == "import_asdm":
                recreated = _group_recreated_ms(grp, prods_c, wd)
                if any(last_recreate_idx.get(m, -1) > idx for m in recreated):
                    wiped_indices.add(idx)
                    invalid_paths.update(recreated)
                else:
                    for m in recreated:
                        invalid_paths.discard(m)
                continue

            if stg == "preflag":
                src_ms = _canon_path(str(params.get("ms_path", "")), wd) or (
                    prods_c[0] if prods_c else ""
                )
                recreated = _group_recreated_ms(grp, prods_c, wd)
                if (
                    _path_is_invalid(src_ms)
                    or (src_ms and last_preflag_src_idx.get(src_ms, -1) > idx)
                    or any(last_recreate_idx.get(m, -1) > idx for m in recreated)
                ):
                    wiped_indices.add(idx)
                    invalid_paths.update(recreated)
                else:
                    for m in recreated:
                        invalid_paths.discard(m)
                continue

            req_inputs: set[str] = set(group_input_cts[idx])
            created_outs: set[str] = set()

            if stg == "ms_casa_tool" or stg.startswith("ms_casa_tool:"):
                ext_in, tool_created = _casa_tool_inputs_and_outputs(params, wd)
                req_inputs.update(ext_in)
                if tool_created:
                    created_outs.update(tool_created)
                else:
                    req_inputs.update(prods_c)
            elif stg == "flag_caltable":
                ct_c = (
                    prods_c[0] if prods_c else _canon_path(str(params.get("caltable_path", "")), wd)
                )
                if ct_c:
                    req_inputs.add(ct_c)
            elif (
                stg in _INPLACE_MS_MUTATOR_STAGES
                or stg in ("set_intents", "intents", "ms_casa_task:flagmanager")
                or (stg.startswith("ms_casa_task:") and bool(meas.get("modifies_in_place")))
            ):
                req_inputs.update(_group_ms_targets(grp, wd))
            elif stg == "priorcals":
                ms_c = _canon_path(str(params.get("ms_path", "")), wd)
                req_inputs.update(_group_ms_targets(grp, wd))
                if ms_c:
                    req_inputs.add(ms_c)
                if not _is_empty_priorcals(grp, prods_c, wd):
                    created_outs.update(
                        p for p in prods_c if not _is_ms_path(p) and (not ms_c or p != ms_c)
                    )
            elif stg == "initial_bandpass":
                ms_c = _canon_path(str(params.get("ms_path", "")), wd) or (
                    prods_c[-1] if prods_c and _is_ms_path(prods_c[-1]) else ""
                )
                if ms_c:
                    req_inputs.add(ms_c)
                created_outs.update(p for p in prods_c if p != ms_c)
            else:
                req_inputs.update(_group_ms_targets(grp, wd) - set(prods_c))
                created_outs.update(prods_c)

            input_recreated_later = any(
                last_recreate_idx.get(p, -1) > idx
                or _rolled_back_by_preflag_retry(p, stg, idx)
                or any(last_recreate_idx.get(anc, -1) > idx for anc in _ms_parent_paths(p))
                for p in req_inputs
            )
            if input_recreated_later or any(_path_is_invalid(p) for p in req_inputs):
                wiped_indices.add(idx)
                invalid_paths.update(created_outs)
            else:
                for co in created_outs:
                    invalid_paths.discard(co)

    first_orphanable_solve_idx: dict[str, int] = {}
    for i, g_i in enumerate(groups):
        if i in wiped_indices:
            continue
        s_i = str(g_i[0].get("stage", ""))
        m_i = g_i[-1].get("measurement") if isinstance(g_i[-1].get("measurement"), dict) else {}
        p_i = group_prods_canon[i]
        is_ct_solve_i = s_i in _ORPHANABLE_CALTABLE_STAGES or (
            s_i.startswith("ms_casa_task:")
            and bool(p_i)
            and not any(_is_ms_path(p) for p in p_i)
            and not m_i.get("modifies_in_place")
        )
        if is_ct_solve_i:
            for pc in p_i:
                if not _is_ms_path(pc):
                    first_orphanable_solve_idx.setdefault(pc, i)

    # 2. Walk newest -> oldest, dropping superseded solves, orphaned caltable flags,
    #    superseded applycals, and mutations on MSs that a later step recreated from scratch.
    #    kept_applied_ms_for_ct records ONLY kept applycal / initial_bandpass steps so a
    #    dropped applycal never keeps dead upstream solves or flags alive.
    kept_groups_rev: list[tuple[int, list[dict]]] = []
    kept_applied_ms_for_ct: dict[str, list[tuple[int, str, str | None, str | None]]] = {}
    kept_applycals_by_ms: dict[str, list[tuple[int, str | None, str | None]]] = {}
    kept_priorcals_ms: set[str] = set()
    kept_products_by_stage: dict[str, set[str]] = {}
    next_kept_solve_for_prod: dict[str, int] = {}
    kept_caltable_consumers_by_ct: dict[str, list[int]] = {}
    dropped_caltable_consumers_by_ct: dict[str, list[int]] = {}
    kept_tclean_at: dict[str, int] = {}
    kept_tclean_products: set[str] = set()
    kept_auto_flag_caltables: set[str] = set()
    kept_setjy_at: dict[tuple[str, str, str], list[tuple[int, str | None]]] = {}
    kept_applycal_by_ms: dict[
        str, list[tuple[int, str, str | None, set[str], tuple[str, ...], str]]
    ] = {}
    rolled_back_apply_by_ms: dict[str, int] = {}
    kept_corrected_consumers_by_ms: dict[str, list[tuple[int, str | None, str | None]]] = {}
    kept_corrected_readers_by_ms: dict[str, list[tuple[int, str | None, str | None]]] = {}
    kept_model_consumers_by_ms: dict[str, list[int]] = {}
    kept_model_write_by_ms: dict[str, int] = {}
    kept_ms_activity_by_ms: dict[str, list[int]] = {}

    def _ct_consumed_before_resolve(
        ct_c: str, step_idx: int, resolve_idx: int, *, allow_self_apply: bool = True
    ) -> bool:
        if _has_idx_between(kept_caltable_consumers_by_ct.get(ct_c, []), step_idx, resolve_idx):
            return True
        min_apply_idx = step_idx if allow_self_apply else step_idx + 1
        for a_idx, ms_c, a_field, a_spw in kept_applied_ms_for_ct.get(ct_c, ()):
            if min_apply_idx <= a_idx < resolve_idx and _has_consumer_between(
                kept_corrected_consumers_by_ms.get(ms_c, []),
                a_idx,
                resolve_idx,
                a_field,
                a_spw,
            ):
                return True
        return False

    def _ct_has_kept_consumer(ct_c: str, step_idx: int, resolve_hi: int) -> bool:
        return _has_idx_between(
            kept_caltable_consumers_by_ct.get(ct_c, []), step_idx, resolve_hi
        ) or any(
            step_idx < a_idx < resolve_hi for a_idx, _, _, _ in kept_applied_ms_for_ct.get(ct_c, ())
        )

    def _ct_has_dropped_consumer(ct_c: str, step_idx: int, resolve_hi: int) -> bool:
        return _has_idx_between(
            dropped_caltable_consumers_by_ct.get(ct_c, []), step_idx, resolve_hi
        )

    def _record_dropped_apply_inputs(step_idx: int, mode: str, has_later_overlap: bool) -> None:
        if mode != "calonly" and has_later_overlap:
            for in_ct in group_input_cts[step_idx]:
                dropped_caltable_consumers_by_ct.setdefault(in_ct, []).append(step_idx)

    for idx in range(len(groups) - 1, -1, -1):
        if idx in wiped_indices:
            continue
        grp = groups[idx]
        stg = str(grp[0].get("stage", ""))
        params = grp[-1].get("params") if isinstance(grp[-1].get("params"), dict) else {}
        meas = grp[-1].get("measurement") if isinstance(grp[-1].get("measurement"), dict) else {}
        prods_c = group_prods_canon[idx]
        ms_targets = _group_ms_targets(grp, wd)
        is_casa_task_solve = (
            stg.startswith("ms_casa_task:")
            and bool(prods_c)
            and not any(_is_ms_path(p) for p in prods_c)
            and not meas.get("modifies_in_place")
        )

        # (a2) ms_casa_task:flagmanager(mode='restore'): preserve explicit post-applycal
        #      flagging restores (before_rflag*, before_postcal_flag*, postcal_*); drop
        #      applycal rollbacks (applycal_*, pre_selfcal*, empty/unknown) and track the
        #      nearest subsequent restore per MS so earlier unconsumed applycals are pruned.
        inner_params = params.get("params") if isinstance(params.get("params"), dict) else {}
        if (
            stg == "ms_casa_task:flagmanager"
            and str(meas.get("mode") or params.get("mode") or inner_params.get("mode") or "")
            .strip()
            .lower()
            == "restore"
        ):
            restore_ver = _flagmanager_restore_version(params, meas)
            if not _is_postcal_flag_restore_version(restore_ver):
                for m_c in ms_targets:
                    rolled_back_apply_by_ms[m_c] = idx
                continue

        # (b) set_intents / intents: deduplicate by canonical MS path so replay never
        #     triggers IntentsAlreadyPopulatedError on a second call.
        if stg in ("set_intents", "intents"):
            ms_c = prods_c[0] if prods_c else _canon_path(str(params.get("ms_path", "")), wd)
            if ms_c:
                already_si = kept_products_by_stage.setdefault("set_intents", set())
                if ms_c in already_si:
                    continue
                already_si.add(ms_c)

        # (c) tclean: deduplicate by canonical imagename (handles hogbom -> mtmfs suffix change)
        #     and drop rejected/quarantined products whose original path was moved to wd/rejected/.
        elif stg == "tclean":
            img_raw = str(params.get("imagename") or "")
            img_c = _canon_path(img_raw, wd) if img_raw else ""
            if not img_c and prods_c:
                p0 = prods_c[0]
                if p0.endswith(".image.tt0"):
                    img_c = p0[: -len(".image.tt0")]
                elif p0.endswith(".image"):
                    img_c = p0[: -len(".image")]
            ms_c = _canon_path(str(params.get("ms_path", "")), wd)
            saves_model = str(params.get("savemodel", "none")).lower() != "none"
            rej_dir = wd / "rejected"
            if prods_c and rej_dir.is_dir():
                p0 = prods_c[0]
                p0_path = Path(p0)
                if not p0_path.exists():
                    is_quarantined = (rej_dir / p0_path.name).exists()
                    if not is_quarantined and img_c and p0.startswith(img_c):
                        suffix = p0[len(img_c) :]
                        is_quarantined = any(
                            rej_dir.glob(
                                f"{glob.escape(Path(img_c).name)}.attempt*{glob.escape(suffix)}"
                            )
                        )
                    if is_quarantined:
                        next_mw = (
                            kept_model_write_by_ms.get(ms_c, len(groups)) if ms_c else len(groups)
                        )
                        if not (
                            saves_model
                            and ms_c
                            and _has_idx_between(
                                kept_model_consumers_by_ms.get(ms_c, []), idx, next_mw
                            )
                        ):
                            continue
            if img_c:
                later_img_idx = kept_tclean_at.get(img_c, -1)
                if later_img_idx > idx and not (
                    saves_model
                    and ms_c
                    and _has_idx_between(
                        kept_model_consumers_by_ms.get(ms_c, []), idx, later_img_idx
                    )
                ):
                    continue
            elif prods_c and set(prods_c) <= kept_tclean_products:
                continue
            if img_c:
                kept_tclean_at[img_c] = idx
            if saves_model and ms_c:
                kept_model_write_by_ms[ms_c] = idx
            kept_tclean_products.update(prods_c)

        # (d) Product-producing solve/setup stages and caltable-producing ms_casa_task:*
        #     (including subset partial crashes, empty-priors priorcals, and rolled-back
        #     orphan caltable solves).
        elif (stg in _PRODUCT_SOLVE_STAGES or is_casa_task_solve) and (
            prods_c or stg == "priorcals"
        ):
            if stg == "priorcals" and _is_empty_priorcals(grp, prods_c, wd):
                pc_ms = _group_ms_targets(grp, wd)
                ms_c_pc = _canon_path(str(params.get("ms_path", "")), wd)
                if ms_c_pc:
                    pc_ms.add(ms_c_pc)
                if pc_ms and pc_ms <= kept_priorcals_ms:
                    continue
                kept_priorcals_ms.update(pc_ms)
            else:
                already = kept_products_by_stage.get(stg, set())
                if prods_c and set(prods_c) <= already:
                    if stg in ("import_asdm", "preflag", "set_intents"):
                        continue
                    consumed = any(
                        _ct_consumed_before_resolve(
                            p_c, idx, next_kept_solve_for_prod.get(p_c, idx)
                        )
                        for p_c in prods_c
                        if not _is_ms_path(p_c)
                    )
                    if not consumed and stg == "initial_bandpass":
                        ms_c_self = _canon_path(str(params.get("ms_path", "")), wd) or (
                            prods_c[-1] if _is_ms_path(prods_c[-1]) else ""
                        )
                        ib_field = (
                            normalize_field_sel(str(params["applycal_field"]))
                            if "applycal_field" in params and params["applycal_field"] is not None
                            else None
                        )
                        ib_spw = _group_spw_sel(grp)
                        if ms_c_self and ms_c_self in prods_c:
                            consumed = any(
                                _has_consumer_between(
                                    kept_corrected_consumers_by_ms.get(ms_c_self, []),
                                    idx,
                                    next_kept_solve_for_prod.get(p_c, idx),
                                    ib_field,
                                    ib_spw,
                                )
                                for p_c in prods_c
                                if p_c != ms_c_self
                            )
                    if not consumed:
                        continue
                if stg in _ORPHANABLE_CALTABLE_STAGES or is_casa_task_solve:
                    ct_prods = [p_c for p_c in prods_c if not _is_ms_path(p_c)]
                    if (
                        ct_prods
                        and all(
                            not _ct_has_kept_consumer(
                                p_c, idx, next_kept_solve_for_prod.get(p_c, len(groups))
                            )
                            for p_c in ct_prods
                        )
                        and any(
                            _ct_has_dropped_consumer(
                                p_c, idx, next_kept_solve_for_prod.get(p_c, len(groups))
                            )
                            for p_c in ct_prods
                        )
                    ):
                        for in_ct in group_input_cts[idx]:
                            dropped_caltable_consumers_by_ct.setdefault(in_ct, []).append(idx)
                        continue
                if stg == "priorcals":
                    pc_ms = _group_ms_targets(grp, wd)
                    ms_c_pc = _canon_path(str(params.get("ms_path", "")), wd)
                    if ms_c_pc:
                        pc_ms.add(ms_c_pc)
                    kept_priorcals_ms.update(pc_ms)
                kept_products_by_stage.setdefault(stg, set()).update(prods_c)
                for p_c in prods_c:
                    if not _is_ms_path(p_c):
                        next_kept_solve_for_prod[p_c] = idx

        # (e) flag_caltable: drop flags before a re-solve unless that earlier solve was
        #     itself consumed before the re-solve; drop flags on orphaned rolled-back solves;
        #     deduplicate repeated auto-flags after a solve.
        elif stg == "flag_caltable":
            ct_c = prods_c[0] if prods_c else _canon_path(str(params.get("caltable_path", "")), wd)
            if ct_c:
                next_s = next_kept_solve_for_prod.get(ct_c, -1)
                if next_s > idx and not _ct_consumed_before_resolve(
                    ct_c, idx, next_s, allow_self_apply=False
                ):
                    continue
                first_s = first_orphanable_solve_idx.get(ct_c, -1)
                resolve_hi = next_kept_solve_for_prod.get(ct_c, len(groups))
                if (
                    0 <= first_s < idx
                    and not _ct_has_kept_consumer(ct_c, idx, resolve_hi)
                    and _ct_has_dropped_consumer(ct_c, idx, resolve_hi)
                ):
                    continue
                mode_val = str(meas.get("mode") or params.get("mode") or "auto").lower()
                if mode_val != "manual":
                    if ct_c in kept_auto_flag_caltables:
                        continue
                    kept_auto_flag_caltables.add(ct_c)

        # (f) setjy / setjy_polcal: deduplicate repeated model writes only when a later
        #     kept write covers the same SpWs and no MODEL_DATA consumer ran in between.
        elif stg in _MODEL_STAGES:
            ms_c = prods_c[0] if prods_c else _canon_path(str(params.get("ms_path", "")), wd)
            mkey: tuple[str, str, str] | None = None
            if stg == "setjy_polcal" and ("field" in params or "field" in meas):
                raw_f = params["field"] if "field" in params else meas["field"]
                mkey = ("setjy_polcal", ms_c, normalize_field_sel(str(raw_f)))
            elif stg == "setjy" and params:
                raw_ex = params.get("exclude_fields")
                if raw_ex is None:
                    ex_str = ""
                elif isinstance(raw_ex, (list, tuple)):
                    ex_str = ",".join(str(x) for x in raw_ex if x is not None and str(x).strip())
                else:
                    ex_str = str(raw_ex)
                mkey = ("setjy", ms_c, normalize_field_sel(ex_str))
            if ms_c and mkey is not None:
                setjy_spw = _group_spw_sel(grp)
                if any(
                    later_m > idx
                    and _spw_covers_safe(later_spw, setjy_spw)
                    and not _has_idx_between(kept_model_consumers_by_ms.get(ms_c, []), idx, later_m)
                    for later_m, later_spw in kept_setjy_at.get(mkey, ())
                ):
                    continue
                kept_setjy_at.setdefault(mkey, []).append((idx, setjy_spw))
            if ms_c:
                kept_model_write_by_ms[ms_c] = idx

        # (g) applycal: drop when (i) calonly has no kept overlapping CORRECTED_DATA reader
        #     before the next overwriting applycal covering both field and SpWs, (ii) rolled
        #     back by a later applycal flagmanager restore with no intervening kept reader,
        #     (iii) any input caltable was re-solved later with no kept overlapping
        #     CORRECTED_DATA consumer in between, or (iv) a later kept applycal covered both
        #     field and SpWs with no intervening kept MS activity or newly solved caltables.
        elif stg == "applycal":
            ms_c = prods_c[0] if prods_c else _canon_path(str(params.get("ms_path", "")), wd)
            ap_mode = (
                str(meas.get("applymode") or params.get("applymode") or "calflag").strip().lower()
            )
            raw_field = params.get("field") if "field" in params else meas.get("field")
            norm_field = normalize_field_sel(str(raw_field)) if raw_field is not None else None
            norm_spw = _group_spw_sel(grp)
            has_later_overlapping_kept_apply = bool(ms_c) and any(
                a_idx > idx
                and _field_sels_may_overlap(lf, norm_field)
                and _spw_may_overlap_safe(lspw, norm_spw)
                for a_idx, lf, lspw in kept_applycals_by_ms.get(ms_c, ())
            )

            if ap_mode == "calonly":
                calonly_hi = (
                    min(
                        (
                            a_idx
                            for a_idx, lf, lspw in kept_applycals_by_ms.get(ms_c, ())
                            if a_idx > idx
                            and _field_sel_covers(lf, norm_field)
                            and _spw_covers_safe(lspw, norm_spw)
                        ),
                        default=len(groups),
                    )
                    if ms_c
                    else len(groups)
                )
                if not ms_c or not _has_consumer_between(
                    kept_corrected_readers_by_ms.get(ms_c, []),
                    idx,
                    calonly_hi,
                    norm_field,
                    norm_spw,
                ):
                    continue
            rb_idx = rolled_back_apply_by_ms.get(ms_c, -1) if ms_c else -1
            if rb_idx > idx and not _has_consumer_between(
                kept_corrected_readers_by_ms.get(ms_c, []),
                idx,
                rb_idx,
                norm_field,
                norm_spw,
            ):
                _record_dropped_apply_inputs(idx, ap_mode, has_later_overlapping_kept_apply)
                continue
            raw_gts = params.get("gaintable")
            gts = (
                raw_gts
                if isinstance(raw_gts, (list, tuple))
                else ([raw_gts] if isinstance(raw_gts, str) and raw_gts else [])
            )
            cur_gts_c: set[str] = set()
            if ms_c and gts:
                stale_table = False
                for gt in gts:
                    if not isinstance(gt, str) or not gt:
                        continue
                    gt_c = _canon_path(gt, wd)
                    if gt_c:
                        cur_gts_c.add(gt_c)
                    next_s = next_kept_solve_for_prod.get(gt_c, -1)
                    if next_s > idx and not _has_consumer_between(
                        kept_corrected_consumers_by_ms.get(ms_c, []),
                        idx,
                        next_s,
                        norm_field,
                        norm_spw,
                    ):
                        stale_table = True
                        break
                if stale_table:
                    _record_dropped_apply_inputs(idx, ap_mode, has_later_overlapping_kept_apply)
                    continue

            cur_pol_types = tuple(str(x) for x in (meas.get("pol_types") or ()))
            if ms_c and norm_field is not None:
                superseded = False
                for (
                    later_a,
                    later_field,
                    later_spw,
                    later_gts_c,
                    later_pol_types,
                    later_mode,
                ) in kept_applycal_by_ms.get(ms_c, ()):
                    if not (
                        later_a > idx
                        and _field_sel_covers(later_field, norm_field)
                        and _spw_covers_safe(later_spw, norm_spw)
                        and (later_mode != "calonly" or ap_mode == "calonly")
                    ):
                        continue
                    has_intervening = (
                        _has_idx_between(kept_ms_activity_by_ms.get(ms_c, []), idx, later_a)
                        or any(
                            idx < next_kept_solve_for_prod.get(l_gt, -1) < later_a
                            for l_gt in later_gts_c
                        )
                        or (not cur_gts_c and not later_gts_c and cur_pol_types != later_pol_types)
                    )
                    if not has_intervening:
                        superseded = True
                        break
                if superseded:
                    _record_dropped_apply_inputs(idx, ap_mode, has_later_overlapping_kept_apply)
                    continue
                kept_applycal_by_ms.setdefault(ms_c, []).append(
                    (idx, norm_field, norm_spw, cur_gts_c, cur_pol_types, ap_mode)
                )

        # Group is kept: update state for earlier indices.
        kept_groups_rev.append((idx, grp))

        if stg == "applycal":
            ms_c_ap = prods_c[0] if prods_c else _canon_path(str(params.get("ms_path", "")), wd)
            if ms_c_ap:
                kept_applycals_by_ms.setdefault(ms_c_ap, []).append((idx, norm_field, norm_spw))
                for gt_c in cur_gts_c:
                    kept_applied_ms_for_ct.setdefault(gt_c, []).append(
                        (idx, ms_c_ap, norm_field, norm_spw)
                    )
        elif stg == "initial_bandpass" and len(prods_c) >= 2:
            ms_c_ib = _canon_path(str(params.get("ms_path", "")), wd) or (
                prods_c[-1] if _is_ms_path(prods_c[-1]) else ""
            )
            ib_field_k = (
                normalize_field_sel(str(params["applycal_field"]))
                if "applycal_field" in params and params["applycal_field"] is not None
                else None
            )
            ib_spw_k = _group_spw_sel(grp)
            if ms_c_ib:
                for ct_c in prods_c:
                    if ct_c != ms_c_ib:
                        kept_applied_ms_for_ct.setdefault(ct_c, []).append(
                            (idx, ms_c_ib, ib_field_k, ib_spw_k)
                        )

        if stg not in ("flag_caltable", "applycal"):
            for in_ct in group_input_cts[idx]:
                kept_caltable_consumers_by_ct.setdefault(in_ct, []).append(idx)

        # When a kept solve of ct_c is crossed going backwards, an earlier kept solve
        # has its own auto-flag slot separate from the later solve's auto-flag.
        if stg in _PRODUCT_SOLVE_STAGES or is_casa_task_solve:
            for p_c in prods_c:
                kept_auto_flag_caltables.discard(p_c)

        is_corr_cons = _is_corrected_consumer(stg, params, meas)
        is_corr_reader = is_corr_cons or (
            stg == "tclean" and str(params.get("datacolumn", "corrected")).lower() != "data"
        )
        is_mod_cons = _is_model_consumer(stg, params, meas)
        grp_field = _group_field_sel(grp)
        grp_spw = _group_spw_sel(grp)
        skip_ms_act = _is_skipped_initial_rflag(stg, params, meas)
        for m_c in ms_targets:
            if stg != "applycal" and not skip_ms_act:
                kept_ms_activity_by_ms.setdefault(m_c, []).append(idx)
            if is_corr_cons:
                kept_corrected_consumers_by_ms.setdefault(m_c, []).append((idx, grp_field, grp_spw))
            if is_corr_reader:
                kept_corrected_readers_by_ms.setdefault(m_c, []).append((idx, grp_field, grp_spw))
            if is_mod_cons:
                kept_model_consumers_by_ms.setdefault(m_c, []).append(idx)

    # Forward pass: collapse later applycal groups that are exact no-op duplicates of an
    # earlier kept applycal (for example after a pruned selfcal rollback separated only by
    # tclean(savemodel='modelcolumn')).
    kept_groups: list[list[dict]] = []
    active_applycal_by_ms: dict[str, list[tuple[str | None, str | None, tuple, set[str]]]] = {}
    for idx, grp in reversed(kept_groups_rev):
        stg = str(grp[0].get("stage", ""))
        params = grp[-1].get("params") if isinstance(grp[-1].get("params"), dict) else {}
        meas = grp[-1].get("measurement") if isinstance(grp[-1].get("measurement"), dict) else {}
        prods_c = group_prods_canon[idx]

        if stg == "applycal":
            sig = _applycal_canonical_sig(grp, prods_c, wd)
            if sig is not None:
                ms_c_f, norm_f, norm_spw_f, sig_gts = sig[0], sig[1], sig[2], sig[3]
            else:
                ms_c_f = prods_c[0] if prods_c else _canon_path(str(params.get("ms_path", "")), wd)
                norm_f = _group_field_sel(grp)
                norm_spw_f = _group_spw_sel(grp)
                sig_gts = ()
            if (
                sig is not None
                and ms_c_f
                and any(esig == sig for _, _, esig, _ in active_applycal_by_ms.get(ms_c_f, ()))
            ):
                continue
            kept_groups.append(grp)
            if ms_c_f:
                surviving = [
                    item
                    for item in active_applycal_by_ms.get(ms_c_f, ())
                    if not (
                        _field_sels_may_overlap(item[0], norm_f)
                        and _spw_may_overlap_safe(item[1], norm_spw_f)
                    )
                ]
                if sig is not None:
                    surviving.append((norm_f, norm_spw_f, sig, set(sig_gts)))
                if surviving:
                    active_applycal_by_ms[ms_c_f] = surviving
                else:
                    active_applycal_by_ms.pop(ms_c_f, None)
            continue

        kept_groups.append(grp)

        # Invalidate active applycals on ANY MS if this step modified/recreated an input caltable.
        modified_paths: set[str] = set(prods_c)
        if stg == "flag_caltable":
            ct_p = _canon_path(str(params.get("caltable_path", "")), wd)
            if ct_p:
                modified_paths.add(ct_p)
        elif stg == "ms_casa_tool" or stg.startswith("ms_casa_tool:"):
            ext_in, tool_created = _casa_tool_inputs_and_outputs(params, wd)
            modified_paths.update(tool_created)
            if params.get("allow_write") is not False:
                modified_paths.update(ext_in)
            wpaths = meas.get("written_paths")
            if isinstance(wpaths, (list, tuple)):
                for wp in wpaths:
                    if isinstance(wp, str) and wp:
                        modified_paths.add(_canon_path(wp, wd))
        mip = meas.get("modifies_in_place")
        if isinstance(mip, (list, tuple)):
            for item in mip:
                if isinstance(item, str) and item:
                    modified_paths.add(_canon_path(item, wd))
        modified_paths.discard("")
        if modified_paths:
            for ms_k in list(active_applycal_by_ms):
                remaining = [
                    item
                    for item in active_applycal_by_ms[ms_k]
                    if item[3].isdisjoint(modified_paths)
                ]
                if remaining:
                    active_applycal_by_ms[ms_k] = remaining
                else:
                    active_applycal_by_ms.pop(ms_k, None)

        if stg not in _APPLYCAL_STATE_PRESERVING_STAGES and not _is_skipped_initial_rflag(
            stg, params, meas
        ):
            for m_c in _group_ms_targets(grp, wd):
                active_applycal_by_ms.pop(m_c, None)

    # Track latest sha256 and kept-group count per script_path so shared/overwritten
    # script files fall back to run(**params, execute=True) across all sharing groups.
    latest_sha_for_script: dict[str, str | None] = {}
    sp_counts: dict[str, int] = {}
    for grp in kept_groups:
        sp = grp[-1].get("script_path")
        if isinstance(sp, str) and sp:
            latest_sha_for_script[sp] = grp[-1].get("script_sha256")
            sp_counts[sp] = sp_counts.get(sp, 0) + 1

    derived: list[dict] = []
    for grp in kept_groups:
        head = grp[0]
        tail = grp[-1]
        stage = str(head.get("stage", ""))
        tool = str(head.get("tool") or _stage_to_tool(stage))
        supports_exec = _run_supports_execute(tool)
        params = dict(tail.get("params") or {})
        if tool in _RUN_REGISTRY and not supports_exec:
            params.pop("execute", None)
        prods = [str(g.get("product")) for g in grp if g.get("product")]
        outputs: dict = {"product": prods[0]} if len(prods) == 1 else {"products": prods}
        for g in grp:
            meas = g.get("measurement")
            if isinstance(meas, dict):
                outputs.update(meas)

        sp = tail.get("script_path")
        sha = tail.get("script_sha256")
        script_fields: dict = {}
        if isinstance(sp, str) and sp:
            p_obj = Path(sp)
            disk_sha = _sha256(p_obj) if p_obj.is_file() else None
            overwritten_later = (
                sha is not None and latest_sha_for_script.get(sp) not in (None, sha)
            ) or (sha is not None and disk_sha is not None and disk_sha != sha)
            if (sp_counts.get(sp, 0) > 1 or overwritten_later) and params:
                if supports_exec:
                    params = {**params, "execute": True}
            else:
                script_fields["script_path"] = sp
                script_fields["script_sha256"] = sha or disk_sha
        elif not params:
            candidate = wd / f"{stage}.py"
            if candidate.is_file():
                resolved = str(candidate.resolve())
                script_fields["script_path"] = resolved
                script_fields["script_sha256"] = _sha256(candidate)
        elif supports_exec and "execute" not in params:
            params = {**params, "execute": True}

        label = Path(prods[0]).name if prods else stage
        rec: dict = {
            "step": 0,
            "ts": str(tail.get("at") or ""),
            "tool": tool,
            "params": params,
            "outputs": outputs,
            "rationale": f"{stage} -> {label}",
            "skill_rule": "",
            "status": "ok",
            **script_fields,
        }
        derived.append(rec)

    # 3. Merge manual reduction_log.jsonl records without duplicating matching steps.
    for m in manual_records:
        m_sp = m.get("script_path")
        matched = None
        for d in derived:
            if m_sp and d.get("script_path") == m_sp:
                matched = d
                break
            if (
                not m_sp
                and not d.get("script_path")
                and m.get("tool") == d.get("tool")
                and (not d.get("params") or m.get("params") == d.get("params"))
            ):
                matched = d
                break
        if matched is not None:
            if m.get("rationale"):
                matched["rationale"] = m["rationale"]
            if m.get("skill_rule"):
                matched["skill_rule"] = m["skill_rule"]
            if m.get("params") and not matched.get("params"):
                m_params = dict(m["params"])
                m_tool = str(matched.get("tool") or "")
                if m_tool in _RUN_REGISTRY and not _run_supports_execute(m_tool):
                    m_params.pop("execute", None)
                matched["params"] = m_params
            if isinstance(m.get("outputs"), dict) and m["outputs"]:
                matched["outputs"] = {**matched.get("outputs", {}), **m["outputs"]}
        else:
            derived.append(dict(m))

    for idx, rec in enumerate(derived, start=1):
        rec["step"] = idx
    return derived


def _validate_append(tool: str, params: dict, script_path: str, workdir: str) -> dict:
    """Refuse an entry render could not replay; return the script fields to store."""
    from ms_inspect.exceptions import ComputationError

    if tool not in _APPENDABLE:
        raise ComputationError(
            f"tool {tool!r} is not a replayable step. Use the write tool's own name "
            f"({', '.join(sorted(_APPENDABLE))}), one entry per call; 'manual' for work "
            "off the tools. Record checks in the outputs of the step they verify.",
            ms_path=workdir,
        )
    execute = params.get("execute", False)
    if not isinstance(execute, bool):
        raise ComputationError(
            f"params.execute must be the literal true/false passed to the tool, got {execute!r}.",
            ms_path=workdir,
        )
    if not script_path:
        if tool in _SCRIPTLESS_TOOLS:
            return {}
        # manual has no run() to replay, so it always needs the script
        if tool not in _RUN_REGISTRY or not execute:
            raise ComputationError(
                f"script_path is required for {tool!r}"
                + ("" if tool not in _RUN_REGISTRY else " unless it ran with execute=true")
                + ": name the script that was actually run (generated, edited, or your own).",
                ms_path=workdir,
            )
        return {}
    path = Path(script_path)
    if not path.is_absolute():
        path = Path(workdir) / path
    if not path.is_file():
        raise ComputationError(f"script_path does not exist: {path}", ms_path=workdir)
    return {"script_path": str(path.resolve()), "script_sha256": _sha256(path)}


_RUN_SCRIPT_HELPER = [
    "import hashlib",
    "import subprocess",
    "import sys",
    "",
    "",
    "def _run_script(path, sha256):",
    "    with open(path, 'rb') as fh:",
    "        if hashlib.sha256(fh.read()).hexdigest() != sha256:",
    "            sys.exit(f'{path} changed since it was recorded; not replaying')",
    "    subprocess.run([sys.executable, path], check=True)",
    "",
]


def _replay_script(records: list[dict], keep_steps: list[int] | None = None) -> str:
    """
    Render an EXECUTABLE replay of the recorded working calls.

    Each recognised step becomes ``importlib.import_module(mod).run(**params)``.
    Faithful replay requires the appended params to be the literal working
    kwargs (absolute paths, full gaintable lists) — abbreviated/placeholder
    params will not run as-is.
    """
    lines = [
        "#!/usr/bin/env python",
        '"""',
        "Auto-generated by ms_reduction_log render — executable replay of the",
        "working path. Run inside the project environment (pixi run python ...).",
        "Review before running: paths and selections are dataset-specific.",
        '"""',
        "import importlib",
        *_RUN_SCRIPT_HELPER,
        "",
    ]
    for r in records:
        if keep_steps is not None and r.get("step") not in keep_steps:
            lines.append(f"# step {r.get('step')}: dropped (not in keep_steps) — {r.get('tool')}")
            lines.append("")
            continue
        tool = r.get("tool", "?")
        params = r.get("params", {})
        rationale = r.get("rationale")
        if rationale:
            lines.append(f"# step {r.get('step')}: {rationale}")
        mod = _RUN_REGISTRY.get(tool)
        if r.get("script_path"):
            lines.append(f"_run_script({r['script_path']!r}, {r.get('script_sha256')!r})  # {tool}")
        elif mod is None:
            lines.append(f"# MANUAL STEP — no run() mapping for {tool!r}:")
            lines.append(f"#   params = {params!r}")
        else:
            call_params = dict(params) if isinstance(params, dict) else {}
            if not _run_supports_execute(str(tool)):
                call_params.pop("execute", None)
            lines.append(f"importlib.import_module({mod!r}).run(")
            for k, v in call_params.items():
                lines.append(f"    {k}={v!r},")
            lines.append(")")
        lines.append("")
    return "\n".join(lines)


def run(
    action: str,
    workdir: str,
    tool: str = "",
    params: dict | None = None,
    outputs: dict | None = None,
    rationale: str = "",
    skill_rule: str = "",
    status: str = "ok",
    script_path: str = "",
    keep_steps: list[int] | None = None,
) -> dict:
    """
    Append to / render / list the reduction working-calls ledger.

    Args:
        action:     'append', 'render', or 'list'.
        workdir:    Directory holding (or to hold) reduction_log.jsonl.
        tool:       (append) name of the tool/call that worked, e.g. 'ms_gaincal'.
        params:     (append) exact parameters that worked.
        outputs:    (append) salient outputs worth recording (paths, key numbers).
        rationale:  (append) why this step was done.
        skill_rule: (append) skill file / threshold cited, e.g. '07 Step 3'.
        status:     (append) outcome tag; default 'ok'. Only shuttle working calls.
        script_path: (append) the script that was run; required unless the call
                    ran with execute=True. Its sha256 is stored for replay.
        keep_steps: (render) step numbers to replay; the rest are emitted as
                    'dropped' comments. None replays every step.

    Returns:
        Standard envelope. append → n_records; render → recipe + replay_script;
        list → compact step/tool/rationale summary.
    """
    wd = Path(workdir)
    if not wd.is_dir():
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(f"workdir does not exist: {workdir}", ms_path=workdir)

    path = _log_path(workdir)

    if action == "append":
        script = _validate_append(tool, params or {}, script_path, workdir)
        records = _read_records(path)
        record = {
            "step": len(records) + 1,
            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tool": tool,
            "params": params or {},
            "outputs": outputs or {},
            "rationale": rationale,
            "skill_rule": skill_rule,
            "status": status,
            **script,
        }
        with path.open("a") as fh:
            fh.write(json.dumps(record) + "\n")
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=workdir,
            data={
                "action": "append",
                "log_path": fmt_field(str(path)),
                "step_recorded": fmt_field(record["step"]),
                "n_records": fmt_field(len(records) + 1),
            },
            casa_calls=[f"append → {path}"],
        )

    records = load_effective_records(wd)

    if action == "list":
        summary = [
            {
                "step": r.get("step"),
                "tool": r.get("tool"),
                "rationale": r.get("rationale"),
                "skill_rule": r.get("skill_rule"),
            }
            for r in records
        ]
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=workdir,
            data={"action": "list", "n_records": fmt_field(len(records)), "steps": summary},
            casa_calls=[f"read → {path}"],
        )

    if action == "render":
        script = _replay_script(records, keep_steps)
        script_path = wd / "reduction_replay.py"
        write_script(script_path, script)
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=workdir,
            data={
                "action": "render",
                "n_records": fmt_field(len(records)),
                "recipe": fmt_field(records),
                "replay_script": fmt_field(str(script_path)),
                "dropped_steps": fmt_field(
                    [
                        r.get("step")
                        for r in records
                        if keep_steps is not None and r.get("step") not in keep_steps
                    ]
                ),
            },
            casa_calls=[f"read → {path}", f"write → {script_path}"],
        )

    from ms_inspect.exceptions import ComputationError

    raise ComputationError(
        f"Unknown action '{action}'; use 'append', 'render', or 'list'.",
        ms_path=workdir,
    )
