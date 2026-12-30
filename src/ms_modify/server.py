"""
server.py — ms_modify FastMCP entry point

Registers write/modification tools for CASA Measurement Sets.
Transport is selected via RADIO_MCP_TRANSPORT environment variable.

All tools carry readOnlyHint: False — they modify the MS.
"""

from __future__ import annotations

import os
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ms_inspect.util.dispatch import (
    CASA_LOG_NOTE,
    TOOL_AUTHORITY_NOTE,
    ToolResult,
    run_tool,
    strip_schema_titles,
)
from ms_inspect.util.formatting import normalize_field_sel
from ms_inspect.util.logs import init_server_logging
from ms_modify import (
    __version__,
    applycal,
    bandpass,
    flag_caltable,
    flag_data,
    fluxscale,
    gaincal,
    initial_bandpass,
    initial_rflag,
    intents,
    make_mask,
    polcal,
    postcal_flag,
    preflag,
    priorcals,
    rflag,
    setjy,
    setjy_polcal,
    tclean,
)

# ---------------------------------------------------------------------------
# Server initialisation
# ---------------------------------------------------------------------------
_mcp_host = os.environ.get("RADIO_MCP_HOST", "127.0.0.1")
_mcp_port = int(os.environ.get("RADIO_MCP_PORT", "8001"))

mcp = FastMCP(
    "radio_ms_modify",
    instructions=(
        "Radio interferometric Measurement Set modification utilities. "
        "Tools in this server write to the MS -- use with care. "
        f"{TOOL_AUTHORITY_NOTE}"
        "Pre-Call Provenance Gate: immediately before every modifying tool call "
        "(ms_set_intents, ms_apply_preflag, ms_flag_data, ms_setjy, ms_setjy_polcal, "
        "ms_gaincal, ms_polcal, ms_bandpass, ms_applycal, ms_tclean), record a one-line "
        "provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`). "
        "If a required parameter has no tool output yet (such as field roles, refant, SPW "
        "ranges, polarization calibrator roles, or solint/SNR), call the matching inspection "
        "tool available in this session first rather than filling it from memory. "
        "Debug mode: pass debug=True and debug_params={task: {param: val}} on retries "
        "to override non-protected CASA task parameters (validated against task schemas; "
        "paths, flag selections, and safety flags cannot be overridden). "
        f"{CASA_LOG_NOTE}"
        f"Version: {__version__}"
    ),
    host=_mcp_host,
    port=_mcp_port,
)


# ---------------------------------------------------------------------------
# Input models
# ---------------------------------------------------------------------------


# debug / debug_params: declared last in every write tool that calls a CASA task
# (ms_modify/debug_mode.py), so a model reads the tool's own parameters first.
def _debug_field():
    return Field(default=False, description="Enable debug_params.")


def _debug_params_field():
    return Field(
        default_factory=dict,
        description="{task: {param: val}} overrides (debug=True).",
    )


class SetIntentsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    execute: bool = Field(
        default=False,
        description="False previews (writes set_intents.py if workdir set); True writes STATE/STATE_ID.",
    )
    workdir: str = Field(
        default="",
        description="Output workdir for set_intents.py when execute=False (empty skips).",
    )
    dry_run: bool | None = Field(
        default=None,
        description="Deprecated alias for not execute. Use execute instead.",
    )
    pol_angle_fields: list[str] = Field(
        default_factory=list,
        description="Optional field names/IDs to tag as CALIBRATE_POL_ANGLE.",
    )
    pol_leakage_fields: list[str] = Field(
        default_factory=list,
        description="Optional field names/IDs to tag as CALIBRATE_POL_LEAKAGE.",
    )


class InitialBandpassInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="Path to cal_only.ms.", min_length=1)
    bp_field: str = Field(
        ...,
        description="CASA field selection string for the bandpass calibrator (e.g. '3C147').",
        min_length=1,
    )
    applycal_field: str = Field(
        ...,
        description=(
            "CASA field selection for the Step 3 applycal. Required, no default. "
            "Gains are solved on bp_field only, so normally pass the bandpass "
            "calibrator field here; pass '' (all fields) only deliberately."
        ),
    )
    ref_ant: str = Field(
        ...,
        description="Reference antenna name from ms_refant output (e.g. 'eaNN').",
        min_length=1,
    )
    workdir: str = Field(
        ...,
        description="Existing directory to write caltables into.",
        min_length=1,
    )
    bp_scan: str = Field(
        default="",
        description="CASA scan selection string (empty = all scans).",
    )
    all_spw: str = Field(
        default="",
        description="CASA SpW selection string (empty = all SpWs).",
    )
    priorcals: list[str] = Field(
        default_factory=list,
        description="Prior calibration tables to pre-apply (e.g. requantiser, Tsys).",
    )
    min_bl_per_ant: int = Field(
        default=4,
        description="minblperant for gaincal and bandpass (default 4).",
        ge=1,
    )
    uvrange: str = Field(
        default="",
        description=(
            "UV range restriction (e.g. '>1klambda'). Set it to the uvrange in the "
            "ms_field_list warning for this field (for example 3C84 at L band)."
        ),
    )
    applymode: str = Field(
        default="calflagstrict",
        description=(
            "applycal mode for Step 3 (default 'calflagstrict'). "
            "Fall back to 'calflag' if strict flagging is too aggressive."
        ),
    )
    target_fields: str = Field(
        default="",
        description="Target fields for SpW-coverage check (empty infers from intents).",
    )
    execute: bool = Field(
        default=False,
        description="False writes script; True runs in-process.",
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


class ApplyRflagInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(
        ..., description="Path to the MS (CORRECTED column must exist).", min_length=1
    )
    workdir: str = Field(
        ...,
        description="Existing directory for the generated script and flag backups.",
        min_length=1,
    )
    field: str = Field(default="", description="CASA field selection (empty = all).")
    spw: str = Field(default="", description="CASA SpW selection (empty = all).")
    datacolumn: str = Field(
        default="corrected", description="Column to flag on (default 'corrected')."
    )
    timedevscale: float = Field(
        default=5.0, description="rflag time deviation scale threshold (default 5.0).", gt=0.0
    )
    freqdevscale: float = Field(
        default=5.0, description="rflag frequency deviation scale threshold (default 5.0).", gt=0.0
    )
    execute: bool = Field(
        default=False,
        description="False writes script; True runs in-process (always saves 'before_rflag' backup).",
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


# ---------------------------------------------------------------------------
# Tool error handling wrapper
# ---------------------------------------------------------------------------


# Shared with ms_inspect and ms_create — see ms_inspect/util/dispatch.py.
# Write tools are long-running and mutate the MS, so both properties matter
# here: execution off the event loop, and per-path serialization.
_run_tool = run_tool


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@mcp.tool(
    name="ms_set_intents",
    description=(
        "Populate STATE subtable and STATE_ID for an MS lacking scan intents. "
        "Cross-matches field names against the VLA calibrator and polarisation "
        "calibrator catalogues, including CALIBRATE_POL_ANGLE / "
        "CALIBRATE_POL_LEAKAGE. Hard-fails if >=50% of fields already have intents."
    ),
    annotations={
        "title": "Set Intents",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_set_intents(params: SetIntentsInput) -> ToolResult:
    """
    Populate scan intent metadata in a Measurement Set that lacks intents.

    Matches field names against the bundled calibrator catalogue and the VLA
    calibrator database (positional cross-match) to assign intents:
    - Primary catalogue match → CALIBRATE_FLUX / CALIBRATE_BANDPASS
    - VLA calibrator positional match → CALIBRATE_PHASE
    - No match → OBSERVE_TARGET
    - Pol catalogue, Category A angle standard → CALIBRATE_POL_ANGLE
    - Pol catalogue, dedicated leakage cal → CALIBRATE_POL_LEAKAGE

    Polarisation intents come from catalogue identity only. If no dedicated
    leakage calibrator was observed, pol_sources_available reports that and
    lists what the MS does contain; nominate a field with pol_leakage_fields
    to add the intent. The tool never nominates one on its own.

    Writes the STATE subtable (OBS_MODE, CAL, SIG, SUB_SCAN, FLAG_ROW, REF)
    and updates the STATE_ID column in the MAIN table.

    Raises INTENTS_ALREADY_POPULATED if ≥50% of fields already have intents.

    Use dry_run=true to preview the mapping without writing.

    Args:
        params.ms_path: Path to the Measurement Set.
        params.dry_run: If true, preview only — no writes.
        params.pol_angle_fields:   Caller-nominated pol angle calibrator fields.
        params.pol_leakage_fields: Caller-nominated pol leakage calibrator fields.

    Returns:
        JSON envelope with field_intent_map, pol_sources_available,
        n_unique_states, state_rows_written, main_rows_updated, execute flag.
    """
    return await _run_tool(
        intents.set_intents,
        params.ms_path,
        dry_run=params.dry_run,
        execute=params.execute,
        workdir=params.workdir,
        pol_angle_fields=tuple(params.pol_angle_fields),
        pol_leakage_fields=tuple(params.pol_leakage_fields),
    )


@mcp.tool(
    name="ms_initial_bandpass",
    description=(
        "Three-step initial bandpass: phase gaincal → bandpass solve → applycal. "
        "Populates CORRECTED for subsequent RFI flagging. Writes init_gain.g + BP0.b."
    ),
    annotations={
        "title": "Initial Bandpass Calibration",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_initial_bandpass(params: InitialBandpassInput) -> ToolResult:
    """
    Solve an initial coarse bandpass on a calibrator MS and populate CORRECTED.

    Three-step sequence (adapted from evla_pipe/stages/initial_bp.py):
      1. gaincal(solint='int', calmode='p') → workdir/init_gain.g
      2. bandpass(solint='inf', combine='scan', fillgaps=62) → workdir/BP0.b
      3. applycal(field=applycal_field, calwt=False) → CORRECTED column populated

    Hard fails (INITIAL_BANDPASS_FAILED) if either caltable is not produced.
    After this tool completes, rflag can be run on the CORRECTED column.

    Args:
        params.ms_path:        Path to cal_only.ms.
        params.bp_field:       Bandpass calibrator field selection (solve step).
        params.applycal_field: Field selection for Step 3 applycal (required).
                               Normally the bandpass calibrator; '' = all fields.
        params.ref_ant:        Reference antenna (from ms_refant).
        params.workdir:        Existing directory for caltable output.
        params.bp_scan:        Scan selection (default: all).
        params.all_spw:        SpW selection (default: all).
        params.priorcals:      Prior caltables to pre-apply.
        params.min_bl_per_ant: minblperant (default 4).
        params.uvrange:        UV range restriction for extended calibrators.
        params.applymode:      applycal mode (default 'calflagstrict').

    Returns:
        JSON with init_gain_table, bp_table, corrected_written, ref_ant,
        bp_field, applycal_field, applymode, solint_phase, solint_bp, fillgaps.
    """
    return await _run_tool(
        initial_bandpass.run,
        params.ms_path,
        params.bp_field,
        params.applycal_field,
        params.ref_ant,
        params.workdir,
        params.bp_scan,
        params.all_spw,
        params.priorcals,
        params.min_bl_per_ant,
        params.uvrange,
        params.applymode,
        params.target_fields,
        params.execute,
        debug=params.debug,
        debug_params=params.debug_params,
    )


@mcp.tool(
    name="ms_apply_rflag",
    description=(
        "General-purpose rflag pass on CORRECTED or DATA column. "
        "For the residual (CORRECTED − MODEL) pass after initial bandpass use "
        "ms_apply_initial_rflag instead."
    ),
    annotations={
        "title": "Apply rflag RFI Flagging",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_apply_rflag(params: ApplyRflagInput) -> ToolResult:
    """
    Generate (and optionally execute) an rflag script on the CORRECTED column.

    When execute=False (default), writes workdir/apply_rflag.py and returns.
    When execute=True, saves a flag backup named 'before_rflag' then applies rflag.

    Use ms_rfi_channel_stats first to identify contaminated channels, then
    ms_flag_summary before and after to capture the flag delta.

    Args:
        params.ms_path:      Path to MS (CORRECTED column must exist).
        params.workdir:      Existing directory for script + flag backups.
        params.field:        CASA field selection (empty = all).
        params.spw:          CASA SpW selection (empty = all).
        params.datacolumn:   Column to flag on (default 'corrected').
        params.timedevscale: Time deviation threshold (default 5.0).
        params.freqdevscale: Frequency deviation threshold (default 5.0).
        params.execute:      Generate only (False) or run in-process (True).

    Returns:
        JSON with script_path, datacolumn, scale parameters, and (if execute=True)
        flags_applied flag.
    """
    return await _run_tool(
        rflag.run,
        params.ms_path,
        params.workdir,
        params.field,
        params.spw,
        params.datacolumn,
        params.timedevscale,
        params.freqdevscale,
        params.execute,
        debug=params.debug,
        debug_params=params.debug_params,
    )


# ---------------------------------------------------------------------------
# Input models — Preflag
# ---------------------------------------------------------------------------


class ApplyPreflagInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="Path to the full MS.", min_length=1)
    workdir: str = Field(..., description="Existing output directory.", min_length=1)
    cal_fields: str = Field(
        default="",
        description=(
            "CASA field selection for calibrators (e.g. '3C147,3C286'). "
            "Required when do_split=True; ignored when do_split=False."
        ),
    )
    online_flag_file: str = Field(
        default="",
        description="Path to .flagonline.txt from importasdm (empty = skip).",
    )
    shadow_tolerance_m: float = Field(
        default=0.0,
        description="Shadow tolerance in metres (default 0.0).",
        ge=0.0,
    )
    do_tfcrop: bool = Field(
        default=True,
        description="Apply conservative tfcrop pass (default True).",
    )
    quack_interval_s: float = Field(
        default=5.0,
        description=(
            "Seconds flagged at the start of each scan (quackmode='beg'); the first "
            "integrations read low. Default 5.0; 0 disables."
        ),
        ge=0.0,
    )
    spw: str = Field(
        default="",
        description=(
            "Optional whole-SpW selection for calibrators.ms ('2~9', '0,3'; no channel ranges;"
            " empty = all SpWs). Copied with mstransform(reindex=False) so calibrators.ms"
            " keeps the full MS SpW IDs and caltables apply to the right SpWs."
        ),
    )
    do_split: bool = Field(
        default=True,
        description=(
            "If True (default), split cal_fields to workdir/calibrators.ms after flagging. "
            "If False, run flagdata(mode='list') in place on ms_path without splitting."
        ),
    )
    execute: bool = Field(
        default=False,
        description=(
            "False (default) writes preflag_cmds.txt + preflag.py; "
            "True runs flagdata(mode='list') (plus split if do_split=True) in-process."
        ),
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()

    @model_validator(mode="after")
    def _require_cal_fields_when_splitting(self) -> ApplyPreflagInput:
        if self.do_split and not normalize_field_sel(self.cal_fields).strip():
            raise ValueError("cal_fields is required when do_split=True.")
        return self


class GeneratePriorcalsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(
        ..., description="Path to the MS (calibrators.ms or full MS).", min_length=1
    )
    workdir: str = Field(..., description="Existing directory for caltable output.", min_length=1)
    execute: bool = Field(
        default=False,
        description=(
            "If False (default), write priorcals.py and return. "
            "If True, run gencal in-process for all four tables."
        ),
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


class SetjyInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="Path to calibrators.ms (or full MS).", min_length=1)
    workdir: str = Field(..., description="Existing directory for setjy.py.", min_length=1)
    standard: str = Field(
        default="",
        description="Optional whole-run flux standard override (empty resolves per field).",
    )
    manual_flux: dict = Field(
        default_factory=dict,
        description="Explicit flux map {field: {'fluxdensity': [I,Q,U,V], 'spix': ..., 'reffreq': ...}}.",
    )
    usescratch: bool = Field(
        default=True,
        description="True (default) = physical MODEL_DATA, needed by ms_verify_model and polcal; False = virtual model.",
    )
    exclude_fields: str = Field(
        default="",
        description="Comma-separated field names to omit (e.g. pol-angle cal set via ms_setjy_polcal).",
    )
    execute: bool = Field(
        default=False,
        description="False writes script; True runs in-process.",
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


class SetjyPolcalInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    field: str = Field(
        ...,
        description=(
            "CASA field selection string for the polarization angle calibrator "
            "(e.g. '3C48', 'J0137+3309')."
        ),
        min_length=1,
    )
    workdir: str = Field(
        ...,
        description="Existing directory for the generated setjy_polcal.py script.",
        min_length=1,
    )
    reffreq_ghz: float | None = Field(
        default=None,
        description=(
            "Reference frequency in GHz for the polynomial expansion. Default: the band "
            "centre, midway between the lowest and highest channel of all SpWs."
        ),
        gt=0.0,
    )
    calibrator_name: str = Field(
        default="",
        description=(
            "Catalogue name to look up (e.g. '3C48'). Defaults to field if empty. "
            "Use this when the field name in the MS differs from the catalogue name."
        ),
    )
    epoch: str = Field(
        default="",
        description=(
            "Catalogue epoch key for the polarization data. Leave empty to "
            "auto-select the epoch nearest the observation date (latest if "
            "unknown)."
        ),
    )
    pol_freq_range_lo_ghz: float | None = Field(
        default=None,
        description=(
            "Lower bound (GHz) to restrict polindex and polangle fits. Default: the "
            "observed band plus the nearest catalogue node on each side of it."
        ),
        gt=0.0,
    )
    pol_freq_range_hi_ghz: float | None = Field(
        default=None,
        description="Upper bound (GHz) to restrict polindex and polangle fits (see lo).",
        gt=0.0,
    )
    polindex_deg: int = Field(
        default=3,
        description="Polynomial degree for polindex (default 3).",
        ge=1,
    )
    polangle_deg: int = Field(
        default=4,
        description="Polynomial degree for polangle (default 4).",
        ge=1,
    )
    min_chunk_mhz: float = Field(
        default=32.0,
        description=(
            "Minimum width (MHz) of each Perley-Butler Stokes I probe chunk when "
            "equipartitioning a wide SPW (default 32)."
        ),
        gt=0.0,
    )
    execute: bool = Field(
        default=False,
        description=(
            "If False (default), write setjy_polcal.py and return. "
            "If True, probe Perley-Butler Stokes I and set the manual model in-process."
        ),
    )
    spw: str = Field(
        default="",
        description=(
            "Optional CASA SPW selection (empty = auto-select full-Stokes SPWs when present)."
        ),
    )


class PolcalInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    field: str = Field(
        ...,
        description=(
            "Calibrator field from ms_pol_cal_conditions: a verified candidate from "
            "leakage_cal_candidates for Df/Df+QU (leakage_zero_pol for 'Df', or "
            "circular-basis >=3 scans and >=30 deg PA spread for 'Df+QU'), or "
            "pol_angle_calibrator for Xf (never guess from memory)."
        ),
        min_length=1,
    )
    caltable: str = Field(..., description="Output caltable path.", min_length=1)
    workdir: str = Field(..., description="Output workdir.", min_length=1)
    poltype: str = Field(
        ...,
        description=(
            "'Df' (strictly for effective_role_at_band=='leakage_zero_pol' before Xf), "
            "'Df+QU' (circular basis, >=3 scans and >=30 deg PA spread for any polarized "
            "or unknown-pol candidate from leakage_cal_candidates before Xf), or 'Xf' "
            "(circular-basis position angle on pol_angle_calibrator)."
        ),
    )
    solint: str = Field(default="inf", description="Solution interval (default 'inf').")
    combine: str = Field(default="scan", description="Data axes to combine (default 'scan').")
    refant: str = Field(default="", description="Reference antenna name.")
    gaintable: list[str] = Field(default_factory=list, description="Prior caltables to apply.")
    interp: list[str] = Field(default_factory=list, description="Interpolation mode per gaintable.")
    spwmap: list[list[int]] = Field(
        default_factory=list,
        description=(
            "Optional per-prior-table SPW map (list-of-lists aligned to gaintable), "
            "e.g. [[], [0,0,0,0]] to fan an spw-combined prior (VLA multiband-delay "
            "Kcross) across all SPWs. Empty → CASA identity (default per-SPW behaviour)."
        ),
    )
    gainfield: list[str] = Field(
        default_factory=list,
        description=(
            "Optional per-prior-table field selection (aligned to gaintable): which "
            "field's solutions each prior applies. Empty → solutions from every field."
        ),
    )
    parang: bool = Field(
        default=True,
        description="Apply parallactic angle correction (default True, critical for polcal).",
    )
    target_fields: str = Field(
        default="",
        description="Target fields for SpW-coverage check (empty infers from intents).",
    )
    execute: bool = Field(
        default=False,
        description="False writes script; True runs in-process.",
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


class ApplyInitialRflagInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(
        ...,
        description="Path to the MS (CORRECTED + MODEL must exist).",
        min_length=1,
    )
    workdir: str = Field(..., description="Existing directory for generated scripts.", min_length=1)
    field: str = Field(
        ...,
        description=(
            "REQUIRED. The field(s) to flag — scope to whichever field's CORRECTED column "
            "is genuinely calibrated at this point (e.g. the bandpass calibrator right after "
            "initial_bandpass, or all calibrators after the full solve). An all-field pass over "
            "uncalibrated fields flags ~90% of the data and is recoverable only by re-splitting."
        ),
        min_length=1,
    )
    timedevscale: float = Field(
        default=5.0,
        description="rflag time deviation threshold (default 5.0).",
        gt=0.0,
    )
    freqdevscale: float = Field(
        default=5.0,
        description="rflag frequency deviation threshold (default 5.0).",
        gt=0.0,
    )
    timecutoff: float = Field(
        default=4.0,
        description="tfcrop time deviation threshold (default 4.0).",
        gt=0.0,
    )
    freqcutoff: float = Field(
        default=4.0,
        description="tfcrop frequency deviation threshold (default 4.0).",
        gt=0.0,
    )
    execute: bool = Field(
        default=False,
        description=(
            "If False (default), write initial_rflag.py and return. "
            "If True, run the rflag + tfcrop passes in-process."
        ),
    )
    skip_no_model: bool = Field(
        default=False,
        description=(
            "If True, flag nothing and record initial_rflag as skipped_no_model: for a"
            " bandpass calibrator with only the 1 Jy default model (residual = sky, not RFI)."
        ),
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


class PostcalFlagInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="Path to MS with CORRECTED populated.", min_length=1)
    workdir: str = Field(..., description="Existing directory for scripts.", min_length=1)
    field: str = Field(
        ...,
        description="Calibrated field(s) to flag (required; never uncalibrated fields).",
        min_length=1,
    )
    keep_spw: str = Field(default="", description="SpWs to flag with tfcrop+rflag (empty = all).")
    drop_spw: str = Field(default="", description="SpWs to flag completely (empty = none).")
    datacolumn: str = Field(
        default="corrected",
        description="Column to flag ('corrected' default; 'residual' required when clipping).",
    )
    clip_sigma: float | None = Field(
        default=None,
        description="Residual clip ceiling in MAD sigma (requires datacolumn='residual' and real MODEL).",
    )
    clipmax: float | None = Field(
        default=None,
        description="Flat |residual| ceiling when clip_sigma is None.",
    )
    floor_spw: str = Field(
        default="",
        description="Optional clean SpWs to set thermal residual floor.",
    )
    uvrange: str = Field(default="", description="Optional uvrange for clip pass.")
    timedevscale: float = Field(default=5.0, description="rflag time threshold.", gt=0.0)
    freqdevscale: float = Field(default=5.0, description="rflag freq threshold.", gt=0.0)
    timecutoff: float = Field(default=4.0, description="tfcrop time threshold.", gt=0.0)
    freqcutoff: float = Field(default=4.0, description="tfcrop freq threshold.", gt=0.0)
    execute: bool = Field(default=False, description="False writes script; True runs in-process.")
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


class FlagCaltableInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    caltable_path: str = Field(..., description="Path to CASA caltable.", min_length=1)
    workdir: str = Field(..., description="Existing directory for script.", min_length=1)
    sigma: float = Field(default=5.0, description="Flagging sigma threshold (default 5.0).", gt=0.0)
    mode: str | None = Field(
        default=None,
        description="'rflag', 'tfcrop', 'manual', or None (auto: B->tfcrop, G/T/D->rflag).",
    )
    datacolumn: str = Field(
        default="CPARAM",
        description="'CPARAM' (complex) or 'FPARAM' (real).",
        min_length=1,
    )
    flagbackup: bool = Field(default=True, description="Save .flagversions backup first.")
    min_intervals: int = Field(
        default=10,
        description="Minimum median time intervals for G/T auto-routing (default 10).",
        ge=0,
    )
    execute: bool = Field(default=False, description="False writes script; True runs in-process.")
    antenna: str = Field(default="", description="mode='manual': antenna selection.")
    spw: str = Field(default="", description="mode='manual': spw selection.")
    field: str = Field(default="", description="mode='manual': field selection.")
    scan: str = Field(default="", description="mode='manual': scan selection.")
    timerange: str = Field(default="", description="mode='manual': timerange selection.")
    observation: str = Field(default="", description="mode='manual': observation selection.")
    reason: str = Field(default="", description="mode='manual' required: measurement reason.")
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


class FlagDataInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    workdir: str = Field(..., description="Output workdir.", min_length=1)
    reason: str = Field(
        ...,
        description=(
            "Required: the measurement that justified the flag (e.g. the "
            "ms_calsol_stats outlier). Written into the script header."
        ),
        min_length=1,
    )
    antenna: str = Field(default="", description="flagdata antenna selection.")
    spw: str = Field(default="", description="flagdata spw selection (channels allowed).")
    field: str = Field(default="", description="flagdata field selection.")
    scan: str = Field(default="", description="flagdata scan selection.")
    timerange: str = Field(default="", description="flagdata timerange selection.")
    correlation: str = Field(default="", description="flagdata correlation selection.")
    uvrange: str = Field(default="", description="flagdata uvrange selection.")
    intent: str = Field(default="", description="flagdata intent selection.")
    observation: str = Field(default="", description="flagdata observation selection.")
    execute: bool = Field(
        default=False,
        description="False writes flag_data.py; True runs summary->manual->summary in-process.",
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


# ---------------------------------------------------------------------------
# Tools — Preflag
# ---------------------------------------------------------------------------


@mcp.tool(
    name="ms_apply_preflag",
    description=(
        "Deterministic pre-cal flagging (online + quack + shadow + clip + tfcrop + polarization) "
        "in one flagdata(mode='list') pass; splits calibrators to calibrators.ms when "
        "do_split=True (default), or flags ms_path in place without splitting when do_split=False. "
        "A rerun first restores the before_preflag flag version, which erases every flag made since."
    ),
    annotations={
        "title": "Apply Pre-Calibration Flags",
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_apply_preflag(params: ApplyPreflagInput) -> ToolResult:
    """
    Apply deterministic pre-calibration flags and optionally split calibrators.

    Combines online flags, quack, shadow, zero-clip, tfcrop, and polarization extension
    in a single flagdata(mode='list') pass for efficiency and auditability.
    When do_split=True (default), calibrator fields are split to workdir/calibrators.ms
    with keepflags=False; when do_split=False, ms_path is flagged in place without splitting.

    Args:
        params.ms_path:          Path to the full MS.
        params.workdir:          Existing output directory.
        params.cal_fields:       CASA field selection for calibrators (required when do_split=True).
        params.online_flag_file: Path to .flagonline.txt (empty = skip).
        params.shadow_tolerance_m: Shadow tolerance in metres.
        params.do_tfcrop:        Apply conservative tfcrop (default True).
        params.quack_interval_s: Seconds flagged at each scan start (default 5.0).
        params.do_split:         Split calibrators.ms after flagging (default True; False flags in place).
        params.execute:          Generate scripts only (False) or run in-process (True).

    Returns:
        JSON with cmds_path, script_path, n_flag_commands, do_split, and (if execute=True and do_split=True) cal_ms.
    """
    return await _run_tool(
        preflag.run,
        params.ms_path,
        params.workdir,
        params.cal_fields,
        params.online_flag_file,
        params.shadow_tolerance_m,
        params.do_tfcrop,
        params.execute,
        params.quack_interval_s,
        spw=params.spw,
        do_split=params.do_split,
        debug=params.debug,
        debug_params=params.debug_params,
    )


@mcp.tool(
    name="ms_generate_priorcals",
    description=(
        "Generate four gencal tables: gain_curves.gc, opacities.opac, requantizer.rq, "
        "antpos.ap. Deterministic — no model required. Verify with ms_verify_priorcals."
    ),
    annotations={
        "title": "Generate Prior Calibration Tables",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_generate_priorcals(params: GeneratePriorcalsInput) -> ToolResult:
    """
    Generate the four deterministic prior calibration tables (gc, opac, rq, antpos).

    Tables generated via gencal in order:
      1. gain_curves.gc   — VLA elevation gain curves
      2. opacities.opac   — per-SPW zenith opacity
      3. requantizer.rq   — VLA WIDAR requantizer (attempted iff the SYSPOWER
                            subtable has rows; no rows = no rq table)
      4. antpos.ap        — antenna position corrections (skipped if empty)

    The returned 'priorcals' list is the canonical input to ms_initial_bandpass.

    Args:
        params.ms_path:  Path to the MS.
        params.workdir:  Existing directory for caltable output.
        params.execute:  Generate script only (False) or run gencal in-process (True).

    Returns:
        JSON with script_path, and (if execute=True) priorcals list and skipped list.
    """
    return await _run_tool(
        priorcals.run,
        params.ms_path,
        params.workdir,
        params.execute,
        debug=params.debug,
        debug_params=params.debug_params,
    )


@mcp.tool(
    name="ms_setjy",
    description=(
        "Set Stokes I flux models for catalogued flux calibrators, resolving the "
        "standard PER FIELD from its observing frequency. A field observed outside "
        "its model's validity range is skipped, not mis-scaled. "
        "Warns on catalogue sources flagged resolved, and on 3C138/3C48 (variable). "
        "Use ms_setjy_polcal for full polarization models."
    ),
    annotations={
        "title": "Set Flux Density Models",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_setjy(params: SetjyInput) -> ToolResult:
    """
    Set flux density models for the catalogued flux calibrators in the MS.

    Cross-matches observed fields against the bundled calibrator catalogue,
    reads each field's own observing frequency, and resolves the flux standard
    per field. One MS can therefore carry two standards at once — a
    solar-system body on Butler-JPL-Horizons plus a quasar on Perley-Butler.

    A field observed outside its model's validity range gets NO standard and is
    skipped with a warning naming both the range and the observed span. It is
    never given a different standard as a fallback.

    Warns on catalogue sources flagged resolved, and on 3C138/3C48
    (variable/partially polarized). Does NOT set polarization angle models
    (see CALPOL.md tools).

    Args:
        params.ms_path:   Path to calibrators.ms.
        params.workdir:   Existing directory for setjy.py script.
        params.standard:  Whole-run override; empty (default) resolves per field.
        params.manual_flux: Explicit flux for sources CASA cannot model.
        params.usescratch: Fill MODEL_DATA (True, default) or virtual model (False).
        params.exclude_fields: Field names to omit (pol-angle cal overlap).
        params.execute:    Generate script only (False) or run setjy in-process (True).

    Returns:
        JSON with flux_fields, skipped_fields, skipped_no_standard,
        excluded_fields, flux_standard_resolution (per-field standard, flag and
        whether the frequency check ran), n_range_checked, warnings,
        script_path.
    """
    return await _run_tool(
        setjy.run,
        params.ms_path,
        params.workdir,
        standard=params.standard,
        manual_flux=params.manual_flux,
        usescratch=params.usescratch,
        exclude_fields=params.exclude_fields,
        execute=params.execute,
        debug=params.debug,
        debug_params=params.debug_params,
    )


@mcp.tool(
    name="ms_setjy_polcal",
    description=(
        "Set full polarization model (I + polindex + polangle) for a pol angle calibrator "
        "from Perley-Butler 2013 coefficients. Required before Df/Df+QU/Xf solves."
    ),
    annotations={
        "title": "Set Polarization Calibrator Model",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_setjy_polcal(params: SetjyPolcalInput) -> ToolResult:
    """
    Set the full polarization model for a polarization angle calibrator.

    Stokes I (flux@reffreq + spectral index) is probed from CASA's own
    Perley-Butler 2017 flux standard at run time — setjy(standard='Perley-Butler
    2017', usescratch=False) is run per SPW (wide SPWs equipartitioned into
    chunks >= min_chunk_mhz) and the returned model flux is fit in log space.
    The pol-property catalogue (default epoch '2019') supplies only:
      - Pol fraction vs frequency (ascending polynomial → polindex)
      - Pol angle vs frequency in radians (ascending polynomial → polangle)

    All polynomials use ASCENDING coefficient order [c0, c1, ...] as required by
    CASA setjy(standard='manual').

    Writes workdir/setjy_polcal.py — a self-contained probe→fit→apply script.
    Run it with CASA to populate the MODEL column with the full polarized flux
    density model before solving Kcross, D-terms, or position angle tables.

    Args:
        params.ms_path:               Path to the Measurement Set.
        params.field:                 CASA field selection for the polcal source.
        params.workdir:               Existing directory for the generated script.
        params.reffreq_ghz:           Reference frequency in GHz.
        params.calibrator_name:       Catalogue lookup name (defaults to field).
        params.epoch:                 Catalogue epoch (empty → auto-select by obs date).
        params.pol_freq_range_lo_ghz: Lower GHz bound to restrict pol fits.
        params.pol_freq_range_hi_ghz: Upper GHz bound to restrict pol fits.
        params.polindex_deg:          Polynomial degree for polindex (default 3).
        params.polangle_deg:          Polynomial degree for polangle (default 4).
        params.min_chunk_mhz:         Minimum probe-chunk width in MHz (default 32).
        params.execute:               Generate script only (False) or run in-process (True).

    Returns:
        JSON with script_path, calibrator, reffreq_ghz, polindex, polangle,
        polindex_c0 (pol fraction at reffreq), polangle_c0_rad (pol angle in
        radians at reffreq), and — when execute=True — the probed flux_jy/spix.
    """
    return await _run_tool(
        setjy_polcal.run,
        params.ms_path,
        params.field,
        params.workdir,
        params.reffreq_ghz,
        params.calibrator_name or None,
        params.epoch or None,
        params.pol_freq_range_lo_ghz,
        params.pol_freq_range_hi_ghz,
        params.polindex_deg,
        params.polangle_deg,
        params.min_chunk_mhz,
        params.execute,
        spw=params.spw,
    )


@mcp.tool(
    name="ms_apply_initial_rflag",
    description=(
        "Single-pass rflag + tfcrop on residual (CORRECTED − MODEL) for the "
        "post-initial-bandpass RFI clean-up. Requires MODEL populated by setjy."
    ),
    annotations={
        "title": "Apply Initial RFI Flagging on Residuals",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_apply_initial_rflag(params: ApplyInitialRflagInput) -> ToolResult:
    """
    Run rflag + tfcrop on the residual column (CORRECTED − MODEL) in one pass.

    After ms_initial_bandpass populates CORRECTED, this tool flags RFI using
    both rflag and tfcrop on the residual signal in a single atomic
    flagdata(mode='list') call. flagbackup=True saves a versioned copy before flagging.

    Args:
        params.ms_path:      Path to the MS (CORRECTED + MODEL must exist).
        params.workdir:      Existing directory for generated scripts.
        params.field:        REQUIRED. Field(s) whose CORRECTED column is valid at this stage.
                             All-field passes over uncalibrated fields are unsafe (see field docs).
        params.timedevscale: rflag time deviation threshold (default 5.0).
        params.freqdevscale: rflag frequency deviation threshold (default 5.0).
        params.timecutoff:   tfcrop time deviation threshold (default 4.0).
        params.freqcutoff:   tfcrop frequency deviation threshold (default 4.0).
        params.execute:      Generate scripts only (False) or run in-process (True).
        params.skip_no_model: Flag nothing; record initial_rflag as skipped_no_model.

    Returns:
        JSON with script_path, thresholds, and (if execute=True) flags_applied.
    """
    return await _run_tool(
        initial_rflag.run,
        params.ms_path,
        params.workdir,
        params.field,
        params.timedevscale,
        params.freqdevscale,
        params.timecutoff,
        params.freqcutoff,
        params.execute,
        params.skip_no_model,
        debug=params.debug,
        debug_params=params.debug_params,
    )


@mcp.tool(
    name="ms_postcal_flag",
    description=(
        "Post-calibration RFI flagging of CORRECTED_DATA. "
        "Ordered direct flagdata(action='apply') passes: optional residual clip (only on "
        "fields with a real MODEL such as primary calibrators, never a science target; "
        "datacolumn='residual'), then tfcrop + rflag on the kept "
        "SpWs, then a manual flag of the drop-tier SpWs. Field selection accepts names, "
        "wildcards, ids and id ranges; an unmatched token raises."
    ),
    annotations={
        "title": "Post-Calibration RFI Flagging",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_postcal_flag(params: PostcalFlagInput) -> ToolResult:
    """
    Post-calibration RFI flagging on target + phase calibrator CORRECTED.

    Extends flagging to the fields the pre-cal pipeline never cleaned and bakes
    the SpW-triage decision into the FLAG column. Generates postcal_flag.py; runs
    in-process when execute=True. A single flagmanager save captures the pre-flag
    state; the passes run as direct flagdata calls (not mode='list').

    Args:
        params.ms_path:      Path to the MS (CORRECTED on the selected fields).
        params.workdir:      Existing directory for generated scripts.
        params.field:        REQUIRED. Phase cal and/or target with valid CORRECTED.
        params.keep_spw:     SpWs to salvage (tfcrop + rflag). Empty = all.
        params.drop_spw:     Drop-tier SpWs to fully flag. Empty = none.
        params.datacolumn:   Column to flag on (default 'corrected'; 'residual' for a clip).
        params.clip_sigma:   Residual clip in robust sigma (modelled fields only). Default None.
        params.clipmax:      Flat |residual| ceiling (modelled fields only).
        params.floor_spw:    Clean SpWs whose sigma sets the clip floor.
        params.timedevscale/freqdevscale: rflag thresholds (default 5.0).
        params.timecutoff/freqcutoff:     tfcrop thresholds (default 4.0).
        params.execute:      Generate scripts only (False) or run in-process (True).

    Returns:
        JSON with script_path, selections, and (if execute=True) flags_applied.
    """
    return await _run_tool(
        postcal_flag.run,
        params.ms_path,
        params.workdir,
        params.field,
        params.keep_spw,
        params.drop_spw,
        params.datacolumn,
        params.clip_sigma,
        params.clipmax,
        params.floor_spw,
        params.uvrange,
        params.timedevscale,
        params.freqdevscale,
        params.timecutoff,
        params.freqcutoff,
        params.execute,
        debug=params.debug,
        debug_params=params.debug_params,
    )


@mcp.tool(
    name="ms_flag_caltable",
    description=(
        "Autoflag a caltable's solutions (rflag/tfcrop, auto-routed from VisCal type) "
        "to catch RFI-contaminated outliers that passed the solve-time SNR cut, or "
        "flag a named selection with mode='manual'. Run after a table is created, "
        "before it is applied as a prior. Delay (K) tables are refused for autoflag. "
        "Reports flagged fraction before/after."
    ),
    annotations={
        "title": "Flag Calibration Table Solutions",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_flag_caltable(params: FlagCaltableInput) -> ToolResult:
    """
    Autoflag outlier solutions in a calibration table.

    Mode is auto-routed from the VisCal type unless overridden: B→tfcrop,
    G/T/D→rflag, K→refused. A single sigma (default 5.0) maps to the relevant
    flagdata thresholds. The flagged fraction is reported so the caller can
    decide whether to redo the solve (> 30% flagged) versus loosen sigma.

    Args:
        params.caltable_path: Path to the CASA calibration table.
        params.workdir:       Existing directory for the generated script.
        params.sigma:         Threshold scale (default 5.0; 6.0 more conservative).
        params.mode:          'rflag'/'tfcrop'/'manual', or None to auto-route.
        params.datacolumn:    Solution column (default 'CPARAM').
        params.flagbackup:    Save a .flagversions backup first (default True).
        params.min_intervals: Gain tables: min median solution intervals per antenna (default 10).
        params.execute:       Generate script only (False) or run in-process (True).
        params.antenna … params.observation: mode='manual' selection.
        params.reason:        mode='manual': why the solutions are flagged.

    Returns:
        JSON with script_path, viscal_type, resolved mode, and (if execute=True)
        flagged_frac_before/after/delta.
    """
    return await _run_tool(
        flag_caltable.run,
        params.caltable_path,
        params.workdir,
        params.sigma,
        params.mode,
        params.datacolumn,
        params.flagbackup,
        params.min_intervals,
        params.execute,
        reason=params.reason,
        **{k: getattr(params, k) for k in flag_caltable.SELECTION_KEYS},
        debug=params.debug,
        debug_params=params.debug_params,
    )


@mcp.tool(
    name="ms_flag_data",
    description=(
        "Manually flag a named selection of visibilities in an MS "
        "(antenna/spw/field/scan/timerange/correlation/uvrange/intent/observation) "
        "with a required reason. Refuses an empty selection, which would flag the "
        "whole MS. Saves a flag version first; reports the selection's flagged "
        "counts before/after."
    ),
    annotations={
        "title": "Flag Measurement Set Data",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_flag_data(params: FlagDataInput) -> ToolResult:
    """
    Manually flag a named MS selection.

    The caller chooses what to flag from a measurement; the tool applies
    flagdata(mode='manual', flagbackup=True) and reports what changed.

    Args:
        params.ms_path:  Path to the Measurement Set.
        params.workdir:  Existing directory for the generated script.
        params.reason:   Why the data is flagged.
        params.antenna … params.observation: flagdata selection (≥ 1 non-empty).
        params.execute:  Generate script only (False) or run in-process (True).

    Returns:
        JSON with script_path, selection, reason, and (if execute=True)
        selection_flagged_before/after and selection_total.
    """
    return await _run_tool(
        flag_data.run,
        params.ms_path,
        params.workdir,
        params.reason,
        execute=params.execute,
        **{k: getattr(params, k) for k in flag_data.SELECTION_KEYS},
        debug=params.debug,
        debug_params=params.debug_params,
    )


# ---------------------------------------------------------------------------
# Input models — Gaincal / Bandpass / Fluxscale / Applycal
# ---------------------------------------------------------------------------


class GaincalInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    field: str = Field(
        ...,
        description="CASA field selection (e.g. '3C147' or '3C147,J0555+3948').",
        min_length=1,
    )
    spw: str = Field(default="", description="CASA SpW/channel selection (e.g. '0:5~58').")
    caltable: str = Field(..., description="Output caltable path.", min_length=1)
    workdir: str = Field(..., description="Output workdir.", min_length=1)
    gaintype: str = Field(
        default="G",
        description="'G' for complex gains, 'K' for delays, 'KCROSS' for cross-hand delay.",
    )
    calmode: str = Field(
        default="ap",
        description="'p' phase-only, 'a' amp-only, 'ap' amplitude+phase.",
    )
    solint: str = Field(
        default="inf", description="Solution interval ('int', 'inf', or e.g. '60s')."
    )
    combine: str = Field(default="", description="Data axes to combine (e.g. 'scan').")
    refant: str = Field(default="", description="Reference antenna name.")
    minsnr: float = Field(default=3.0, description="Minimum SNR for a valid solution.", gt=0.0)
    minblperant: int = Field(default=4, description="Minimum baselines per antenna.", ge=1)
    solnorm: bool = Field(default=False, description="Normalise solutions to unit amplitude.")
    smodel: list[float] | None = Field(
        default=None,
        description="Scratch model [I, Q, U, V] for gaintype='KCROSS' (default None).",
    )
    gaintable: list[str] = Field(default_factory=list, description="Prior caltables to apply.")
    interp: list[str] = Field(default_factory=list, description="Interpolation mode per gaintable.")
    spwmap: list[list[int]] = Field(
        default_factory=list,
        description="Optional per-prior-table SPW map (e.g. [[], [0,0,0,0]]).",
    )
    gainfield: list[str] = Field(
        default_factory=list,
        description="Optional per-prior-table field selection aligned to gaintable.",
    )
    parang: bool = Field(default=True, description="Apply parallactic angle correction.")
    target_fields: str = Field(
        default="",
        description="Science-target fields for SpW-coverage check (required on calibrator-only MS).",
    )
    uvrange: str = Field(
        default="",
        description="UV range for all fields; '' = all baselines.",
    )
    uvrange_by_field: dict[str, str] = Field(
        default_factory=dict,
        description="{field: uvrange} (ms_field_list warnings); others: all baselines.",
    )
    execute: bool = Field(
        default=False,
        description="False writes script; True runs in-process.",
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


class BandpassInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    field: str = Field(
        ..., description="CASA field selection for the bandpass calibrator.", min_length=1
    )
    spw: str = Field(default="", description="CASA SpW selection (empty = all).")
    caltable: str = Field(..., description="Output caltable path.", min_length=1)
    workdir: str = Field(..., description="Output workdir.", min_length=1)
    solint: str = Field(default="inf", description="Solution interval (default 'inf').")
    combine: str = Field(default="scan", description="Data axes to combine (default 'scan').")
    refant: str = Field(default="", description="Reference antenna name.")
    minsnr: float = Field(default=3.0, description="Minimum SNR threshold.", gt=0.0)
    minblperant: int = Field(default=4, description="Minimum baselines per antenna.", ge=1)
    fillgaps: int = Field(
        default=0,
        description=(
            "Fill flagged channels up to this width by interpolation. "
            "Default 0 (no filling) for the final bandpass. "
            "Use 62 only for the initial coarse bandpass (ms_initial_bandpass)."
        ),
        ge=0,
    )
    solnorm: bool = Field(default=False, description="Normalise solutions to unit amplitude.")
    gaintable: list[str] = Field(default_factory=list, description="Prior caltables to apply.")
    interp: list[str] = Field(default_factory=list, description="Interpolation mode per gaintable.")
    parang: bool = Field(default=True, description="Apply parallactic angle correction.")
    target_fields: str = Field(
        default="",
        description="Target fields for SpW-coverage check (empty infers from intents).",
    )
    uvrange: str = Field(
        default="",
        description=(
            "UV range; '' = all baselines. Resolved calibrator: the uvrange in its "
            "ms_field_list warning."
        ),
    )
    execute: bool = Field(
        default=False,
        description="False writes script; True runs in-process.",
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


class FluxscaleInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    caltable: str = Field(
        ...,
        description="Input gain table containing solutions for all calibrators.",
        min_length=1,
    )
    fluxtable: str = Field(
        ..., description="Output path for the flux-scaled gain table.", min_length=1
    )
    reference: str = Field(
        ..., description="Field name of the primary flux calibrator.", min_length=1
    )
    transfer: list[str] = Field(
        ...,
        description="List of field names whose flux densities are to be derived.",
        min_length=1,
    )
    workdir: str = Field(..., description="Output workdir.", min_length=1)
    incremental: bool = Field(
        default=False,
        description=(
            "If False (default), fluxtable replaces caltable at applycal. "
            "If True, fluxtable is used in addition to caltable."
        ),
    )
    execute: bool = Field(
        default=False,
        description="False writes script; True runs in-process.",
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()


class ApplycalInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    field: str = Field(
        ..., description="CASA field selection to apply calibration to.", min_length=1
    )
    gaintable: list[str] = Field(
        ...,
        description=(
            "Ordered non-empty list of caltable paths to apply "
            "(empty gaintable is rejected to prevent unintended parang rotation; "
            "for pre-calibrated MSs with visibilities in DATA, pass datacolumn='data' to ms_tclean)."
        ),
    )
    workdir: str = Field(..., description="Output workdir.", min_length=1)
    gainfield: list[str] = Field(
        default_factory=list,
        description="Per-table field selection (default: all solutions in each table).",
    )
    interp: list[str] = Field(
        default_factory=list,
        description="Per-table interpolation ('nearest', 'linear', 'nearest,nearestflag').",
    )
    spwmap: list[list[int]] = Field(
        default_factory=list,
        description="Optional per-table SPW map aligned to gaintable.",
    )
    calwt: bool = Field(
        default=False,
        description="Calibrate weights (default False).",
    )
    applymode: str = Field(
        default="calflag",
        description="'calflag' (default), 'calonly', or 'calflagstrict'.",
    )
    parang: bool = Field(default=True, description="Apply parallactic angle correction.")
    flagbackup: bool = Field(
        default=True,
        description="Save a flag backup before applying (default True).",
    )
    execute: bool = Field(
        default=False,
        description="False writes script; True runs in-process.",
    )
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()

    @field_validator("gaintable")
    @classmethod
    def _require_non_empty_gaintable(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError(
                "gaintable is empty: do not call ms_applycal with no calibration tables "
                "(parang=True would rotate parallactic angle without gain calibration; "
                "if imaging a pre-calibrated MS with calibrated visibilities in DATA, "
                "pass datacolumn='data' to ms_tclean instead)."
            )
        return v


# ---------------------------------------------------------------------------
# Tools — Gaincal / Bandpass / Fluxscale / Applycal
# ---------------------------------------------------------------------------


@mcp.tool(
    name="ms_gaincal",
    description=(
        "Solve antenna-based gains. gaintype: 'G' (complex gain), 'K' (delay), "
        "'KCROSS' (cross-hand delay). calmode: 'p'/'a'/'ap'. Writes caltable; "
        "use ms_fluxscale or ms_applycal next."
    ),
    annotations={
        "title": "Gain Calibration",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_gaincal(params: GaincalInput) -> ToolResult:
    """
    Solve for antenna-based gain calibration solutions.

    Covers three use cases via gaintype and calmode:
      gaintype='K'             → delay solutions (one per antenna per SPW)
      gaintype='G', calmode='p'  → phase-only (initial phase prior to bandpass)
      gaintype='G', calmode='ap' → amplitude+phase (final gain calibration)

    Always sets parang=True. Writes a self-contained script to workdir when
    execute=False (default). Hard fails if the caltable is not produced.

    Args:
        params.ms_path:      Path to the Measurement Set.
        params.field:        CASA field selection (all cal fields for gain solve).
        params.spw:          SpW/channel selection.
        params.caltable:     Output caltable path.
        params.workdir:      Existing directory for script output.
        params.gaintype:     'G' or 'K'.
        params.calmode:      'p', 'a', or 'ap'.
        params.solint:       Solution interval.
        params.combine:      Data axes to combine (use 'scan' for delay solve).
        params.refant:       Reference antenna.
        params.gaintable:    Prior caltables to apply on-the-fly.
        params.interp:       Interpolation mode per gaintable.
        params.uvrange:      UV range for the solve (empty = all baselines).
        params.uvrange_by_field: UV range per field name; other fields use all baselines.
        params.execute:      Generate script only (False) or run in-process (True).

    Returns:
        JSON with script_path, caltable, gaintype, calmode, solint, refant.
    """
    return await _run_tool(
        gaincal.run,
        params.ms_path,
        params.field,
        params.spw,
        params.caltable,
        params.workdir,
        params.gaintype,
        params.calmode,
        params.solint,
        params.combine,
        params.refant,
        params.minsnr,
        params.minblperant,
        params.solnorm,
        params.gaintable,
        params.interp,
        params.spwmap or None,
        params.parang,
        params.smodel,
        params.target_fields,
        params.execute,
        gainfield=params.gainfield or None,
        uvrange=params.uvrange,
        uvrange_by_field=params.uvrange_by_field or None,
        debug=params.debug,
        debug_params=params.debug_params,
    )


@mcp.tool(
    name="ms_polcal",
    description=(
        "Polarization solve. Call ms_pol_cal_conditions first for field and poltype "
        "('Df' strictly on leakage_zero_pol, 'Df+QU' on circular-basis polarized/unknown-pol "
        "candidates with >=3 scans and >=30 deg PA spread, 'Xf' on pol_angle_calibrator). "
        "Xf requires ms_setjy_polcal first."
    ),
    annotations={
        "title": "Polarisation Calibration",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_polcal(params: PolcalInput) -> ToolResult:
    """
    Solve for polarisation calibration solutions.

    Supports three poltype modes:
      poltype='Df'    → D-term leakage calibration
      poltype='Df+QU' → D-term leakage + source Q,U (both unknowns solved together)
      poltype='Xf'    → Position angle calibration

    Args:
        params.ms_path:      Path to the Measurement Set.
        params.field:        CASA field selection for calibrator.
        params.caltable:     Output caltable path.
        params.workdir:      Existing directory for script output.
        params.poltype:      'Df', 'Df+QU', or 'Xf'.
        params.solint:       Solution interval (default 'inf').
        params.combine:      Data axes to combine (default 'scan').
        params.refant:       Reference antenna.
        params.gaintable:    Prior caltables to apply on-the-fly.
        params.interp:       Interpolation mode per gaintable.
        params.parang:       Apply parallactic angle correction (critical for polcal).
        params.execute:      Generate script only (False) or run in-process (True).

    Returns:
        JSON with script_path, caltable, poltype, field, solint, combine, refant.
    """
    return await _run_tool(
        polcal.run,
        params.ms_path,
        params.field,
        params.caltable,
        params.workdir,
        params.poltype,
        params.solint,
        params.combine,
        params.refant,
        params.gaintable or None,
        params.interp or None,
        params.spwmap or None,
        params.parang,
        params.target_fields,
        params.execute,
        gainfield=params.gainfield or None,
        debug=params.debug,
        debug_params=params.debug_params,
    )


@mcp.tool(
    name="ms_bandpass",
    description=(
        "Final bandpass solve after RFI flagging is complete. "
        "Distinct from ms_initial_bandpass. Applies priors (K + G0) on-the-fly via gaintable."
    ),
    annotations={
        "title": "Bandpass Calibration",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_bandpass(params: BandpassInput) -> ToolResult:
    """
    Solve for the complex bandpass calibration (channel-by-channel gains).

    This is the final bandpass solve run after RFI flagging is complete.
    Distinct from ms_initial_bandpass which is used to generate CORRECTED
    for rflag. Use gaintable to apply the prior delay (K) and initial
    phase (G0) solutions on-the-fly during the solve.

    Args:
        params.ms_path:      Path to the Measurement Set.
        params.field:        Bandpass calibrator field selection.
        params.spw:          SpW selection (empty = all).
        params.caltable:     Output caltable path.
        params.workdir:      Existing directory for script output.
        params.solint:       Solution interval (default 'inf').
        params.combine:      Data axes to combine (default 'scan').
        params.refant:       Reference antenna.
        params.fillgaps:     Fill flagged channels up to this width (default 0).
        params.gaintable:    Prior caltables (include G0 and K).
        params.interp:       Interpolation mode per gaintable.
        params.uvrange:      UV range for the solve (empty = all baselines).
        params.execute:      Generate script only (False) or run in-process (True).

    Returns:
        JSON with script_path, caltable, solint, combine, refant, fillgaps.
    """
    return await _run_tool(
        bandpass.run,
        params.ms_path,
        params.field,
        params.spw,
        params.caltable,
        params.workdir,
        params.solint,
        params.combine,
        params.refant,
        params.minsnr,
        params.minblperant,
        params.fillgaps,
        params.solnorm,
        params.gaintable,
        params.interp,
        params.parang,
        params.target_fields,
        params.execute,
        uvrange=params.uvrange,
        debug=params.debug,
        debug_params=params.debug_params,
    )


@mcp.tool(
    name="ms_fluxscale",
    description=(
        "Bootstrap flux scale from primary to secondary calibrators. "
        "Produces fluxtable for ms_applycal. Do not pass the input gain table to applycal."
    ),
    annotations={
        "title": "Flux Scale Bootstrap",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_fluxscale(params: FluxscaleInput) -> ToolResult:
    """
    Bootstrap the flux density scale from a primary to secondary calibrators.

    Reads the gain table produced by ms_gaincal (containing solutions for all
    calibrator fields), computes the amplitude ratio between reference and
    transfer fields, and writes a new fluxtable with properly-scaled solutions.
    Use the fluxtable (not the original gain table) in ms_applycal.

    Args:
        params.ms_path:    Path to the Measurement Set.
        params.caltable:   Input gain table with all calibrator solutions.
        params.fluxtable:  Output flux-scaled gain table path.
        params.reference:  Primary flux calibrator field name.
        params.transfer:   Secondary calibrator field names to rescale.
        params.workdir:    Existing directory for script output.
        params.incremental: If False (default), fluxtable replaces caltable.
        params.execute:    Generate script only (False) or run in-process (True).

    Returns:
        JSON with script_path, fluxtable, derived_flux_jy per field per SPW.
    """
    return await _run_tool(
        fluxscale.run,
        params.ms_path,
        params.caltable,
        params.fluxtable,
        params.reference,
        params.transfer,
        params.workdir,
        params.incremental,
        params.execute,
        debug=params.debug,
        debug_params=params.debug_params,
    )


@mcp.tool(
    name="ms_applycal",
    description=(
        "Apply calibration tables to a field and populate CORRECTED_DATA. "
        "Default applymode='calflag' flags data whose solutions are flagged rather "
        "than passing it through uncalibrated. calwt=False is correct for VLA."
    ),
    annotations={
        "title": "Apply Calibration",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_applycal(params: ApplycalInput) -> ToolResult:
    """
    Apply calibration tables to a field and write CORRECTED_DATA.

    Call once per field category with appropriate gainfield and interp:
      Flux cal:   gainfield=[..., flux_field],  interp=[..., 'nearest']
      Phase cal:  gainfield=[..., phase_field], interp=[..., 'nearest']
      Target:     gainfield=[..., phase_field], interp=[..., 'linear']

    Uses applymode='calflag' by default: data whose solutions are flagged is
    flagged, not copied into CORRECTED uncalibrated. 'calonly' is for interim
    applies inside a flagging loop. 'calflagstrict' also flags SpWs with no
    calibration in one or more tables.
    Set calwt=False for VLA data.

    Args:
        params.ms_path:    Path to the Measurement Set.
        params.field:      Field to apply calibration to.
        params.gaintable:  Ordered list of caltables (priorcals + K + B + fluxtable).
        params.workdir:    Existing directory for script output.
        params.gainfield:  Per-table field selection for solution rows.
        params.interp:     Per-table interpolation mode.
        params.calwt:      Calibrate weights (default False for VLA).
        params.applymode:  'calflag' (default), 'calonly', or 'calflagstrict'.
        params.parang:     Parallactic angle correction (default True).
        params.flagbackup: Save flag backup first (default True).
        params.execute:    Generate script only (False) or run in-process (True).

    Returns:
        JSON with script_path, corrected_written, field, n_tables, applymode.
    """
    return await _run_tool(
        applycal.run,
        params.ms_path,
        params.field,
        params.gaintable,
        params.workdir,
        params.gainfield or None,
        params.interp or None,
        params.spwmap or None,
        params.calwt,
        params.applymode,
        params.parang,
        params.flagbackup,
        params.execute,
        debug=params.debug,
        debug_params=params.debug_params,
    )


# ---------------------------------------------------------------------------
# Input model — Tclean
# ---------------------------------------------------------------------------


class TcleanInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="Path to Measurement Set.", min_length=1)
    imagename: str = Field(
        ..., description="Output image prefix inside workdir (no suffix).", min_length=1
    )
    field: str = Field(..., description="CASA target field selection.", min_length=1)
    workdir: str = Field(
        ..., description="Existing directory for script and outputs.", min_length=1
    )
    spw: str = Field(default="", description="CASA SpW selection (empty = all).")
    stokes: str = Field(default="I", description="Stokes parameter(s), e.g. 'I', 'IQUV'.")
    specmode: str = Field(default="mfs", description="'mfs' (default), 'cube', or 'mvc'.")
    deconvolver: str = Field(
        default="hogbom",
        description="'hogbom' (default), 'mtmfs', 'multiscale', or 'asp'.",
    )
    scales: list[int] | None = Field(
        default=None,
        description="Multiscale pixel scales (e.g. [0, 5, 15]) for multiscale/mtmfs.",
    )
    nterms: int | None = Field(
        default=None,
        description="Taylor terms for mtmfs (e.g. 2; omit for hogbom).",
        ge=1,
    )
    gridder: str = Field(
        default="standard",
        description="'standard', 'wproject', 'mosaic', 'awproject', or 'awp2'.",
    )
    wprojplanes: int | None = Field(
        default=None,
        description="W-projection planes for wproject/awp2.",
        ge=1,
    )
    cfcache: str | None = Field(default=None, description="CF cache path for awproject.")
    cell: str = Field(default="1.0arcsec", description="Pixel size, e.g. '2.5arcsec'.")
    imsize: list[int] = Field(
        default_factory=lambda: [512, 512],
        description="Image dimensions [nx, ny].",
        min_length=2,
        max_length=2,
    )
    weighting: str = Field(
        default="briggs", description="'briggs' (default), 'natural', or 'uniform'."
    )
    robust: float = Field(default=0.5, description="Briggs robust in [-2, 2].", ge=-2.0, le=2.0)
    niter: int = Field(default=50000, description="Max clean iterations (0 = dirty).", ge=0)
    threshold: str = Field(default="1.0mJy", description="Clean threshold, e.g. '0.5mJy'.")
    savemodel: str = Field(
        default="modelcolumn",
        description="'modelcolumn' (default) or 'none'.",
    )
    pblimit: float = Field(
        default=-0.1,
        description="Primary-beam cutoff (default -0.1). Negative keeps pixels outside the cutoff in the image; positive blanks them, so ms_image_stats cannot measure the outer beam. The imaging skill uses -0.01 on mosaics.",
    )
    pbmask: float | None = Field(
        default=None, description="Clean mask PB level when usemask='pb' (None uses abs(pblimit))."
    )
    usemask: Literal["pb", "user"] = Field(
        default="pb",
        description="Masking mode: 'pb' (default) or 'user' with an external/PyBDSF mask path. ('auto-multithresh' is intentionally disallowed.)",
    )
    mask: str | None = Field(
        default=None,
        description="CASA mask image path or region string (required when usemask='user').",
    )
    nsigma: float | None = Field(
        default=None,
        description="Optional residual-MAD stopping threshold (e.g. 3.0--5.0); prevents cleaning unmasked noise on dynamic-range-limited mosaics.",
        ge=0.0,
    )
    nchan: int | None = Field(
        default=None, description="Cube output channels (specmode='cube').", ge=1
    )
    start: str | None = Field(
        default=None, description="Cube start channel/freq (specmode='cube')."
    )
    width: str | None = Field(default=None, description="Cube channel width (specmode='cube').")
    outframe: str | None = Field(default=None, description="Cube spectral frame, e.g. 'LSRK'.")
    phasecenter: int | str = Field(
        default="",
        description=(
            "Optional phase center: integer field ID, field name (converted to int field ID "
            "for CASA), or J2000 direction string (e.g. 'J2000 HHhMMmSS.SSs +DDdMMmSS.Ss'; "
            "never ':' in Declination or 'FK5')."
        ),
    )
    psfphasecenter: int | str = Field(
        default="",
        description=(
            "Optional PSF phase center for mosaic/wide-field imaging: integer field ID, "
            "field name (converted to int field ID for CASA), or J2000 direction string."
        ),
    )
    outlierfile: str = Field(
        default="",
        description="Optional path to a CASA outlier-field definition file.",
    )
    allow_geometry_override: bool = Field(
        default=False,
        description="Downgrade undersized mosaic FOV and strict Nyquist (< 2.0 px/beam) hard errors to warnings.",
    )
    datacolumn: Literal["corrected", "data"] = Field(
        default="corrected",
        description=(
            "Visibility column to image: 'corrected' (default, after ms_applycal) or "
            "'data' (for pre-calibrated split MSs whose calibrated visibilities live in DATA)."
        ),
    )
    execute: bool = Field(default=False, description="False writes script; True runs in-process.")
    debug: bool = _debug_field()
    debug_params: dict[str, dict[str, Any]] = _debug_params_field()

    @field_validator("phasecenter", "psfphasecenter", mode="before")
    @classmethod
    def _reject_bool_phasecenter(cls, v: Any) -> Any:
        if isinstance(v, bool):
            raise ValueError(
                "phasecenter/psfphasecenter must be an int field ID or string, not bool."
            )
        return v


# ---------------------------------------------------------------------------
# Tool — Tclean
# ---------------------------------------------------------------------------


@mcp.tool(
    name="ms_tclean",
    description=(
        "First-pass imaging: generate (or execute) a tclean script. "
        "Follow 11-imaging.md (derive cell/imsize/gridder/threshold from "
        "ms_baseline_lengths + ms_radiometer_estimate; use ms_make_mask for masked "
        "continuum cleaning). pbcor=True always. savemodel='modelcolumn' for self-cal."
    ),
    annotations={
        "title": "First-Pass Imaging",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_tclean(params: TcleanInput) -> ToolResult:
    """
    Generate (and optionally execute) a first-pass tclean imaging script.

    Validates that CORRECTED_DATA exists in the MS. Before imaging targets,
    verify target spectrum cleanliness with ms_spw_amp_severity
    (chan_diff_std_over_mad; spw_rms_ratio is a secondary diagnostic) and flag
    target RFI first if elevated. Use skill 11-imaging.md to derive parameters (use nsigma=5.0 on
    initial unmasked usemask='pb' mtmfs mosaics, then switch to usemask='user'
    with ms_make_mask inside pb_level=0.1; verify .model positivity and handle
    offending outer-PB sources via phasecal inclusion, outlierfile, or standard-
    gridder baby peeling). Never accept a non-converged run (stopcode=1, 5, or 6); stopcode=7 (zero mask)
    is not retried: stop and report.

    pbcor=True is always set internally. The generated script cleans up
    any existing image products for this imagename before running, making
    it safely re-runnable.

    Args:
        params.ms_path:     Path to the full MS (not calibrators.ms).
        params.imagename:   Base path for image output (no suffix).
        params.field:       CASA field selection for science target(s).
        params.workdir:     Existing directory for the generated script.
        params.spw:         CASA SPW selection (default '' = all SPWs).
        params.stokes:      Stokes products (default 'I').
        params.specmode:    'mfs', 'cube', or 'mvc'.
        params.nchan/start/width/outframe: frequency-cube channelization
                            (specmode='cube' only; ignored otherwise).
        params.deconvolver: 'hogbom', 'mtmfs', 'multiscale' or 'asp'.
        params.scales:      Multiscale scales in pixels (multiscale/mtmfs).
        params.nterms:      Taylor terms (pass 2 for mtmfs; omit for hogbom).
        params.gridder:     'standard', 'wproject', 'mosaic', 'awproject' or 'awp2'.
        params.wprojplanes: W-projection planes (omit if Fresnel >= 0.9).
        params.cell:        Cell size string.
        params.imsize:      Image size [nx, ny].
        params.weighting:   UV weighting (default 'briggs').
        params.robust:      Briggs robust (default 0.5).
        params.niter:       Max iterations (default 50000).
        params.threshold:   Clean stopping threshold.
        params.savemodel:   'modelcolumn' for self-cal readiness (default).
        params.execute:     Generate script (False) or run in-process (True).

    Returns:
        JSON with script_path, imagename, and completed flag.
    """
    return await _run_tool(
        tclean.run,
        params.ms_path,
        params.imagename,
        params.field,
        params.workdir,
        spw=params.spw,
        stokes=params.stokes,
        specmode=params.specmode,
        deconvolver=params.deconvolver,
        nterms=params.nterms,
        gridder=params.gridder,
        wprojplanes=params.wprojplanes,
        cfcache=params.cfcache,
        cell=params.cell,
        imsize=params.imsize,
        weighting=params.weighting,
        robust=params.robust,
        niter=params.niter,
        threshold=params.threshold,
        savemodel=params.savemodel,
        pblimit=params.pblimit,
        pbmask=params.pbmask,
        usemask=params.usemask,
        mask=params.mask,
        nsigma=params.nsigma,
        nchan=params.nchan,
        start=params.start,
        width=params.width,
        outframe=params.outframe,
        scales=params.scales,
        phasecenter=params.phasecenter,
        psfphasecenter=params.psfphasecenter,
        outlierfile=params.outlierfile,
        allow_geometry_override=params.allow_geometry_override,
        datacolumn=params.datacolumn,
        execute=params.execute,
        debug=params.debug,
        debug_params=params.debug_params,
    )


class MakeMaskInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    image_path: str = Field(
        ..., description="Path to flat-noise CASA .image (or .image.tt0).", min_length=1
    )
    mask_path: str = Field(
        ..., description="Output path for native CASA .mask image inside workdir.", min_length=1
    )
    workdir: str = Field(..., description="Existing working directory.", min_length=1)
    pb_path: str | None = Field(
        default=None, description="Optional companion .pb image (auto-inferred if omitted)."
    )
    pb_level: float = Field(
        default=0.1,
        description="Primary-beam cutoff (default 0.1); pixels with PB < pb_level are blanked.",
        ge=0.0,
        lt=1.0,
    )
    prior_mask: str | None = Field(
        default=None,
        description="Optional previous CASA .mask image to union (OR) with new PyBDSF islands.",
    )
    thresh_isl: float = Field(
        default=3.0, description="PyBDSF island boundary threshold in sigma (default 3.0).", gt=0.0
    )
    thresh_pix: float = Field(
        default=5.0, description="PyBDSF peak threshold in sigma (default 5.0).", gt=0.0
    )
    atrous_do: bool = Field(
        default=False, description="Enable PyBDSF wavelet decomposition for diffuse emission."
    )
    adaptive_rms_box: bool = Field(
        default=False, description="Enable PyBDSF adaptive local RMS box."
    )
    png_path: str | None = Field(
        default=None, description="Optional diagnostic overlay PNG path inside workdir."
    )
    execute: bool = Field(
        default=False,
        description="False (default) writes script; True builds the native CASA .mask in-process (~0.5 s).",
    )


@mcp.tool(
    name="ms_make_mask",
    description=(
        "Generate a native CASA .mask image from a flat-noise .image (Stokes I or 4-Stokes "
        "IQUV) using PyBDSF island detection on the Stokes I plane (stop_at='isl', PB-blanked "
        "to avoid unblanked corner bias) and broadcasting to the image's Stokes shape. Supports "
        "iterative mask updates via prior_mask (logical OR) and optional overlay PNG. "
        "Pass the resulting .mask to ms_tclean(usemask='user', mask=...)."
    ),
    annotations={
        "title": "PyBDSF CASA Mask Generation",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_make_mask(params: MakeMaskInput) -> ToolResult:
    """Build a native CASA .mask image via PyBDSF island detection."""
    return await _run_tool(
        make_mask.run,
        params.image_path,
        params.mask_path,
        params.workdir,
        pb_path=params.pb_path,
        pb_level=params.pb_level,
        prior_mask=params.prior_mask,
        thresh_isl=params.thresh_isl,
        thresh_pix=params.thresh_pix,
        atrous_do=params.atrous_do,
        adaptive_rms_box=params.adaptive_rms_box,
        png_path=params.png_path,
        execute=params.execute,
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


class CasaTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str = Field(..., description="CASA task name, e.g. 'statwt'.", min_length=1)
    params: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Task parameters by name (ms_casa_task_spec lists them). Checked against the "
            "CASA task schemas."
        ),
    )
    workdir: str = Field(
        ..., description="Existing directory for the script, outputs and result file.", min_length=1
    )
    execute: bool = Field(
        default=False,
        description="If False (default), write the script and return. If True, run in-process.",
    )


@mcp.tool(
    name="ms_casa_task",
    description=(
        "Run a CASA task that has no dedicated tool: casatasks.<task>(**params). Refuses a "
        "task a dedicated tool wraps. Outputs must be inside workdir and not an MS; an "
        "existing output caltable is archived to .attemptN. Writes a script (default); "
        "the task's return value goes to <script>.result.json."
    ),
    annotations={
        "title": "Generic CASA Task",
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_casa_task(params: CasaTaskInput) -> ToolResult:
    """Run (or script) one unwrapped CASA task through the generic guard."""
    from ms_modify import casa_task as _ct

    return await _run_tool(
        _ct.run,
        task=params.task,
        params=params.params,
        workdir=params.workdir,
        execute=params.execute,
        _lock_path=_ct.lock_paths(params.params, params.workdir),
        _label=f"ms_casa_task.{params.task}",
    )


class CasaToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str = Field(..., description="casatools method, e.g. 'open', 'getcol'.", min_length=1)
    args: dict[str, Any] = Field(
        default_factory=dict, description="Keyword arguments (ms_casa_tool_spec shows them)."
    )


class CasaToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str = Field(default="table", description="casatools class. Only 'table' in this version.")
    calls: list[CasaToolCall] = Field(
        ...,
        min_length=1,
        description=(
            "Calls run in order on ONE instance, e.g. open, getcol, close. The whole list is "
            "checked before anything runs."
        ),
    )
    workdir: str = Field(
        ..., description="Existing directory for results, spilled arrays and copies.", min_length=1
    )
    allow_write: bool = Field(
        default=False,
        description=(
            "Default False: read-only methods only, every open is nomodify=True. True allows "
            "copy-tier methods (make a copy inside workdir) and edit-tier methods on a copy "
            "made by this tool. The source MS can never be edited."
        ),
    )
    inline_max_elements: int = Field(
        default=0,
        ge=0,
        description=(
            "Largest numpy array returned inline. Default 0: every array is written to a "
            ".npy in workdir and returned as path, shape and dtype."
        ),
    )


@mcp.tool(
    name="ms_casa_tool",
    description=(
        "Call casatools methods (v1: table) on one instance, for debugging: open, read, "
        "close. Read-only by default. With allow_write=True, make a deep copy inside workdir "
        "and edit that copy; the source MS cannot be edited. The instance is closed even on "
        "error. The call list is checked first; results go to casa_tool_<n>.json."
    ),
    annotations={
        "title": "Direct casatools Call",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def ms_casa_tool(params: CasaToolInput) -> ToolResult:
    """Run a checked sequence of casatools calls."""
    from ms_modify import casa_tool as _ctl

    return await _run_tool(
        _ctl.run,
        tool=params.tool,
        calls=[c.model_dump() for c in params.calls],
        workdir=params.workdir,
        allow_write=params.allow_write,
        inline_max_elements=params.inline_max_elements,
        _lock_path=params.workdir,
    )


strip_schema_titles(mcp)


def main() -> None:
    init_server_logging("ms-modify")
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
