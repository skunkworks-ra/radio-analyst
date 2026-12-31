"""
gaincal.py — ms_gaincal

Solve for antenna-based gain calibration solutions. Covers four use cases
driven by gaintype and calmode:

  gaintype='K'           → delay solutions (one per antenna per SPW)
  gaintype='KCROSS'      → cross-hand delay (omit smodel when the angle calibrator has
                           a polarized MODEL_DATA from ms_setjy_polcal; 09 Step 2)
  gaintype='G', calmode='p'  → phase-only gains (initial phase for bandpass)
  gaintype='G', calmode='ap' → amplitude+phase gains (final gain calibration)

When execute=False (default), writes a self-contained script to
workdir/<caltable_stem>.py and returns immediately. The user runs it
externally; the caltable is then available for subsequent solve steps.
"""

from __future__ import annotations

import os
import textwrap
from pathlib import Path

from ms_inspect.util.casa_context import describe_numeric_fields, validate_ms_path
from ms_inspect.util.formatting import field as fmt_field
from ms_inspect.util.formatting import normalize_field_sel, normalize_spw_sel, response_envelope
from ms_inspect.util.logs import write_script
from ms_inspect.util.stage_log import record_stage
from ms_modify import debug_mode
from ms_modify.exceptions import GaincalFailedError
from ms_modify.pathguard import SAFE_RM_TABLE_SNIPPET as _SAFE_RM_TABLE_SNIPPET

TOOL_NAME = "ms_gaincal"
#: CASA tasks this tool calls; the valid debug_params keys (debug_mode.py).
DEBUG_TASKS = ("gaincal",)

_rm_ns: dict = {"os": os}
exec(_SAFE_RM_TABLE_SNIPPET, _rm_ns)  # noqa: S102 - our own snippet from pathguard
_safe_rm_table = _rm_ns["_safe_rm_table"]

_CALTABLE_NROWS_SNIPPET = '''\
def _caltable_nrows(path):
    """Row count of a caltable (0 if absent while casatools is available), else None."""
    try:
        from casatools import table as _table
    except Exception:
        return None
    if not os.path.exists(path):
        return 0
    tb = _table()
    opened = False
    try:
        opened = bool(tb.open(path, nomodify=True))
        if not opened:
            return None
        return int(tb.nrows())
    except Exception:
        return None
    finally:
        if opened:
            try:
                tb.close()
            except Exception:
                pass
'''


def _caltable_nrows(path: str) -> int | None:
    """Row count of a caltable (0 if absent while casatools is available), else None."""
    try:
        from ms_inspect.util.casa_context import _require_casatools, open_table

        _require_casatools()
    except Exception:
        return None
    if not os.path.exists(path):
        return 0
    try:
        with open_table(path) as tb:
            return int(tb.nrows())
    except Exception:
        return None


def _combine_has_field(combine: str) -> bool:
    """True when CASA combine selection includes the 'field' axis."""
    return "field" in {c.strip().lower() for c in (combine or "").split(",") if c.strip()}


def _escape_docstring_token(text: str) -> str:
    """Escape characters that could break or trigger warnings inside a triple-quoted docstring."""
    return (
        text.replace("\\", "\\\\")
        .replace('"""', '\\"\\"\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )


def _script_path(workdir: Path, caltable: str) -> Path:
    stem = Path(caltable).name.replace(".", "_")
    return workdir / f"gaincal_{stem}.py"


def _solves(
    field: str,
    uvrange: str,
    by_field: dict[str, str],
    ms_path: str = "",
) -> list[tuple[str, str]]:
    """The (field, uvrange) solves for one caltable: one per distinct UV range."""
    from ms_inspect.exceptions import ComputationError

    uv = (uvrange or "").strip()
    raw = {k.strip(): (v or "").strip() for k, v in (by_field or {}).items()}
    if not raw:
        return [(field, uv)]
    names = [n.strip() for n in field.split(",") if n.strip()]
    unknown = sorted(set(raw) - set(names))
    if unknown:
        raise ComputationError(
            f"uvrange_by_field names {unknown} are not in field={field!r}.",
            ms_path=ms_path,
        )
    cleaned = {k: v for k, v in raw.items() if v}
    if not cleaned:
        return [(field, uv)]
    if uv:
        raise ComputationError(
            "Pass uvrange or uvrange_by_field, not both: uvrange limits every field in the solve.",
            ms_path=ms_path,
        )
    groups: dict[str, list[str]] = {}
    for name in names:
        groups.setdefault(cleaned.get(name, ""), []).append(name)
    return [(",".join(groups[u]), u) for u in sorted(groups)]


def _build_script(
    ms_str: str,
    caltable: str,
    workdir: str,
    field: str,
    spw: str,
    gaintype: str,
    calmode: str,
    solint: str,
    combine: str,
    refant: str,
    minsnr: float,
    minblperant: int,
    solnorm: bool,
    gaintable: list[str],
    interp: list[str],
    parang: bool,
    smodel: list[float] | None = None,
    spwmap: list[list[int]] | None = None,
    gainfield: list[str] | None = None,
    uvrange: str = "",
    solves: list[tuple[str, str]] | None = None,
) -> str:
    from ms_inspect.util.stage_log import RECORD_STAGE_SNIPPET as record
    from ms_modify.pathguard import SAFE_RM_TABLE_SNIPPET as safe_rm

    uvrange = (uvrange or "").strip()
    norm_solves = [(f, (u or "").strip()) for f, u in solves] if solves is not None else None
    smodel_line = f"    smodel={smodel!r},\n" if smodel is not None else ""
    spwmap_line = f"    spwmap={spwmap!r},\n" if spwmap is not None else ""
    gainfield_line = f"    gainfield={gainfield!r},\n" if gainfield is not None else ""
    uvrange_line = f"    uvrange={uvrange!r},\n" if uvrange else ""
    field_arg, loop, append_line, indent = repr(field), "", "", ""
    nrows_helper, pre_call, post_call = "", "", ""
    if norm_solves and len(norm_solves) > 1:
        # One table, one solve per UV range: the first creates it, the rest append.
        n_groups = len(norm_solves)
        nrows_helper = f"\n{_CALTABLE_NROWS_SNIPPET}"
        loop = f"for _n, (_field, _uvrange) in enumerate({norm_solves!r}):\n"
        field_arg, uvrange_line = "_field", "    uvrange=_uvrange,\n"
        append_line, indent = "    append=_n > 0,\n", "    "
        pre_call = f"    _rows_before = _caltable_nrows({caltable!r})\n"
        post_call = (
            f"    _rows_after = _caltable_nrows({caltable!r})\n"
            "    if _rows_before is not None and _rows_after is not None and _rows_after <= _rows_before:\n"
            "        print(\n"
            f'            f"WARNING: gaincal solve group {{_n + 1}}/{n_groups} "\n'
            '            f"(field={_field!r}, uvrange={_uvrange!r}) added 0 rows to",\n'
            f"            {caltable!r},\n"
            '            f"(table rows: {_rows_before} -> {_rows_after}).",\n'
            "        )\n"
        )
    call = f"""\
gaincal(
    vis={ms_str!r},
    caltable={caltable!r},
    field={field_arg},
    spw={spw!r},
{uvrange_line}    gaintype={gaintype!r},
    calmode={calmode!r},
    solint={solint!r},
    combine={combine!r},
    refant={refant!r},
    minsnr={minsnr},
    minblperant={minblperant},
    solnorm={solnorm},
{smodel_line}    gaintable={gaintable!r},
{gainfield_line}    interp={interp!r},
{spwmap_line}{append_line}    parang={parang},
)
"""
    call = loop + pre_call + textwrap.indent(call, indent) + post_call
    doc_script_name = _escape_docstring_token(f"gaincal_{Path(caltable).name.replace('.', '_')}.py")
    return f"""\
#!/usr/bin/env python
\"\"\"
Auto-generated by ms_gaincal (ms_modify).
Run with: python {doc_script_name}
\"\"\"
import os
import shutil
from casatasks import gaincal

{safe_rm}
{record}{nrows_helper}
_safe_rm_table({caltable!r})
{call}_record_stage({workdir!r}, "gaincal", {caltable!r}, {{"gaintype": {gaintype!r}, "calmode": {calmode!r}}})
print("Done. Caltable written to:", {caltable!r})
"""


def run(
    ms_path: str,
    field: str,
    spw: str,
    caltable: str,
    workdir: str,
    gaintype: str = "G",
    calmode: str = "ap",
    solint: str = "inf",
    combine: str = "",
    refant: str = "",
    minsnr: float = 3.0,
    minblperant: int = 4,
    solnorm: bool = False,
    gaintable: list[str] | None = None,
    interp: list[str] | None = None,
    spwmap: list[list[int]] | None = None,
    parang: bool = True,
    smodel: list[float] | None = None,
    target_fields: str = "",
    execute: bool = False,
    gainfield: list[str] | None = None,
    uvrange: str = "",
    uvrange_by_field: dict[str, str] | None = None,
    debug: bool = False,
    debug_params: dict | None = None,
) -> dict:
    """
    Solve for antenna gain calibration solutions.

    Args:
        ms_path:      Path to the Measurement Set.
        field:        CASA field selection (e.g. '3C147' or '3C147,J0555+3948').
        spw:          CASA SpW/channel selection (e.g. '0:5~58' or '').
        caltable:     Output caltable path (must be inside workdir).
        workdir:      Existing directory; script is written here.
        gaintype:     'G' for complex gains, 'K' for delays, 'KCROSS' for cross-hand delay.
        calmode:      'p' phase-only, 'a' amp-only, 'ap' amplitude+phase.
        solint:       Solution interval ('int', 'inf', or e.g. '60s').
        combine:      Data axes to combine ('scan', '' etc.).
        refant:       Reference antenna name.
        minsnr:       Minimum SNR for a valid solution (default 3.0).
        minblperant:  Minimum baselines per antenna (default 4).
        solnorm:      Normalise solutions to unit amplitude (default False).
        gaintable:    Prior caltables to apply on-the-fly.
        interp:       Interpolation mode per gaintable entry.
        spwmap:       Optional per-prior-table SPW map (list-of-lists aligned to
                      gaintable) to fan an spw-combined prior across all SPWs.
                      Default None → CASA identity. Only needed if a prior used
                      combine='spw' (a VLA multiband-delay choice).
        parang:       Apply parallactic angle correction (default True).
        smodel:       Scratch model [I, Q, U, V] for gaintype='KCROSS' (default None).
        target_fields: Optional CASA field selection for the science-target /
                      transfer fields, used only for the SpW-coverage guardrail.
                      Empty (default) infers them from intents; raises if it cannot.
        execute:      If False (default), write script and return.
                      If True, run gaincal in-process.
        gainfield:    Optional per-prior-table field selection (aligned to
                      gaintable): which field's solutions each prior applies,
                      e.g. ['', '', '<phase_cal>'] to take a multi-field gain
                      table's rows from the phase calibrator only. Default
                      None → CASA default, solutions from every field.
        uvrange:      Optional CASA uvrange (e.g. '<40klambda') limiting the
                      baselines used in the solve. Default '' -> all baselines.
                      Limits every field in the call.
        uvrange_by_field: Optional {field name: uvrange} for the fields that need
                      a limit, e.g. {'J0137+3309': '<40klambda'}. Fields not
                      listed are solved on all baselines. All solutions go into
                      the one caltable. Not together with uvrange.

    Returns:
        Standard response envelope with script_path always present.
        When execute=True, also includes caltable and n_solutions.
    """
    field = normalize_field_sel(field)
    spw = normalize_spw_sel(spw)
    uvrange = (uvrange or "").strip()
    p = validate_ms_path(ms_path)
    ms_str = str(p)
    casa_calls: list[str] = []
    warnings: list[str] = []
    warnings.extend(describe_numeric_fields(ms_path, field))

    from ms_inspect.util.spw_coverage import check_spw_coverage

    warnings.extend(
        check_spw_coverage(
            ms_str,
            field,
            spw,
            target_fields,
            require_cross_hands=((gaintype or "").strip().upper() == "KCROSS"),
        )
    )

    raw_by_field = uvrange_by_field or {}
    solves = _solves(field, uvrange, raw_by_field, ms_path=ms_path)
    clean_by_field = {
        k: v
        for k, v in {k.strip(): (v or "").strip() for k, v in raw_by_field.items()}.items()
        if v
    }

    if len(solves) > 1 and _combine_has_field(combine):
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(
            f"combine={combine!r} includes 'field', which cannot be combined with "
            "uvrange_by_field when fields resolve to multiple UV-range groups: "
            "looped gaincal(append=...) calls solve each group separately and "
            "silently defeat combine='field'.",
            ms_path=ms_path,
        )

    if gaintable is None:
        gaintable = []
    if interp is None:
        interp = [""] * len(gaintable)

    if spwmap is not None and len(spwmap) != len(gaintable):
        from ms_inspect.exceptions import ComputationError

        raise ComputationError(
            f"spwmap length ({len(spwmap)}) must match gaintable length ({len(gaintable)}). "
            "Pass a per-table list-of-lists, e.g. [[], [solved_spw] * n_spw_total].",
            ms_path=ms_path,
        )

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

    script = _script_path(workdir_path, caltable)
    _debug = debug_mode.validate(debug, debug_params, DEBUG_TASKS)
    if _debug:
        gaincal_dbg = _debug.get("gaincal", {})
        clash = sorted(set(gaincal_dbg) & {"field", "uvrange", "append"})
        if clash and len(solves) > 1:
            from ms_inspect.exceptions import ComputationError

            raise ComputationError(
                f"debug may not override gaincal parameter(s) {clash} with uvrange_by_field: "
                "each solve has its own.",
                ms_path=ms_path,
            )
        dbg_combine = gaincal_dbg.get("combine")
        if len(solves) > 1 and isinstance(dbg_combine, str) and _combine_has_field(dbg_combine):
            from ms_inspect.exceptions import ComputationError

            raise ComputationError(
                f"debug may not override gaincal combine={dbg_combine!r} (includes 'field') "
                "with multi-group uvrange_by_field: looped gaincal(append=...) calls "
                "silently defeat combine='field'.",
                ms_path=ms_path,
            )
        warnings.append(debug_mode.note(_debug))
    write_script(
        script,
        _build_script(
            ms_str=ms_str,
            caltable=caltable,
            workdir=str(workdir_path),
            field=solves[0][0],
            spw=spw,
            gaintype=gaintype,
            calmode=calmode,
            solint=solint,
            combine=combine,
            refant=refant,
            minsnr=minsnr,
            minblperant=minblperant,
            solnorm=solnorm,
            gaintable=gaintable,
            interp=interp,
            parang=parang,
            smodel=smodel,
            spwmap=spwmap,
            gainfield=gainfield,
            uvrange=solves[0][1],
            solves=solves,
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
                "gaintype": gaintype,
                "calmode": calmode,
                "solint": solint,
                "combine": combine,
                "refant": refant,
                "field": field,
                "spw": spw,
                "uvrange": uvrange,
                "uvrange_by_field": clean_by_field,
                "n_prior_tables": len(gaintable),
                "parang": parang,
            },
            warnings=warnings,
            casa_calls=casa_calls,
        )

    # execute=True
    try:
        from casatasks import gaincal  # type: ignore[import]

        gaincal = debug_mode.wrap("gaincal", gaincal, _debug)
    except ImportError:
        from ms_inspect.exceptions import CASANotAvailableError

        raise CASANotAvailableError(
            "casatasks is not installed or cannot be imported.",
            ms_path=ms_path,
        ) from None

    for n, (solve_field, solve_uv) in enumerate(solves):
        append_arg = f", append={n > 0}" if len(solves) > 1 else ""
        casa_calls.append(
            f"casatasks.gaincal(field={solve_field!r}, uvrange={solve_uv!r}, "
            f"gaintype={gaintype!r}, calmode={calmode!r}, solint={solint!r}, "
            f"refant={refant!r}{append_arg}) → {caltable}"
        )

    _safe_rm_table(caltable)

    kwargs = dict(
        vis=ms_str,
        caltable=caltable,
        spw=spw,
        gaintype=gaintype,
        calmode=calmode,
        solint=solint,
        combine=combine,
        refant=refant,
        minsnr=minsnr,
        minblperant=minblperant,
        solnorm=solnorm,
        gaintable=gaintable,
        interp=interp,
        parang=parang,
    )
    if smodel is not None:
        kwargs["smodel"] = smodel
    if spwmap is not None:
        kwargs["spwmap"] = spwmap
    if gainfield is not None:
        kwargs["gainfield"] = gainfield
    try:
        for n, (solve_field, solve_uv) in enumerate(solves):
            call_kwargs = dict(kwargs, field=solve_field)
            if len(solves) > 1:
                call_kwargs["uvrange"] = solve_uv
                call_kwargs["append"] = n > 0
                rows_before = _caltable_nrows(caltable)
            else:
                if solve_uv:
                    call_kwargs["uvrange"] = solve_uv
                rows_before = None
            gaincal(**call_kwargs)
            if len(solves) > 1:
                rows_after = _caltable_nrows(caltable)
                if rows_before is not None and rows_after is not None and rows_after <= rows_before:
                    warnings.append(
                        f"gaincal solve group {n + 1}/{len(solves)} "
                        f"(field={solve_field!r}, uvrange={solve_uv!r}) added 0 rows to "
                        f"{caltable!r} (table rows: {rows_before} -> {rows_after}). "
                        "Check uvrange, minblperant, minsnr, and flagging for these field(s)."
                    )
    except Exception as e:
        raise GaincalFailedError(
            f"gaincal raised an exception: {e}\n"
            f"Command: gaincal(vis={ms_str!r}, caltable={caltable!r}, "
            f"field={field!r}, gaintype={gaintype!r}, calmode={calmode!r})",
            ms_path=ms_path,
        ) from e

    # record_stage does the existence check and writes the stage-log line either
    # way; the domain error is re-raised over it so the caller keeps the
    # diagnostic message rather than a bare RuntimeError.
    try:
        record_stage(
            str(workdir_path),
            "gaincal",
            caltable,
            {"gaintype": gaintype, "calmode": calmode},
        )
    except RuntimeError as exc:
        raise GaincalFailedError(
            f"gaincal did not produce caltable at {caltable!r}. "
            "Possible causes: too few unflagged baselines, wrong field/spw selection, "
            f"or refant {refant!r} not present in the MS.",
            ms_path=ms_path,
        ) from exc

    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=ms_path,
        data={
            "script_path": fmt_field(str(script)),
            "caltable": fmt_field(caltable),
            "gaintype": gaintype,
            "calmode": calmode,
            "solint": solint,
            "combine": combine,
            "refant": refant,
            "field": field,
            "spw": spw,
            "uvrange": uvrange,
            "uvrange_by_field": clean_by_field,
            "n_prior_tables": len(gaintable),
            "parang": parang,
        },
        warnings=warnings,
        casa_calls=casa_calls,
    )
