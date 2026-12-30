"""
casa_task.py — ms_casa_task: run any CASA task that has no dedicated tool.

The parameter list comes from the CASA task schemas (task_spec.py), so
every task CASA ships is reachable without a hand-written wrapper. A task that
has a dedicated tool is refused here: that tool carries checks of its own (SpW
coverage, field-ID mapping, CORRECTED_DATA checks, ...), and its debug mode
passes extra CASA parameters.

The generic guard. The XML marks inputs that must exist (mustexist) but does
not mark outputs, so outputs are found by parameter name (OUTPUT_PARAMS, plus
`vis` where the XML does not require it to exist):
  - every param name is checked against the task's schema
  - an output must be inside workdir, must not be the input MS, and must not be
    an existing Measurement Set (pathguard.validate_output_caltable)
  - an existing output caltable is archived to ``.attemptN``; any other
    existing output is refused. An IN_OR_OUT name (vis, imagename, ...) that
    already exists (for a prefix, any ``<prefix>.*``) is an input worked on in
    place (fixvis, deconvolve); one that does not exist yet is an output. An
    import task's vis is always an output, so an existing one is refused.
  - concat into an existing concatvis is refused (it would append in place)
  - flagcmd / flagmanager change the MS flags in place: the script saves a flag
    version first (FLAG only; weights and data columns are not backed up)
  - tasks that write into an existing input are listed in ``modifies_in_place``
    (INFERRED: the XML does not say which inputs are written)
  - paths that are checked are written into the script as absolute paths
  - ``execute=False`` (default) writes a self-contained script into workdir;
    the script writes the task's return value to ``<script>.result.json``

Refused outright: rmtables (it deletes any table path it is given).

No gate on the science: the tool does not judge the task or its values.
"""

from __future__ import annotations

import glob
import json
import os
from pathlib import Path
from typing import Any

from ms_inspect.exceptions import ComputationError
from ms_inspect.util.formatting import field as fmt_field
from ms_inspect.util.formatting import response_envelope
from ms_inspect.util.logs import write_script
from ms_inspect.util.stage_log import record_stage
from ms_inspect.util.task_spec import task_spec

TOOL_NAME = "ms_casa_task"

#: Output-path parameter names across the casatasks XML (all 127 tasks checked).
#: An output is one of these that the XML does not mark mustexist="true".
OUTPUT_PARAMS = (
    "caltable",
    "fluxtable",
    "outputvis",
    "outvis",
    "concatvis",
    "testconcatvis",
    "outfile",
    "output",
    "output_cont",
    "linefile",
    "contfile",
    "fitsimage",
    "fitsfile",
    "imagename",
    "listfile",
    "logfile",
    "figfile",
    "plotfile",
    "savefig",
    "bltable",
    "bloutput",
    "rawdatafile",
    "newestimates",
    "rm",
    "rmerr",
    "pa0",
    "pa0err",
    "nturns",
    "chisq",
    "spxsol",
    "spxerr",
    "outsigma",
)
#: Per-task output parameter names whose names collide with non-output params in
#: other tasks (e.g. ft's input model/complist, statwt's center='mean',
#: getantposalma's UID asdm) or whose XML mistakenly sets mustexist=True.
TASK_EXTRA_OUTPUTS: dict[str, tuple[str, ...]] = {
    "appendantab": ("outvis",),
    "exportasdm": ("asdm",),
    "imfit": ("residual", "model", "complist", "summary"),
    "pccor": ("pccor_caltable", "ff_table"),
    "predictcomp": ("prefix",),
    "simalma": ("project",),
    "simanalyze": ("project",),
    "simobserve": ("project",),
    "specfit": (
        "model",
        "residual",
        "amp",
        "amperr",
        "center",
        "centererr",
        "fwhm",
        "fwhmerr",
        "integral",
        "integralerr",
    ),
    "splattotable": ("table",),
    "spxfit": ("model", "residual"),
}
#: Output names where XML mistakenly marks mustexist="true" on an output path.
_FORCED_OUTPUT_KEYS = frozenset({"outvis", "pccor_caltable", "ff_table"})
#: Output names that are also inputs in some tasks (sdbaseline applies an
#: existing bltable; deconvolve works on an existing image): one that exists
#: is an input, one that does not is an output. Import tasks are the
#: exception for vis: it is always their output.
IN_OR_OUT = ("vis", "imagename", "bltable", "rawdatafile")
#: Outputs that are caltables: archived aside on a re-run, like the wrappers do.
CALTABLE_OUTPUTS = ("caltable", "fluxtable", "pccor_caltable", "ff_table")
#: Input data paths, tried in order, for the resource lock and the MS checks.
INPUT_PARAMS = ("vis", "imagename", "infile", "caltable", "binnedvis", "inpimage")
#: Tasks that rewrite MS flags in place; the script saves a flag version first.
FLAG_WRITERS = ("flagcmd", "flagmanager")
#: Tasks that are read-only even when called with no output file parameters.
READ_ONLY_WITHOUT_OUTPUTS = frozenset(
    {
        "apparentsens",
        "asdmsummary",
        "calstat",
        "clearstat",
        "imfit",
        "imstat",
        "imval",
        "listcal",
        "listfits",
        "listhistory",
        "listobs",
        "listpartition",
        "listsdm",
        "listvis",
        "plotants",
        "plotbandpass",
        "plotprofilemap",
        "plotweather",
        "sdfit",
        "specfit",
        "specflux",
        "spxfit",
        "uvmodelfit",
        "visstat",
    }
)
#: Tasks that unconditionally mutate a primary input in place: task -> param name.
_ALWAYS_IN_PLACE_TARGET: dict[str, str] = {
    "clearcal": "vis",
    "deconvolve": "imagename",
    "delmod": "vis",
    "fixplanets": "vis",
    "ft": "vis",
    "initweights": "vis",
    "msuvbinflag": "binnedvis",
    "statwt": "vis",
    "uvcontsub_old": "vis",
    "uvsub": "vis",
    "widebandpbcor": "imagename",
}
#: Refused: no guard here can make them safe.
REFUSED = {"rmtables": "it deletes any table path it is given"}

#: CASA task -> the module of the dedicated tool that runs it. A task listed here
#: is refused. Tasks a tool only uses as one step (split in ms_apply_preflag,
#: gencal in ms_generate_priorcals) stay open: their other uses have no
#: dedicated tool.
DEDICATED = {
    "applycal": "ms_modify.applycal",
    "bandpass": "ms_modify.bandpass",
    "flagdata": "ms_modify.flag_data",
    "fluxscale": "ms_modify.fluxscale",
    "gaincal": "ms_modify.gaincal",
    "polcal": "ms_modify.polcal",
    "setjy": "ms_modify.setjy",
    "tclean": "ms_modify.tclean",
    "importasdm": "ms_create.import_asdm",
}


def wrapped_tasks() -> dict[str, str]:
    """CASA task -> name of the dedicated tool that runs it (that module's TOOL_NAME)."""
    import importlib

    return {t: importlib.import_module(m).TOOL_NAME for t, m in DEDICATED.items()}


def _abs(p: Any) -> str:
    return str(Path(str(p)).expanduser().resolve())


def _prefix_exists(p: str) -> bool:
    return Path(p).exists() or bool(glob.glob(glob.escape(p) + ".*"))


def _classify(task: str, params: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    """(outputs {param: abs path}, existing inputs [abs path]) for this call.

    Only single string values are paths here; a list value (immath imagename,
    concat vis) is left as given and its entries are reported as inputs.
    """
    spec = task_spec(task).params
    task_extra = TASK_EXTRA_OUTPUTS.get(task, ())
    outputs: dict[str, str] = {}
    inputs: list[str] = []
    for k, v in params.items():
        if k not in spec or not v:
            continue
        is_forced_out = k in task_extra and k in _FORCED_OUTPUT_KEYS
        is_out_name = k in OUTPUT_PARAMS or k in task_extra or k == "vis"
        if isinstance(v, (list, tuple)):
            is_pure_list_out = (
                is_out_name
                and not (spec[k].mustexist and not is_forced_out)
                and (k not in IN_OR_OUT or task == "sdsidebandsplit")
            )
            if is_pure_list_out:
                for idx, x in enumerate(v):
                    if isinstance(x, str) and x.strip():
                        outputs[f"{k}[{idx}]"] = _abs(x)
            elif k in INPUT_PARAMS:
                inputs += [_abs(x) for x in v if isinstance(x, str) and x]
            continue
        if not isinstance(v, str):
            continue
        if task == "pccor" and k == "ff_table" and v.strip().lower() == "none":
            continue
        if (spec[k].mustexist and not is_forced_out) or not is_out_name:
            if k in INPUT_PARAMS:
                inputs.append(_abs(v))
            continue
        importing = task.startswith("import") and k == "vis"
        if k in IN_OR_OUT and not importing and _prefix_exists(_abs(v)):
            # An existing MS or image is worked on in place (fixvis, deconvolve,
            # widebandpbcor); one that does not exist yet is what the task writes
            # (importuvfits, importfits).
            inputs.append(_abs(v))
            continue
        outputs[k] = _abs(v)
    return outputs, inputs


def _in_place_mutation_info(task: str, params: dict[str, Any]) -> tuple[str | None, bool]:
    """Return (mutated_param_key_or_None, is_read_only_without_outputs) for task+params."""
    if task in _ALWAYS_IN_PLACE_TARGET:
        return _ALWAYS_IN_PLACE_TARGET[task], False
    if task == "flagmanager":
        mode = str(params.get("mode") or "list").strip().lower()
        return (None, True) if mode == "list" else ("vis", False)
    if task == "flagcmd":
        action = str(params.get("action") or "apply").strip().lower()
        return (None, True) if action in ("list", "plot") else ("vis", False)
    if task == "imhead":
        mode = str(params.get("mode") or "summary").strip().lower()
        return (None, True) if mode in ("summary", "list", "get") else ("imagename", False)
    if task == "imhistory":
        mode = str(params.get("mode") or "list").strip().lower()
        return (None, True) if mode == "list" else ("imagename", False)
    if task == "vishead":
        mode = str(params.get("mode") or "summary").strip().lower()
        return (None, True) if mode in ("summary", "list", "get") else ("vis", False)
    if task == "makemask":
        mode = str(params.get("mode") or "list").strip().lower()
        if mode == "list":
            return None, True
        if mode in ("delete", "setdefaultmask") or not str(params.get("output") or "").strip():
            return "inpimage", False
        return None, False
    if task in ("fixvis", "hanningsmooth", "phaseshift"):
        if not str(params.get("outputvis") or "").strip():
            return "vis", False
        return None, False
    if task == "imbaseline":
        if bool(params.get("output_cont", False)) or not str(params.get("linefile") or "").strip():
            return "imagename", False
        return None, False
    if task == "sdbaseline":
        if bool(params.get("overwrite", False)) and not str(params.get("outfile") or "").strip():
            return "infile", False
        return None, False
    return None, task in READ_ONLY_WITHOUT_OUTPUTS


_EXTRA_LOCK_PARAMS = tuple(k for extra in TASK_EXTRA_OUTPUTS.values() for k in extra)
#: Parameters whose value names a path the call reads or writes, and so locks.
LOCK_PARAMS = tuple(
    dict.fromkeys(INPUT_PARAMS + OUTPUT_PARAMS + _EXTRA_LOCK_PARAMS + IN_OR_OUT + ("gaintable",))
)


def lock_paths(params: dict[str, Any], workdir: str) -> list[str]:
    """Every path the call reads or writes, absolute; the workdir if it names none.

    Inputs and outputs both: two calls that write the same caltable or image
    must not run at once, even when they read different data. A list value
    (concat's vis, a gaintable list) contributes every entry. run_tool removes
    duplicates and takes the locks in one fixed order.
    """
    paths: list[str] = []
    for k in LOCK_PARAMS:
        v = params.get(k)
        for x in v if isinstance(v, (list, tuple)) else [v]:
            if isinstance(x, str) and x:
                paths.append(os.path.abspath(os.path.expanduser(x)))
    return paths or [workdir]


_JSON_DEFAULT_SNIPPET = '''\
def _json_default(o):
    """numpy-aware JSON encoding for a CASA task's return value."""
    try:
        import numpy as _np
        if isinstance(o, _np.ndarray):
            return _json_safe(o.tolist())
        if isinstance(o, _np.generic):
            o = o.item()
            if not isinstance(o, complex):
                return o
    except ImportError:
        pass
    if isinstance(o, complex):
        return [o.real, o.imag]
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)


def _json_safe(o):
    if isinstance(o, complex):
        return [o.real, o.imag]
    if isinstance(o, dict):
        return {str(k): _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    return o
'''


def _build_script(
    task: str,
    params: dict[str, Any],
    workdir: str,
    caltables: list[str],
    product: str,
    result_path: str,
    flag_backup_vis: str,
    measurement: dict,
    *,
    should_record: bool = True,
) -> str:
    from ms_inspect.util.stage_log import RECORD_STAGE_SNIPPET as record
    from ms_modify.pathguard import (
        NEXT_FLAG_VERSION_SNIPPET as next_fv,
    )
    from ms_modify.pathguard import (
        SAFE_RM_TABLE_SNIPPET as safe_rm,
    )

    rm_lines = "".join(f"_safe_rm_table({p!r})\n" for p in caltables)
    backup = ""
    fv_def = ""
    if flag_backup_vis:
        fv_def = f"{next_fv}\n"
        backup = (
            "from casatasks import flagmanager as _flagmanager\n"
            f"_flag_ver = _next_flag_version({flag_backup_vis!r}, 'before_ms_casa_task_{task}')\n"
            f"_flagmanager(vis={flag_backup_vis!r}, mode='save', "
            "versionname=_flag_ver, "
            "comment='saved by ms_casa_task before a flag change')\n"
        )
    record_def = f"{record}\n" if should_record else ""
    record_block = (
        f"_product = {product!r}\n"
        "if not os.path.exists(_product):\n"
        "    _product = (sorted(glob.glob(glob.escape(_product) + '.*')) or [_product])[0]\n"
        f"_record_stage({workdir!r}, 'ms_casa_task:{task}', _product, {measurement!r})\n"
        if should_record
        else ""
    )
    return f"""\
#!/usr/bin/env python
\"\"\"
Auto-generated by ms_casa_task (ms_modify): casatasks.{task}.
\"\"\"
import glob
import json
import os
from casatasks import {task}

{safe_rm}
{fv_def}{record_def}{_JSON_DEFAULT_SNIPPET}
{rm_lines}{backup}PARAMS = {params!r}
_result = {task}(**PARAMS)
with open({result_path!r}, "w") as _fh:
    json.dump(_json_safe(_result), _fh, default=_json_default)
{record_block}print("Done:", {task!r}, "Return value in:", {result_path!r})
"""


def _normalize_ms_path(raw: Any) -> Path | None:
    """Return a resolved Path when ``raw`` names a .ms/.mms dataset, else None."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().rstrip("/\\")
    if not cleaned or Path(cleaned).suffix.lower() not in {".ms", ".mms"}:
        return None
    try:
        return Path(cleaned).expanduser().resolve()
    except Exception:
        return None


def _active_stage_log_ms_paths(workdir_path: Path) -> set[Path]:
    """Resolved MS paths from completed (exists=True) entries in stage_log.jsonl."""
    from ms_inspect.util.stage_log import read_stage_log

    paths: set[Path] = set()
    for entry in read_stage_log(workdir_path):
        if entry.get("exists") is not True:
            continue
        prod_path = _normalize_ms_path(entry.get("product"))
        if prod_path is not None:
            paths.add(prod_path)
        ep = entry.get("params")
        if isinstance(ep, dict):
            ms_path = _normalize_ms_path(ep.get("ms_path"))
            if ms_path is not None:
                paths.add(ms_path)
    return paths


def run(task: str, params: dict[str, Any], workdir: str, execute: bool = False) -> dict:
    """
    Run casatasks.<task>(**params), or write the script that does.

    Args:
        task:     CASA task name, e.g. 'statwt'.
        params:   Task parameters; names checked against the task schema.
        workdir:  Existing directory for the script, outputs and result file.
        execute:  If False (default), write the script and return.

    Returns:
        Envelope with script_path, outputs, modifies_in_place, params as run, and
        (execute=True) the path of the task's return value.
    """
    if task in REFUSED:
        raise ComputationError(f"ms_casa_task does not run {task!r}: {REFUSED[task]}.", ms_path="")
    wrapped = wrapped_tasks()
    if task in wrapped:
        raise ComputationError(
            f"ms_casa_task does not run {task!r}: {wrapped[task]} wraps it, with its own "
            "checks. Extra CASA parameters go through that tool's debug mode.",
            ms_path="",
        )
    try:
        spec = task_spec(task)
    except ValueError as e:
        raise ComputationError(str(e), ms_path="") from e
    unknown = sorted(set(params) - set(spec.params))
    if unknown:
        raise ComputationError(
            f"{task} has no parameter(s) {unknown} in the CASA task schemas.",
            ms_path="",
        )

    workdir_path = Path(workdir).expanduser().resolve()
    if not workdir_path.is_dir():
        raise ComputationError(f"workdir does not exist: {workdir_path}", ms_path="")

    outputs, inputs = _classify(task, params)
    data_in = inputs[0] if inputs else ""
    from ms_modify.pathguard import validate_output_caltable

    caltables: list[str] = []
    for key, out in outputs.items():
        validate_output_caltable(out, str(workdir_path), data_in or str(workdir_path))
        if key in CALTABLE_OUTPUTS:
            caltables.append(out)
        elif _prefix_exists(out):
            raise ComputationError(
                f"{task} output {key}={out!r} already exists; ms_casa_task archives only "
                "caltables. Choose a new path.",
                ms_path=data_in,
            )

    mutated_key, is_read_only = _in_place_mutation_info(task, params)
    mutated_targets: list[str] = []
    if mutated_key is not None:
        raw_target = params.get(mutated_key)
        target_items = raw_target if isinstance(raw_target, (list, tuple)) else [raw_target]
        target_strs = [
            str(x).strip() for x in target_items if isinstance(x, str) and str(x).strip()
        ]
        if not target_strs:
            raise ComputationError(
                f"{task} modifies {mutated_key!r} in place and requires a path strictly inside "
                f"workdir {workdir_path}.",
                ms_path=data_in,
            )
        is_flagmanager_restore = (
            task == "flagmanager" and str(params.get("mode") or "list").strip().lower() == "restore"
        )
        allowed_external_ms = (
            _active_stage_log_ms_paths(workdir_path) if is_flagmanager_restore else set()
        )
        for ts in target_strs:
            tp = Path(ts).expanduser().resolve()
            inside_wd = tp != workdir_path and tp.is_relative_to(workdir_path)
            if not inside_wd and not (is_flagmanager_restore and tp in allowed_external_ms):
                raise ComputationError(
                    f"{task} modifies {tp} in place, which is not strictly inside workdir "
                    f"{workdir_path}. Split or copy the input into workdir first.",
                    ms_path=data_in,
                )
            mutated_targets.append(str(tp))
    elif not outputs and not is_read_only:
        raise ComputationError(
            f"{task} writes output products and requires an explicit output parameter inside "
            f"workdir {workdir_path}.",
            ms_path=data_in,
        )

    # Checked paths go into the script as absolute paths, so it does not depend
    # on the directory it is run from.
    run_params = dict(params)
    for k, v in params.items():
        if isinstance(v, str) and v and (k in outputs or (k in INPUT_PARAMS and _abs(v) in inputs)):
            run_params[k] = _abs(v)

    is_pure_read_only = bool(is_read_only and not outputs and mutated_key is None)
    should_record = not is_pure_read_only
    in_place = [] if is_pure_read_only else (mutated_targets or ([] if outputs else inputs))
    flag_backup_vis = ""
    if task in FLAG_WRITERS and isinstance(run_params.get("vis"), str):
        if task == "flagcmd":
            action = str(run_params.get("action") or "apply").strip().lower()
            if action not in ("list", "plot"):
                flag_backup_vis = run_params["vis"]
        else:
            mode = str(run_params.get("mode") or "list").strip().lower()
            if mode not in ("list", "save"):
                flag_backup_vis = run_params["vis"]

    from ms_modify.pathguard import next_flag_version, next_script_path

    product = next(iter(outputs.values()), "") or data_in or str(workdir_path)
    measurement: dict[str, Any] = {"modifies_in_place": in_place} if in_place else {}
    if task == "flagmanager" and should_record:
        measurement["mode"] = str(run_params.get("mode") or "list").strip().lower()
        if isinstance(run_params.get("versionname"), str) and run_params["versionname"].strip():
            measurement["versionname"] = run_params["versionname"].strip()
    script = next_script_path(workdir_path, f"casa_task_{task}.py")
    result_path = str(script) + ".result.json"
    write_script(
        script,
        _build_script(
            task,
            run_params,
            str(workdir_path),
            caltables,
            product,
            result_path,
            flag_backup_vis,
            measurement,
            should_record=should_record,
        ),
    )
    casa_calls = [f"write_script → {script}"]
    warnings: list[str] = []
    if flag_backup_vis:
        warnings.append(
            f"{task} changes the flags of {flag_backup_vis} in place: the script saves flag "
            f"version 'before_ms_casa_task_{task}' first (FLAG only; weights and data "
            "columns are not backed up)."
        )
    data: dict[str, Any] = {
        "task": task,
        "script_path": fmt_field(str(script)),
        "result_path": fmt_field(None, flag="UNAVAILABLE", note="script not yet executed"),
        "outputs": outputs,
        "modifies_in_place": fmt_field(
            in_place,
            flag="INFERRED",
            note=(
                "Existing inputs of a call with no output parameter. The XML does not say "
                "which inputs a task writes; a read-only task (listobs, visstat) lands here too."
            ),
        ),
        "params": run_params,
    }
    if not execute:
        warnings.append(f"Script written to {script}. Run it externally.")
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=data_in,
            data=data,
            warnings=warnings,
            casa_calls=casa_calls,
        )

    import importlib

    try:
        casatasks = importlib.import_module("casatasks")
    except ImportError:
        from ms_inspect.exceptions import CASANotAvailableError

        raise CASANotAvailableError(
            "casatasks is not installed or cannot be imported.", ms_path=data_in
        ) from None
    from ms_modify.pathguard import SAFE_RM_TABLE_SNIPPET

    ns: dict[str, Any] = {}
    exec(SAFE_RM_TABLE_SNIPPET, {"os": __import__("os")}, ns)  # noqa: S102 - our own snippet
    exec(_JSON_DEFAULT_SNIPPET, ns)  # noqa: S102 - our own snippet
    for ct in caltables:
        ns["_safe_rm_table"](ct)
    if flag_backup_vis:
        ver_name = next_flag_version(flag_backup_vis, f"before_ms_casa_task_{task}")
        casatasks.flagmanager(vis=flag_backup_vis, mode="save", versionname=ver_name)
        casa_calls.append(
            f"casatasks.flagmanager(mode='save', versionname={ver_name!r}) on {flag_backup_vis}"
        )
    casa_calls.append(f"casatasks.{task}(**params)")
    try:
        result = getattr(casatasks, task)(**run_params)
        Path(result_path).write_text(
            json.dumps(ns["_json_safe"](result), default=ns["_json_default"])
        )
        if should_record:
            if not Path(product).exists():
                product = (sorted(glob.glob(glob.escape(product) + ".*")) or [product])[0]
            record_stage(str(workdir_path), f"ms_casa_task:{task}", product, measurement or None)
    except Exception as e:
        raise ComputationError(f"{task} failed: {e}", ms_path=data_in) from e
    data["result_path"] = fmt_field(result_path)
    return response_envelope(
        tool_name=TOOL_NAME, ms_path=data_in, data=data, warnings=warnings, casa_calls=casa_calls
    )
