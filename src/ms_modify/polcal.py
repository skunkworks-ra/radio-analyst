"""
polcal.py — ms_polcal

Solve for polarisation calibration solutions. Supports three poltype modes:

  poltype='Df'    → D-term leakage calibration (zero-pol source, Q=U=0, before Xf).
  poltype='Df+QU' → D-term leakage + apparent source Q,U (circular basis, polarized/unknown-pol source before Xf).
  poltype='Xf'    → Position angle calibration (circular basis; requires angle cal model set via setjy).

When execute=False (default), writes a self-contained script to
workdir/polcal_<caltable_stem>.py and returns immediately. The user runs it
externally; the caltable is then available for subsequent solve steps.
"""

from __future__ import annotations

import os
from numbers import Integral
from pathlib import Path

from ms_inspect.util.casa_context import (
    describe_numeric_fields,
    open_msmd,
    open_table,
    validate_ms_path,
)
from ms_inspect.util.formatting import field as fmt_field
from ms_inspect.util.formatting import normalize_field_sel, normalize_spw_sel, response_envelope
from ms_inspect.util.logs import write_script
from ms_inspect.util.selection import (
    format_spw_ranges,
    match_field_names,
    parse_spw_ids_unbounded,
    parse_spw_selection,
)
from ms_inspect.util.stage_log import record_stage
from ms_modify import debug_mode
from ms_modify.exceptions import PolcalFailedError
from ms_modify.pathguard import SAFE_RM_TABLE_SNIPPET as _SAFE_RM_TABLE_SNIPPET

TOOL_NAME = "ms_polcal"
#: CASA tasks this tool calls; the valid debug_params keys (debug_mode.py).
DEBUG_TASKS = ("polcal",)

_DATA_DESC_CHUNK_ROWS = 200_000

_rm_ns: dict = {"os": os}
exec(_SAFE_RM_TABLE_SNIPPET, _rm_ns)  # noqa: S102 - our own snippet from pathguard
_safe_rm_table = _rm_ns["_safe_rm_table"]


def _validate_whole_spw(ms_path: str, ms_str: str, spw: str) -> tuple[list[int] | None, int | None]:
    """Validate a whole-SpW selection against MS SPECTRAL_WINDOW when readable.

    Returns ``(selected_spws, n_spw)`` where ``selected_spws`` is ``None`` iff
    the selection covers all SpWs (``''``, ``'*'``, or any wildcard token such
    as ``'0,*'``), and a sorted ``list[int]`` iff it names an explicit finite
    subset. Rejects ``:chan`` specifications with a whole-SpW suggestion.
    """
    from ms_inspect.exceptions import ComputationError

    n_spw: int | None = None
    try:
        with open_table(ms_str + "/SPECTRAL_WINDOW") as tb:
            n_spw = int(tb.nrows())
    except Exception:
        n_spw = None

    if not spw:
        return None, n_spw

    try:
        if n_spw is not None:
            parsed = parse_spw_selection(
                spw,
                n_spw=n_spw,
                channels="reject",
                allow_wildcard=True,
                strict_bounds=True,
            )
            if any(tok.strip() == "*" for tok in spw.split(",")):
                return None, n_spw
            return parsed, n_spw
        ids = parse_spw_ids_unbounded(spw, channels="reject", allow_wildcard=True)
        return (None if ids is None else sorted(ids)), None
    except ValueError as exc:
        raise ComputationError(
            f"Invalid spw selection for {TOOL_NAME}: {exc}",
            ms_path=ms_path,
        ) from None


def _probe_active_spws(ms_str: str, field_sel: str = "") -> set[int] | None:
    """Return observed SpW IDs for ``field_sel`` (or all fields when empty/'*').

    Never widens a non-empty field selection to the whole MS and never reads
    MAIN DATA_DESC_ID unboundedly. Returns None when metadata is unavailable.
    """
    sel = normalize_field_sel(field_sel or "").strip()
    try:
        with open_msmd(ms_str) as msmd:
            names = [str(n) for n in msmd.fieldnames()]
            if not sel or sel == "*":
                fids: set[int] = set(range(len(names)))
            else:
                try:
                    fids = set(match_field_names(names, sel))
                except ValueError:
                    fids = set()
                    for raw_tok in sel.split(","):
                        tok = raw_tok.strip()
                        if not tok:
                            continue
                        if tok.isascii() and tok.isdigit():
                            fid = int(tok)
                            if 0 <= fid < len(names):
                                fids.add(fid)
                        else:
                            try:
                                fids.update(
                                    int(i)
                                    for i in msmd.fieldsforname(tok)
                                    if 0 <= int(i) < len(names)
                                )
                            except Exception:
                                continue
                    if not fids:
                        return None
            out: set[int] = set()
            for fid in sorted(fids):
                try:
                    out.update(int(s) for s in msmd.spwsforfield(fid))
                except Exception:
                    continue
            return out or None
    except Exception:
        pass

    if sel and sel != "*":
        return None

    try:
        import numpy as np

        with open_table(ms_str + "/DATA_DESCRIPTION") as dd_tb:
            dd_spw = [int(x) for x in dd_tb.getcol("SPECTRAL_WINDOW_ID")]
        if not dd_spw:
            return None
        valid_dds = set(range(len(dd_spw)))
        active_dds: set[int] = set()
        with open_table(ms_str) as main_tb:
            nrows = main_tb.nrows()
            if not isinstance(nrows, (int, np.integer)) or isinstance(nrows, bool) or nrows <= 0:
                return None
            total = int(nrows)
            for start in range(0, total, _DATA_DESC_CHUNK_ROWS):
                n = min(_DATA_DESC_CHUNK_ROWS, total - start)
                arr = np.asarray(main_tb.getcol("DATA_DESC_ID", startrow=start, nrow=n))
                if arr.ndim == 0 or arr.size == 0 or not np.issubdtype(arr.dtype, np.integer):
                    return None
                active_dds.update(int(x) for x in np.unique(arr) if 0 <= int(x) < len(dd_spw))
                if valid_dds <= active_dds:
                    break
        return {dd_spw[dd] for dd in active_dds} or None
    except Exception:
        return None


def _validate_and_check_spwmap(
    ms_path: str,
    ms_str: str,
    field: str,
    gaintable: list[str],
    spwmap: list[list[int]] | None,
    selected_spws: list[int] | None,
    n_spw: int | None,
) -> tuple[list[list[int]] | None, list[str]]:
    """Validate spwmap structure/types and emit pre-flight mapping warnings."""
    from ms_inspect.exceptions import ComputationError

    if spwmap is None:
        return None, []

    if len(spwmap) != len(gaintable):
        raise ComputationError(
            f"spwmap length ({len(spwmap)}) must match gaintable length ({len(gaintable)}). "
            "Pass a per-table list-of-lists, e.g. [[], [solved_spw] * n_spw_total].",
            ms_path=ms_path,
        )

    clean_spwmap: list[list[int]] = []
    for i, entry in enumerate(spwmap):
        if not isinstance(entry, list) or any(
            isinstance(x, bool) or not isinstance(x, Integral) or int(x) < 0 for x in entry
        ):
            raise ComputationError(
                f"spwmap[{i}] must be a list of non-negative integers; got {entry!r}.",
                ms_path=ms_path,
            )
        clean_spwmap.append([int(x) for x in entry])

    if not any(clean_spwmap):
        return clean_spwmap, []

    if selected_spws is not None:
        check_spws: list[int] | None = selected_spws
    else:
        active = _probe_active_spws(ms_str, field)
        if active:
            check_spws = sorted(active)
        elif n_spw is not None and n_spw > 0:
            check_spws = list(range(n_spw))
        else:
            check_spws = None

    warnings: list[str] = []
    for i, (gt, entry) in enumerate(zip(gaintable, clean_spwmap, strict=True)):
        if not entry:
            continue
        gt_name = Path(gt).name
        cal_spws: set[int] | None = None
        try:
            with open_table(gt) as tb:
                if "SPECTRAL_WINDOW_ID" in set(tb.colnames()):
                    cal_spws = (
                        {int(x) for x in tb.getcol("SPECTRAL_WINDOW_ID")}
                        if int(tb.nrows()) > 0
                        else set()
                    )
        except Exception:
            cal_spws = None

        if cal_spws == set():
            warnings.append(
                f"spwmap[{i}] ({gt_name}): caltable has 0 rows (no solved SpWs); "
                "applying it will fail or flag data."
            )

        n_total = (
            max(n_spw or 0, max(check_spws) + 1) if check_spws else max(n_spw or 0, len(entry))
        )
        solved_hint = (
            str(next(iter(cal_spws)))
            if (cal_spws and len(cal_spws) == 1 and -1 not in cal_spws)
            else "solved_spw"
        )

        if check_spws and len(entry) <= max(check_spws):
            unmapped = [s for s in check_spws if s >= len(entry)]
            id_missing = (
                [s for s in unmapped if s not in cal_spws]
                if (cal_spws and -1 not in cal_spws)
                else []
            )
            miss_note = (
                f" (identity fallback targets SpW(s) {format_spw_ranges(id_missing)} "
                f"absent from {gt_name} solved SpW(s) {sorted(cal_spws)})"
                if id_missing
                else ""
            )
            warnings.append(
                f"spwmap[{i}] for {gt_name} has length {len(entry)}, which does not cover "
                f"selected SpW(s) {format_spw_ranges(unmapped)} (max selected SpW "
                f"{max(check_spws)}); CASA falls back to identity mapping for indices >= "
                f"{len(entry)}{miss_note}. For an spw-combined table, pass "
                f"[{solved_hint}] * {n_total}."
            )

        if cal_spws and -1 not in cal_spws:
            mapped_targets = (
                {entry[s] for s in check_spws if s < len(entry)} if check_spws else set(entry)
            )
            missing = sorted(mapped_targets - cal_spws)
            if missing:
                warnings.append(
                    f"spwmap[{i}] for {gt_name} maps selected SpW(s) to target SpW(s) "
                    f"{format_spw_ranges(missing)}, which are absent from {gt_name} "
                    f"(solved SpWs: {sorted(cal_spws)}). For an spw-combined table, pass "
                    f"[{solved_hint}] * {n_total}."
                )

    return clean_spwmap, warnings


def _script_filename(caltable: str) -> str:
    stem = Path(caltable).name.replace(".", "_")
    return f"polcal_{stem}.py"


def _script_path(workdir: Path, caltable: str) -> Path:
    return workdir / _script_filename(caltable)


def _build_script(
    ms_str: str,
    caltable: str,
    workdir: str,
    field: str,
    poltype: str,
    solint: str,
    combine: str,
    refant: str,
    gaintable: list[str],
    interp: list[str],
    parang: bool,
    spwmap: list[list[int]] | None = None,
    gainfield: list[str] | None = None,
    spw: str = "",
) -> str:
    from ms_inspect.util.stage_log import RECORD_STAGE_SNIPPET as record
    from ms_modify.pathguard import SAFE_RM_TABLE_SNIPPET as safe_rm

    spwmap_line = f"    spwmap={spwmap!r},\n" if spwmap is not None else ""
    gainfield_line = f"    gainfield={gainfield!r},\n" if gainfield is not None else ""
    doc_script_name = (
        _script_filename(caltable)
        .replace("\\", "\\\\")
        .replace('"""', r"\"\"\"")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )
    return f"""\
#!/usr/bin/env python
\"\"\"
Auto-generated by ms_polcal (ms_modify).
Run with: python {doc_script_name}
\"\"\"
import os
import shutil
from casatasks import polcal

{safe_rm}
{record}
_safe_rm_table({caltable!r})
polcal(
    vis={ms_str!r},
    caltable={caltable!r},
    field={field!r},
    spw={spw!r},
    poltype={poltype!r},
    solint={solint!r},
    combine={combine!r},
    refant={refant!r},
    gaintable={gaintable!r},
{gainfield_line}    interp={interp!r},
{spwmap_line})
_record_stage({workdir!r}, "polcal", {caltable!r}, {{"poltype": {poltype!r}, "spw": {spw!r}}})
print("Done. Caltable written to:", {caltable!r})
"""


def run(
    ms_path: str,
    field: str,
    caltable: str,
    workdir: str,
    poltype: str,
    solint: str = "inf",
    combine: str = "scan",
    refant: str = "",
    gaintable: list[str] | None = None,
    interp: list[str] | None = None,
    spwmap: list[list[int]] | None = None,
    parang: bool = True,
    target_fields: str = "",
    execute: bool = False,
    gainfield: list[str] | None = None,
    spw: str = "",
    debug: bool = False,
    debug_params: dict | None = None,
) -> dict:
    """
    Solve for polarisation calibration solutions.

    Args:
        ms_path:      Path to the Measurement Set.
        field:        CASA field selection for calibrator.
        caltable:     Output caltable path.
        workdir:      Existing directory; script is written here.
        poltype:      'Df' (D-terms), 'Df+QU' (D-terms + source pol), or 'Xf' (position angle).
        solint:       Solution interval (default 'inf').
        combine:      Data axes to combine (default 'scan').
        refant:       Reference antenna name.
        gaintable:    Prior caltables to apply on-the-fly.
        interp:       Interpolation mode per gaintable entry.
        spwmap:       Optional per-prior-table SPW map (list-of-lists aligned to
                      gaintable), e.g. [[], [solved_spw] * n_spw_total] to fan an
                      spw-combined prior (a VLA multiband-delay Kcross) across all
                      SPWs. Default None → CASA identity. Only needed if a prior
                      used combine='spw'.
        target_fields: Optional CASA field selection for the science-target /
                      transfer fields, used only for the SpW-coverage guardrail.
                      Empty (default) infers them from intents; raises if it cannot.
        execute:      If False (default), write script and return.
                      If True, run polcal in-process.
        gainfield:    Optional per-prior-table field selection (aligned to
                      gaintable): which field's solutions each prior applies.
                      Default None → CASA default, solutions from every field.
        spw:          Optional whole-SpW CASA selection (e.g. '2~9'; no ':chan'
                      channel ranges; empty = all SpWs).

    Returns:
        Standard response envelope with script_path always present.
        When execute=True, also includes caltable path.
    """
    field = normalize_field_sel(field)
    spw = normalize_spw_sel(spw or "").strip()
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []
    warnings.extend(describe_numeric_fields(ms_path, field))

    selected_spws, n_spw = _validate_whole_spw(ms_path, ms_str, spw)

    # SpW-coverage guardrail: polcal solves on the pol calibrator and the table is
    # applied to the target/transfer fields; require full-Stokes cross-hands.
    from ms_inspect.util.spw_coverage import check_spw_coverage

    warnings.extend(check_spw_coverage(ms_str, field, spw, target_fields, require_cross_hands=True))

    if poltype not in ("Df", "Df+QU", "Xf"):
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(
            f"poltype must be 'Df', 'Df+QU', or 'Xf'; got {poltype!r}",
            ms_path=ms_path,
        )

    if gaintable is None:
        gaintable = []
    if interp is None:
        interp = [""] * len(gaintable)

    if gainfield is not None and len(gainfield) != len(gaintable):
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(
            f"gainfield length ({len(gainfield)}) must match gaintable length "
            f"({len(gaintable)}). Use '' for a table whose solutions apply from every field.",
            ms_path=ms_path,
        )

    workdir_path = Path(workdir)
    if not workdir_path.exists():
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(
            f"workdir does not exist: {workdir}",
            ms_path=ms_path,
        )

    from ms_modify.pathguard import validate_output_caltable

    validate_output_caltable(caltable, workdir, ms_str)

    for gt in gaintable:
        if not Path(gt).exists():
            from ms_inspect.exceptions import ComputationError

            raise ComputationError(
                f"Prior caltable not found: {gt}",
                ms_path=ms_path,
            )

    spwmap, spwmap_warnings = _validate_and_check_spwmap(
        ms_path, ms_str, field, gaintable, spwmap, selected_spws, n_spw
    )
    warnings.extend(spwmap_warnings)

    script = _script_path(workdir_path, caltable)
    _debug = debug_mode.validate(debug, debug_params, DEBUG_TASKS)
    if _debug:
        warnings.append(debug_mode.note(_debug))
    write_script(
        script,
        _build_script(
            ms_str=ms_str,
            caltable=caltable,
            workdir=str(workdir_path),
            field=field,
            poltype=poltype,
            solint=solint,
            combine=combine,
            refant=refant,
            gaintable=gaintable,
            interp=interp,
            parang=parang,
            spwmap=spwmap,
            gainfield=gainfield,
            spw=spw,
        ),
    )
    debug_mode.inject_file(script, _debug)
    casa_calls.append(f"write_script → {script}")

    if not execute:
        warnings.append(
            f"Script written to {script}. Run it externally, "
            "then verify the caltable exists before proceeding."
        )
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=ms_path,
            data={
                "script_path": fmt_field(str(script)),
                "caltable": fmt_field(None, flag="UNAVAILABLE", note="script not yet executed"),
                "poltype": poltype,
                "field": field,
                "spw": spw,
                "solint": solint,
                "combine": combine,
                "refant": refant,
                "n_prior_tables": len(gaintable),
                "parang": parang,
            },
            warnings=warnings,
            casa_calls=casa_calls,
        )

    # execute=True
    try:
        from casatasks import polcal  # type: ignore[import]

        polcal = debug_mode.wrap("polcal", polcal, _debug)
    except ImportError:
        from ms_inspect.exceptions import CASANotAvailableError

        raise CASANotAvailableError(
            "casatasks is not installed or cannot be imported.",
            ms_path=ms_path,
        ) from None

    casa_calls.append(
        f"casatasks.polcal(field={field!r}, spw={spw!r}, poltype={poltype!r}, "
        f"solint={solint!r}, refant={refant!r}) → {caltable}"
    )

    _safe_rm_table(caltable)

    try:
        # NOTE: casatasks.polcal does not accept a `parang` argument — it applies
        # the parallactic-angle correction internally per poltype. Passing parang
        # raises TypeError. The `parang` run() arg is retained for API symmetry
        # with gaincal/bandpass/applycal but is not forwarded here.
        polcal_kwargs: dict = dict(
            vis=ms_str,
            caltable=caltable,
            field=field,
            spw=spw,
            poltype=poltype,
            solint=solint,
            combine=combine,
            refant=refant,
            gaintable=gaintable,
            interp=interp,
        )
        if spwmap is not None:
            polcal_kwargs["spwmap"] = spwmap
        if gainfield is not None:
            polcal_kwargs["gainfield"] = gainfield
        polcal(**polcal_kwargs)
    except Exception as e:
        raise PolcalFailedError(
            f"polcal raised an exception: {e}\n"
            f"Command: polcal(vis={ms_str!r}, caltable={caltable!r}, "
            f"field={field!r}, spw={spw!r}, poltype={poltype!r})",
            ms_path=ms_path,
        ) from e

    # record_stage does the existence check and writes the stage-log line either
    # way; the domain error is re-raised over it so the caller keeps the
    # diagnostic message rather than a bare RuntimeError.
    try:
        record_stage(str(workdir_path), "polcal", caltable, {"poltype": poltype, "spw": spw})
    except RuntimeError as exc:
        raise PolcalFailedError(
            f"polcal did not produce caltable at {caltable!r}. "
            f"Possible causes: too few unflagged data, wrong field/spw selection "
            f"(field={field!r}, spw={spw!r}), insufficient parallactic angle coverage, "
            f"or refant {refant!r} not present in the MS.",
            ms_path=ms_path,
        ) from exc

    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data={
            "script_path": fmt_field(str(script)),
            "caltable": fmt_field(caltable),
            "poltype": poltype,
            "field": field,
            "spw": spw,
            "solint": solint,
            "combine": combine,
            "refant": refant,
            "n_prior_tables": len(gaintable),
            "parang": parang,
        },
        warnings=warnings,
        casa_calls=casa_calls,
    )
