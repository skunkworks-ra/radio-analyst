"""
server.py — ms_create FastMCP entry point

Registers data ingestion tools for CASA Measurement Sets.
Transport is selected via RADIO_MCP_TRANSPORT environment variable.

All tools carry readOnlyHint: False — they create new files on disk.
"""

from __future__ import annotations

import os

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field

from ms_create import (
    __version__,
    import_asdm,
    reduction_log,
    report,
    sdm_summary,
    stage_decision,
)
from ms_inspect.util.dispatch import (
    CASA_LOG_NOTE,
    TOOL_AUTHORITY_NOTE,
    ToolResult,
    run_tool,
    strip_schema_titles,
)
from ms_inspect.util.logs import init_server_logging

# ---------------------------------------------------------------------------
# Server initialisation
# ---------------------------------------------------------------------------
_mcp_host = os.environ.get("RADIO_MCP_HOST", "127.0.0.1")
_mcp_port = int(os.environ.get("RADIO_MCP_PORT", "8002"))

mcp = FastMCP(
    "radio_ms_create",
    instructions=(
        "Radio interferometric Measurement Set ingestion utilities. "
        "Tools in this server create new files on disk. "
        f"{TOOL_AUTHORITY_NOTE}"
        f"{CASA_LOG_NOTE}"
        f"Version: {__version__}"
    ),
    host=_mcp_host,
    port=_mcp_port,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
# Shared with ms_inspect and ms_modify — see ms_inspect/util/dispatch.py.
# NOTE: this replaces a local wrapper that also caught bare Exception and
# returned an UNEXPECTED_ERROR envelope. The shared helper re-raises anything
# that is not a RadioMSError, matching the other two servers and the contract
# in design_docs/DESIGN.md §7.2; FastMCP surfaces it as a tool error.
_run_tool = run_tool


# ---------------------------------------------------------------------------
# Input models
# ---------------------------------------------------------------------------
class ImportASDMInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asdm_path: str = Field(..., description="Path to the raw ASDM directory.")
    workdir: str = Field(..., description="Existing output directory.")
    ms_name: str = Field(
        default="",
        description="Output MS filename. Defaults to <asdm_stem>.ms if empty.",
    )
    with_pointing_correction: bool = Field(
        default=False,
        description=(
            "Apply pointing correction during import. "
            "Significantly increases import time on large datasets. "
            "Default False; set True only if your science requires it."
        ),
    )
    execute: bool = Field(
        default=False,
        description="False writes script; True runs in-process.",
    )


class ReductionLogInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(..., description="'append', 'render', or 'list'.")
    workdir: str = Field(..., description="Directory holding reduction_log.jsonl.")
    tool: str = Field(
        default="",
        description=(
            "(append) the write tool's own name, e.g. 'ms_gaincal', one entry per call; "
            "'manual' for work off the tools. Checks go in outputs, not their own entry."
        ),
    )
    params: dict | None = Field(
        default=None, description="(append) the literal parameters of that call."
    )
    outputs: dict | None = Field(default=None, description="(append) salient outputs to record.")
    rationale: str = Field(default="", description="(append) why this step was done.")
    skill_rule: str = Field(default="", description="(append) skill file / threshold cited.")
    status: str = Field(
        default="ok", description="(append) outcome tag; shuttle only working calls."
    )
    script_path: str = Field(
        default="",
        description=(
            "(append) the script that was actually run (generated, edited, or your own). "
            "Required unless the call ran with execute=true."
        ),
    )
    keep_steps: list[int] | None = Field(
        default=None,
        description="(render) step numbers to replay; the rest are left out. Omit for all.",
    )


class ReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workdir: str = Field(..., description="Directory holding reduction_log.jsonl.")
    summary: str = Field(
        default="",
        description="Your overview: '## ' subheadings, '- ' items, `name = value`, [step N, ...] tags.",
    )
    decisions: str = Field(
        default="", description="Decisions taken and the numbers they rest on (e.g. selfcal)."
    )
    caveats: str = Field(
        default="", description="What the result does not support; checks skipped and why."
    )
    image_path: str = Field(default="", description="CASA image to show (plane 0). Optional.")
    reuse_saved: bool = Field(
        default=False,
        description=(
            "Rebuild with the narrative saved by the previous call (report_inputs.json); "
            "fields given here replace the saved ones. Default False: the narrative is "
            "exactly what this call passes."
        ),
    )


class SDMSummaryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sdm_path: str = Field(
        ...,
        description=(
            "Path to the SDM directory (contains ASDM.xml) or a wrapper "
            "directory containing exactly one SDM."
        ),
    )


class RecordStageDecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    seq: int = Field(..., ge=1, description="Sequential stage-attempt number starting at 1.")
    stage: str = Field(
        ...,
        description=(
            "Stage name: import|inspect|precal|calibrate|polcal|image|"
            "image_cal_check|postcal|selfcal|image_iquv."
        ),
    )
    attempt: int = Field(
        ...,
        alias="try",
        ge=1,
        le=5,
        description="Attempt counter (1..5) for this stage.",
    )
    workdir: str = Field(..., min_length=1, description="Existing reduction workdir path.")
    decision: str = Field(..., description="Decision: next|retry|stop_ask_user.")
    deciding_metric: str = Field(
        ...,
        min_length=1,
        description="Exact '<tool>.<field> = <value> vs <threshold> (<source>)' from tool output.",
    )
    reason: str = Field(
        ...,
        min_length=1,
        description="1-2 sentences stating which check decided it (and on retry, what changes next).",
    )
    debug_directive: dict | None = Field(
        default=None,
        description="null, or {'call': '<tool>', 'params': {...}} when debug: allowed on retry.",
    )
    png_reviewed: str | None = Field(
        default=None,
        description="null on non-imaging stages; 1-sentence PNG summary on image/selfcal/image_iquv (or 'not_viewed').",
    )


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
@mcp.tool(
    name="ms_sdm_summary",
    description=(
        "Inspect a raw ASDM/SDM directory BEFORE conversion: telescope, array "
        "configuration, band, per-SPW spectral setup with continuum-vs-line "
        "classification, HI-21cm coverage, correlation products, sources with "
        "coordinates and intents, scan-intent balance, time span, and max target "
        "elevation (VLA geometry). Read-only — parses ASDM XML only, touches no "
        "binary data and requires no casatools. Use this to decide what a dataset "
        "is and whether to convert it with ms_import_asdm."
    ),
    annotations={"readOnlyHint": True, "destructiveHint": False},
)
async def ms_sdm_summary(params: SDMSummaryInput) -> ToolResult:
    """
    Summarise a raw ASDM/SDM directory prior to conversion.

    Args:
        params.sdm_path: SDM directory or a wrapper containing one SDM.

    Returns:
        JSON envelope with telescope/config/band, spectral_windows,
        spectral_mode_inferred, fields, scan_intent_counts, and
        target_max_elevation_deg.
    """
    return await _run_tool(sdm_summary.run, params.sdm_path)


@mcp.tool(
    name="ms_reduction_log",
    description=(
        "Per-reduction ledger of the calls that worked. Write tools already log themselves to "
        "<workdir>/stage_log.jsonl, so no call is needed after each step. action='render' emits "
        "the ordered recipe + a replay script; 'list' gives a compact step summary; 'append' "
        "adds a call the tools did not log (tool, exact params, outputs, rationale, skill rule)."
    ),
    annotations={"readOnlyHint": False, "destructiveHint": False},
)
async def ms_reduction_log(params: ReductionLogInput) -> ToolResult:
    """
    Append to / render / list the reduction working-calls ledger.

    Args:
        params.action:     'append', 'render', or 'list'.
        params.workdir:    Directory holding reduction_log.jsonl.
        params.tool:       (append) tool/call name that worked.
        params.params:     (append) exact working parameters.
        params.outputs:    (append) salient outputs to record.
        params.rationale:  (append) why this step was done.
        params.skill_rule: (append) skill file / threshold cited.
        params.status:     (append) outcome tag.
        params.script_path: (append) script that was run; required unless execute=true.
        params.keep_steps: (render) step numbers to replay; omit for all.

    Returns:
        JSON envelope: append → n_records; render → recipe + replay_script;
        list → step/tool/rationale summary.
    """
    return await _run_tool(
        reduction_log.run,
        params.action,
        params.workdir,
        params.tool,
        params.params,
        params.outputs,
        params.rationale,
        params.skill_rule,
        params.status,
        params.script_path,
        params.keep_steps,
        _lock_path=params.workdir,
    )


@mcp.tool(
    name="ms_report",
    description=(
        "Write <workdir>/report.html: your summary, decisions and caveats, the ledger as a "
        "table with a keep box per step (composes keep_steps for the replay), links to the "
        "HTML plots in the workdir, and one image plane. Re-run to rebuild it."
    ),
    annotations={"readOnlyHint": False, "destructiveHint": False},
)
async def ms_report(params: ReportInput) -> ToolResult:
    """
    Build the HTML report of a reduction from the workdir.

    Args:
        params.workdir:    Directory holding reduction_log.jsonl.
        params.summary:    Model-written overview.
        params.decisions:  Decisions and the numbers they rest on.
        params.caveats:    Limits of the result; skipped checks and why.
        params.image_path: CASA image to show (plane 0). Optional.

    Returns:
        JSON envelope with report_path, n_steps, plots, image.
    """
    return await _run_tool(
        report.run,
        params.workdir,
        params.summary,
        params.decisions,
        params.caveats,
        params.image_path,
        params.reuse_saved,
    )


@mcp.tool(
    name="ms_record_stage_decision",
    description=(
        "Record one orchestrator stage decision to "
        "<workdir>/orchestrator/{seq:02d}_{stage}_try{try}.json. "
        "Call this tool after checking every stage attempt instead of emitting "
        "prose <stage_decision> XML."
    ),
    annotations={"readOnlyHint": False, "destructiveHint": False},
)
async def ms_record_stage_decision(params: RecordStageDecisionInput) -> ToolResult:
    """Validate and persist one orchestrator stage decision JSON record."""
    return await _run_tool(
        stage_decision.run,
        params.seq,
        params.stage,
        params.attempt,
        params.workdir,
        params.decision,
        params.deciding_metric,
        params.reason,
        params.debug_directive,
        params.png_reviewed,
        _lock_path=params.workdir,
    )


@mcp.tool(
    name="ms_import_asdm",
    description=(
        "Convert a raw ASDM directory to a CASA Measurement Set. "
        "Cross-correlations only (ocorr_mode='co'). "
        "Online flags are saved to <ms_name>.flagonline.txt but NOT applied — "
        "pass online_flag_file to ms_apply_preflag to apply them in the "
        "pre-calibration flagging pass. "
        "By default writes import_asdm.py to workdir; set execute=True to run in-process."
    ),
    annotations={"readOnlyHint": False, "destructiveHint": False},
)
async def ms_import_asdm(params: ImportASDMInput) -> ToolResult:
    """
    Convert a raw ASDM to a CASA Measurement Set.

    Fixed parameters (not exposed):
      ocorr_mode='co'   — cross-correlations only
      savecmds=True     — write .flagonline.txt
      applyflags=False  — flags NOT applied during import

    Args:
        params.asdm_path:               Path to the ASDM directory.
        params.workdir:                 Existing output directory.
        params.ms_name:                 Output MS name (default: <asdm_stem>.ms).
        params.with_pointing_correction: Apply pointing correction (default False).
        params.execute:                 Generate script only (False) or run (True).

    Returns:
        JSON with script_path, ms_path, online_flag_file, and fixed parameters used.
    """
    return await _run_tool(
        import_asdm.run,
        params.asdm_path,
        params.workdir,
        params.ms_name,
        params.with_pointing_correction,
        params.execute,
    )


strip_schema_titles(mcp)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main() -> None:
    init_server_logging("ms-create")
    transport = os.environ.get("RADIO_MCP_TRANSPORT", "stdio").lower()

    if transport == "http":
        if hasattr(mcp, "settings"):
            mcp.settings.host = os.environ.get("RADIO_MCP_HOST", _mcp_host)
            mcp.settings.port = int(os.environ.get("RADIO_MCP_PORT", str(_mcp_port)))
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
