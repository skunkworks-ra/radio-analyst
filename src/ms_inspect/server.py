"""
server.py — radio_ms_mcp FastMCP entry point

Registers all 12 Phase 1 tools (Layer 1 + Layer 2) with FastMCP.
Transport is selected via RADIO_MCP_TRANSPORT environment variable:

    RADIO_MCP_TRANSPORT=stdio  (default) — for Claude Desktop / local use
    RADIO_MCP_TRANSPORT=http             — for HPC / remote access
    RADIO_MCP_PORT=8000                  — HTTP port (default 8000)

All tools follow the contract defined in design_docs/DESIGN.md §7:
- Return a standard JSON envelope (status, completeness_summary, data, warnings, provenance)
- Raise typed exceptions from exceptions.py on hard failures
- Never interpret, suggest, or chain — that is the Skill's job
"""

from __future__ import annotations

import json
import os
from typing import Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field

from ms_inspect import __version__
from ms_inspect.tools import (
    antenna_amp_stats,
    antennas,
    calsol_plot,
    calsol_plot_library,
    calsol_stats,
    calsol_stats_detail,
    caltables,
    corrected_stats,
    fields,
    flag_summary,
    flags,
    geometry,
    image_stats,
    observation,
    online_flags,
    pol_cal_conditions,
    priorcals_check,
    radiometer_estimate,
    refant,
    residual_stats,
    rfi,
    scans,
    shadowing,
    spectral,
    spw_amp_severity,
    verify_import,
    verify_model,
    vis_amp_time_stats,
    workflow_status,
)
from ms_inspect.util import casa_task_index as _cti
from ms_inspect.util import phase_cal_catalog as _pcc
from ms_inspect.util.dispatch import (
    CASA_LOG_NOTE,
    TOOL_AUTHORITY_NOTE,
    ToolResult,
    envelope_result,
    path_lock,
    run_tool,
    strip_schema_titles,
)
from ms_inspect.util.formatting import (
    field as fmt_field,
)
from ms_inspect.util.formatting import (
    response_envelope,
    wire_envelope,
)
from ms_inspect.util.logs import init_server_logging

# ---------------------------------------------------------------------------
# Server initialisation
# ---------------------------------------------------------------------------
_mcp_host = os.environ.get("RADIO_MCP_HOST", "127.0.0.1")
_mcp_port = int(os.environ.get("RADIO_MCP_PORT", "8000"))

mcp = FastMCP(
    "radio_ms_mcp",
    instructions=(
        "Radio interferometric Measurement Set inspector (Phase 1 — Layer 1 & 2). "
        "Tools return structured measurements — no interpretation. "
        "Consult the SKILL.md document for interferometrist reasoning guidance. "
        f"{TOOL_AUTHORITY_NOTE}"
        f"{CASA_LOG_NOTE}"
        f"Version: {__version__}"
    ),
    host=_mcp_host,
    port=_mcp_port,
)


# ---------------------------------------------------------------------------
# Input models
# ---------------------------------------------------------------------------


class MSPathInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)


class MSWorkdirInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    workdir: str = Field(
        default="",
        description="Workdir for sidecars/.",
    )


class ElevationInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    threshold_deg: float = Field(
        default=20.0,
        description="Elevation warning threshold in deg (default 20).",
        ge=0.0,
        le=90.0,
    )
    workdir: str = Field(
        default="",
        description="Workdir for sidecars/.",
    )


class ShadowingInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    tolerance_m: float = Field(
        default=0.0,
        description=(
            "Shadowing tolerance in metres. 0.0 = strict (any overlap counts). "
            "Positive values require the antenna to be shadowed by more than "
            "tolerance_m before it is reported."
        ),
        ge=0.0,
    )


class PolCalConditionsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    spw: str = Field(
        default="",
        description="Whole-SpW CASA selection ('' = all; ':' rejected).",
    )


class RefAntInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    field: str = Field(
        default="",
        description="CASA field selection for flagging heuristic ('' = all).",
    )
    spw: str = Field(
        default="",
        description="CASA SpW selection for flagging heuristic ('' = all).",
    )
    use_geometry: bool = Field(
        default=True,
        description="Score antennas by distance from array centre.",
    )
    use_flagging: bool = Field(
        default=True,
        description="Score antennas by unflagged data fraction.",
    )


class VerifyCaltablesInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="Path to Measurement Set (for provenance).", min_length=1)
    init_gain_table: str = Field(..., description="Path to init_gain.g caltable.", min_length=1)
    bp_table: str = Field(..., description="Path to BP0.b caltable.", min_length=1)


class RfiChannelStatsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    flag_threshold: float = Field(
        default=0.5,
        description="Channel flag fraction threshold (0–1) above which a channel is 'bad' (default 0.5).",
        ge=0.0,
        le=1.0,
    )
    min_bad_chan_run: int = Field(
        default=1,
        description="Minimum contiguous bad channels to report as a range (default 1).",
        ge=1,
    )


class SpwAmpSeverityInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    datacolumn: str = Field(
        default="CORRECTED_DATA",
        description="'CORRECTED_DATA' (default), 'DATA', 'MODEL_DATA', or 'residual'.",
    )
    field: str = Field(
        default="",
        description="CASA field selection (empty = all fields).",
    )
    spw: str = Field(
        default="",
        description="CASA SpW id/range selection (empty = all SpWs), e.g. '2~5,8,16~17'.",
    )
    sigma: float = Field(
        default=5.0,
        description="Threshold scale band_floor + sigma*robust_sigma.",
        gt=0.0,
    )
    max_samples_per_chan: int = Field(
        default=5000,
        description="Reservoir sample size per channel.",
        ge=100,
    )
    row_chunk: int = Field(
        default=20_000,
        description="Rows read per block.",
        ge=1000,
    )
    max_per_chan_records: int = Field(
        default=128,
        description="Max inline per-channel records when include_per_chan=True (0 = unlimited).",
        ge=0,
    )
    include_per_chan: bool = Field(
        default=False,
        description="True inlines per_chan up to max_per_chan_records; False offloads to sidecar.",
    )
    workdir: str = Field(
        default="",
        description="Workdir for sidecars/.",
    )


class FlagSummaryInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    field: str = Field(default="", description="CASA field selection (empty = all).")
    spw: str = Field(default="", description="CASA SpW selection (empty = all).")
    include_per_scan: bool = Field(
        default=False,
        description=(
            "If True, include the full per-scan flag list. Default False returns a "
            "compact scan summary (min/max/mean + fully-flagged scan IDs only). "
            "Use True only when diagnosing a specific scan-level problem."
        ),
    )


class AntennaFlagFractionInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    verbosity: str = Field(
        default="full",
        description="'full' (default) or 'compact'. Compact strips field() wrappers on per-antenna records.",
    )
    n_workers: int | None = Field(
        default=None,
        description=(
            "Worker count for parallel FLAG reads. If omitted, computed adaptively "
            "from row count (call ms_flag_preflight first to get the recommendation). "
            "Pass 1 to force single-process."
        ),
        ge=1,
        le=8,
    )


class OnlineFlagStatsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    flag_file: str = Field(
        ...,
        description="Path to the .flagonline.txt file produced by importasdm.",
        min_length=1,
    )


class VerifyImportInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="Expected path to the output MS directory.", min_length=1)
    online_flag_file: str = Field(
        ...,
        description="Expected path to the .flagonline.txt file.",
        min_length=1,
    )


class VerifyPriorcalsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(
        ...,
        description="MS path (provenance and telescope resolution).",
        min_length=1,
    )
    workdir: str = Field(
        ...,
        description="Directory where ms_generate_priorcals wrote its tables.",
        min_length=1,
    )
    table_names: list[str] = Field(
        default_factory=list,
        description="Table filenames to check (default: all four standard tables).",
    )


class ResidualStatsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(
        ..., description="Path to the MS (CORRECTED + MODEL must exist).", min_length=1
    )
    field_id: int = Field(
        ...,
        description="Integer FIELD_ID to measure.",
        ge=0,
    )
    max_rows: int = Field(
        default=500_000,
        description="Max rows to read (uniformly sampled above cap).",
        ge=1,
    )
    max_per_chan_records: int = Field(
        default=0,
        description=(
            "Max inline per-channel records across SpWs before sidecar offload "
            "(default 0 = offload chan_* arrays; -1 = unlimited inline)."
        ),
        ge=-1,
    )
    workdir: str = Field(
        default="",
        description="Workdir for sidecars/.",
    )


class CorrectedStatsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(
        ..., description="Path to the MS with the data column populated.", min_length=1
    )
    field: str = Field(
        default="",
        description="CASA field-name selection (comma-separated) or '' for all fields.",
    )
    spw: str = Field(
        default="",
        description="CASA SpW or inclusive ':c0~c1' selection ('' = all); cannot combine ':' with chan_start/chan_end.",
    )
    chan_start: int | None = Field(
        default=None, description="First channel to include (default 0). Use to drop band edges."
    )
    chan_end: int | None = Field(
        default=None, description="One past the last channel (default n_chan)."
    )
    datacolumn: str = Field(
        default="CORRECTED_DATA",
        description="'CORRECTED_DATA' (default), 'DATA', or 'MODEL_DATA'.",
    )
    max_rows: int = Field(
        default=500_000,
        description="Per-field row cap; rows sampled uniformly above this (default 500 000).",
        ge=1,
    )


class VerifyModelInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(
        ..., description="Path to the MS with MODEL_DATA (usescratch=True).", min_length=1
    )
    field: str = Field(
        default="",
        description="CASA field-name selection (comma-separated) or '' for all fields.",
    )
    spw: str = Field(
        default="",
        description="Whole-SpW CASA selection ('' = all; ':' rejected).",
    )
    polcal_fields: str = Field(
        default="",
        description="Fields expected to carry a polarized model (ms_setjy_polcal); checked for cross-hands.",
    )
    default_amp_tol: float = Field(
        default=1e-5,
        description="|par_amp - 1| tol for 1 Jy default check (default 1e-5).",
        ge=0.0,
    )
    default_phase_rms_deg: float = Field(
        default=1e-3,
        description="Flat-phase RMS tol in deg for default check (default 1e-3).",
        ge=0.0,
    )
    default_amp_std_tol: float = Field(
        default=1e-5,
        description="Parallel-hand amp std tol for default check (default 1e-5).",
        ge=0.0,
    )
    plausible_min_jy: float = Field(
        default=0.1, description="Lower physical amplitude bound; below ⇒ SUSPECT.", ge=0.0
    )
    plausible_max_jy: float = Field(
        default=100.0, description="Upper physical amplitude bound; above ⇒ SUSPECT.", gt=0.0
    )
    crosshand_ratio_thresh: float = Field(
        default=0.001,
        description="cross_amp / par_amp ≥ this ⇒ polarization present.",
        ge=0.0,
    )
    max_rows: int = Field(
        default=200_000,
        description="Per-field row cap; rows sampled uniformly above this (default 200 000).",
        ge=1,
    )


class BaselineLengthInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    spw_centre_freqs_hz: list[float] | None = Field(
        default=None,
        description="Optional SpW centre frequencies in Hz (default: read from MS).",
    )
    workdir: str = Field(
        default="",
        description="Workdir for sidecars/.",
    )


class RadiometerEstimateInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    field: str = Field(
        default="",
        description="CASA field selection (empty selects OBSERVE_TARGET fields, else all).",
    )
    spw: str = Field(
        default="",
        description="CASA SpW id/range selection (empty = all observed SpWs).",
    )
    stokes: str = Field(
        default="I",
        description="Target Stokes ('I', 'Q', 'U', 'V', 'IQUV', or single hand).",
    )
    weighting: str = Field(
        default="briggs",
        description="'briggs' (default), 'natural', or 'uniform'.",
    )
    robust: float = Field(
        default=0.5,
        description="Briggs robust parameter when weighting='briggs' (default 0.5).",
        ge=-2.0,
        le=2.0,
    )


class AntennaAmpStatsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    field: str = Field(
        default="",
        description="CASA field selection (empty = all fields; pass a bright calibrator for fastest, highest-contrast dead-antenna check).",
    )
    spw: str = Field(
        default="",
        description="CASA SpW id/range selection (empty = all SpWs).",
    )
    scans: str = Field(
        default="",
        description="Optional CASA scan number/range selection, e.g. '2,3' or '1~5' (empty = all scans).",
    )
    datacolumn: str = Field(
        default="DATA",
        description="'DATA' (default), 'CORRECTED_DATA', or 'MODEL_DATA'.",
    )
    exclude_autocorr: bool = Field(
        default=True,
        description="Exclude autocorrelations (ANTENNA1 == ANTENNA2, default True).",
    )
    max_rows: int = Field(
        default=200_000,
        description="Max rows sampled per DATA_DESC_ID; uniformly strided above cap (default 200000).",
        ge=1,
    )
    near_zero_ratio: float = Field(
        default=0.05,
        description="Fraction of array_median_amp below which a row counts toward near_zero_fraction (default 0.05; absolute floor 1e-6).",
        ge=0.0,
    )


class VisAmpTimeStatsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="MS path.", min_length=1)
    field: str = Field(
        default="",
        description="CASA field selection (empty = all fields).",
    )
    spw: str = Field(
        default="",
        description="CASA SpW id/range selection (empty = all SpWs).",
    )
    datacolumn: str = Field(
        default="CORRECTED_DATA",
        description="'CORRECTED_DATA' (default), 'DATA', or 'MODEL_DATA'.",
    )
    top_k: int = Field(
        default=5,
        description="Max highest-amplitude outlier integrations to return (default 5).",
        ge=0,
        le=100,
    )


class WorkflowStatusInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., description="Path to the MS.", min_length=1)
    workdir: str = Field(..., description="Workdir where caltables/images live.", min_length=1)
    stokes: Literal["I", "IQUV"] = Field(
        default="I",
        description=(
            "'I' (default): the Stokes I chain. 'IQUV': adds 'polcal' and "
            "'applycal_pol_target' between the target applycal and the first image."
        ),
    )


class GaincalSnrPredictInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ms_path: str = Field(..., min_length=1)
    field: str = Field(..., min_length=1, description="Calibrator field name, e.g. '3C147'.")
    flux_jy: float | None = Field(
        default=None,
        gt=0.0,
        description=(
            "Stokes I flux density in Jy at the observation band. "
            "If None, the tool returns UNAVAILABLE — the bundled catalogue does "
            "not store numeric flux. Read flux_jy from ms_setjy output or a band-"
            "appropriate Perley-Butler lookup before calling this tool."
        ),
    )
    solint_seconds: float = Field(
        default=-1.0, description="Solution interval in seconds. -1 = use scan length."
    )
    snr_threshold: float = Field(default=3.0, ge=0.0)


class CalsolStatsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    caltable_path: str = Field(
        ...,
        description="Path to CASA calibration table directory (e.g. gain.g, BP0.b, delay.k)",
        min_length=1,
    )
    snr_min: float = Field(
        default=3.0, ge=0.0, description="SNR threshold for low_snr outliers (default 3.0)."
    )
    amp_sigma: float = Field(
        default=5.0,
        ge=0.0,
        description="Amplitude outlier threshold, in robust sigma of the (field, SpW) group (default 5.0).",
    )
    verbosity: str = Field(
        default="compact",
        description=(
            "'compact' (default, per-antenna summaries + outliers) or 'full' "
            "(inline matrices). Full detail always written to NPZ sidecar."
        ),
    )
    workdir: str = Field(
        default="",
        description="Optional writable workdir for NPZ sidecar (<workdir>/sidecars/).",
    )


class CalsolStatsDetailInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    npz_path: str = Field(
        ...,
        description="Path to the {caltable}.calsol_stats.npz sidecar written by ms_calsol_stats.",
        min_length=1,
    )
    kind: str = Field(
        default="low_snr",
        description="'low_snr', 'amp_outliers', or 'antenna' (all quantities for one antenna).",
    )
    antenna: str = Field(
        default="", description="Restrict to this antenna name (required for kind='antenna')."
    )
    spw: int | None = Field(default=None, description="Restrict to this SPW id.")
    field: str = Field(default="", description="Restrict to this field name.")
    max_rows: int = Field(default=300, ge=1, description="Row cap (hard-limited to 300).")


class CalsolPlotInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    caltable_path: str = Field(
        ...,
        description="Path to CASA calibration table directory.",
        min_length=1,
    )
    output_dir: str = Field(
        ...,
        description="Directory to write {name}_stats.npz and {name}_dashboard.html.",
        min_length=1,
    )


class CalsolPlotLibraryInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    caltable_paths: list[str] = Field(
        ...,
        description=(
            "Ordered list of caltable paths to plot "
            "(e.g. [gain_curves.gc, delay.K, bandpass.B, gain.G, gain.fluxscaled])."
        ),
        min_length=1,
    )
    output_dir: str = Field(
        ...,
        description="Directory to write all dashboard HTML and NPZ files.",
        min_length=1,
    )


class ImageStatsInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    image_path: str = Field(
        ...,
        description=(
            "Path to the CASA image directory to analyse "
            "(e.g. '/data/obs/target.image.pbcor'). "
            "Must be a CASA native-format image (produced by tclean)."
        ),
        min_length=1,
    )
    psf_path: str | None = Field(
        default=None,
        description=(
            "Optional path to the PSF image (e.g. 'target.psf'). "
            "If provided, the restoring beam is also read from the PSF header "
            "as a cross-check."
        ),
    )
    pb_level: float = Field(
        default=0.1,
        description=(
            "PB level for residual_rms_jy: RMS of the sibling .residual where the "
            "sibling .pb >= pb_level."
        ),
    )
    png_path: str | None = Field(
        default=None,
        description="If given, write plane 0 as a PNG here (open it with Read to see the image).",
    )
    mask_path: str | None = Field(
        default=None,
        description=(
            "Optional CASA .mask path for inside/outside-mask residual stats "
            "(auto-discovers sibling .mask when omitted)."
        ),
    )


# ---------------------------------------------------------------------------
# Tool error handling wrapper
# ---------------------------------------------------------------------------


# Dispatch (off-loop execution, per-path locking, error envelope) is shared by
# all three servers — see ms_inspect/util/dispatch.py. Aliased here so the
# existing `_run_tool(...)` call sites and tests keep working.
_ms_lock = path_lock
_run_tool = run_tool


# ---------------------------------------------------------------------------
# Layer 1 — Orientation tools
# ---------------------------------------------------------------------------


@mcp.tool(
    name="ms_observation_info",
    description=(
        "Telescope identity, observer, project code, UTC time range, duration, "
        "HISTORY count. First call in any orientation workflow. "
        "Hard-fails INSUFFICIENT_METADATA if TELESCOPE_NAME is blank."
    ),
    annotations={
        "title": "Observation Info",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_observation_info(params: MSPathInput) -> ToolResult:
    """
    Layer 1, Tool 1: Retrieve observation-level metadata.

    Returns telescope name, observer, project code, UTC time range,
    total duration in seconds, and HISTORY entry count.

    Raises INSUFFICIENT_METADATA if TELESCOPE_NAME is missing or unrecognised.

    Args:
        params.ms_path: Path to the Measurement Set.

    Returns:
        JSON envelope with fields: telescope_name, observer, project_code,
        obs_start_utc, obs_end_utc, total_duration_s, total_duration_human,
        history_entries. Each field carries a completeness flag.
    """
    return await _run_tool(observation.run, params.ms_path)


@mcp.tool(
    name="ms_field_list",
    description=(
        "Field inventory with J2000 coords, intents, and calibrator roles. "
        "Cross-matches against bundled VLA catalogue. Emits per-target "
        "nearest_phase_cal and separation_deg."
    ),
    annotations={
        "title": "Field List",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_field_list(params: MSWorkdirInput) -> ToolResult:
    """List all observed fields with J2000 coordinates, intents, and calibration roles."""
    return await _run_tool(fields.run, params.ms_path, workdir=params.workdir)


@mcp.tool(
    name="ms_scan_list",
    description=(
        "Time-ordered scan summary by field and intent; offloads raw per-scan records "
        "above 20 scans to <workdir>/sidecars/."
    ),
    annotations={
        "title": "Scan List",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_scan_list(params: MSWorkdirInput) -> ToolResult:
    """Return time-ordered scan summary and scan records."""
    return await _run_tool(scans.run_scan_list, params.ms_path, workdir=params.workdir)


@mcp.tool(
    name="ms_scan_intent_summary",
    description=(
        "Observing-time fractions per intent (CALIBRATE_FLUX, CALIBRATE_PHASE, "
        "OBSERVE_TARGET). Calibrator/target time-balance audit."
    ),
    annotations={
        "title": "Scan Intent Summary",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_scan_intent_summary(params: MSPathInput) -> ToolResult:
    """
    Layer 1, Tool 4: Summarise how total observing time is distributed across intents.

    Returns total duration and per-intent fractions (CALIBRATE_FLUX, CALIBRATE_BANDPASS,
    CALIBRATE_PHASE, OBSERVE_TARGET, etc.).

    If intents are absent, groups by field name instead and warns.

    Args:
        params.ms_path: Path to the Measurement Set.

    Returns:
        JSON with total_duration_s, total_duration_human, n_intents, intent_completeness,
        and by_intent array of {intent, total_s, fraction, human}.
    """
    return await _run_tool(scans.run_scan_intent_summary, params.ms_path)


@mcp.tool(
    name="ms_spectral_window_list",
    description=(
        "Per-SpW frequency, spw_name, n_channels, bandwidth, correlations, band_name, "
        "has_data. Emits active-SpW suggested.all_spw_string, center/wide_channels_string, "
        "ALMA science_spw_selection."
    ),
    annotations={
        "title": "Spectral Window List",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_spectral_window_list(params: MSPathInput) -> ToolResult:
    """
    Layer 1, Tool 5: Return frequency and channel structure for all spectral windows.

    For each SpW returns: spw_name (trimmed SPECTRAL_WINDOW.NAME), centre frequency,
    bandwidth, channel count, channel width, frequency range, correlation products
    (XX/YY, RR/LL, etc.), and band name (e.g. 'L-band (1-2 GHz)' for VLA).

    For ALMA MSs, restricts suggested channel strings to science windows and returns
    `science_spw_selection` + `suggested.science_spw_string`. Band name requires
    telescope name from OBSERVATION subtable. Warns on single-channel SpWs and
    non-uniform channel widths.

    Args:
        params.ms_path: Path to the Measurement Set.

    Returns:
        JSON with n_spw, telescope, spectral_windows (including spw_name),
        suggested channel strings, and optional science_spw_selection.
    """
    return await _run_tool(spectral.run_spectral_window_list, params.ms_path)


@mcp.tool(
    name="ms_correlator_config",
    description=(
        "Correlator dump time and polarization basis (circular/linear/stokes/mixed) "
        "from active MAIN DATA_DESC_ID/DATA_DESCRIPTION rows (excludes unreferenced "
        "POLARIZATION rows). Emits corrstring_casa ('RR,LL' or 'XX,YY')."
    ),
    annotations={
        "title": "Correlator Configuration",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_correlator_config(params: MSPathInput) -> ToolResult:
    """
    Layer 1, Tool 6: Return correlator dump time and polarization basis.

    Filters POLARIZATION rows to those referenced by active MAIN.DATA_DESC_ID /
    DATA_DESCRIPTION rows so unreferenced rows retained by split/mstransform
    do not pollute polarization_basis, full_stokes, or n_pol_setups.

    Args:
        params.ms_path: Path to the Measurement Set.

    Returns:
        JSON with dump_time_s, polarization_basis, correlation_products,
        corrstring_casa, full_stokes, n_pol_setups, n_fields, n_scans, n_spw.
    """
    return await _run_tool(spectral.run_correlator_config, params.ms_path)


# ---------------------------------------------------------------------------
# Layer 2 — Instrument Sanity tools
# ---------------------------------------------------------------------------


@mcp.tool(
    name="ms_antenna_list",
    description=(
        "Antenna inventory, ECEF positions, dish diameter, mount type. "
        "Emits recommended_minblperant scaled to array size. "
        "Hard-fails on numeric-only antenna names (broken UVFITS)."
    ),
    annotations={
        "title": "Antenna List",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_antenna_list(params: MSWorkdirInput) -> ToolResult:
    """Return antenna inventory with ECEF positions and completeness check."""
    return await _run_tool(antennas.run_antenna_list, params.ms_path, workdir=params.workdir)


@mcp.tool(
    name="ms_baseline_lengths",
    description=(
        "Physical baseline length statistics (min/max/median metres) plus per-SpW "
        "expected synthesised beam and largest angular scale. Not UV coverage."
    ),
    annotations={
        "title": "Baseline Lengths",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_baseline_lengths(params: BaselineLengthInput) -> ToolResult:
    """Compute physical baseline length statistics and derived angular scales."""
    return await _run_tool(
        antennas.run_baseline_lengths,
        params.ms_path,
        params.spw_centre_freqs_hz,
        workdir=params.workdir,
    )


@mcp.tool(
    name="ms_elevation_vs_time",
    description=(
        "Per-scan elevation per field via astropy AltAz. "
        "Flags scans below threshold_deg (default 20 deg) for low-elevation warnings."
    ),
    annotations={
        "title": "Elevation vs Time",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_elevation_vs_time(params: ElevationInput) -> ToolResult:
    """Return per-scan elevation statistics for each field."""
    return await _run_tool(
        geometry.run_elevation_vs_time,
        params.ms_path,
        params.threshold_deg,
        workdir=params.workdir,
    )


@mcp.tool(
    name="ms_parallactic_angle_vs_time",
    description=(
        "Per-field parallactic angle range in sky-frame and feed-frame. "
        "Feeds ms_pol_cal_conditions. VALIDATION PENDING for feed-frame values."
    ),
    annotations={
        "title": "Parallactic Angle vs Time",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_parallactic_angle_vs_time(params: MSPathInput) -> ToolResult:
    """
    Layer 2, Tool 4: Return parallactic angle range per field (sky-frame and feed-frame).

    CONVENTION (design_docs/DESIGN.md §6.4):
    - pa_sky_deg:  astropy sky-frame PA, North through East
    - pa_feed_deg: feed-frame PA = pa_sky - 90° for ALT-AZ mounts (CASA convention)

    Both are returned. VALIDATION STATUS: PENDING — cross-check against
    casatools.measures for a reference VLA observation is required before
    using pa_feed for D-term calibration.

    For equatorial mounts (WSRT etc.), PA is constant — flagged accordingly.

    Args:
        params.ms_path: Path to the Measurement Set.

    Returns:
        JSON with per-field pa_sky_start/end/range, pa_feed_start/end/range,
        convention_offset_deg, convention_note, validation_status.
    """
    return await _run_tool(geometry.run_parallactic_angle_vs_time, params.ms_path)


@mcp.tool(
    name="ms_shadowing_report",
    description=(
        "Antenna shadowing events from msmd.shadowedAntennas plus FLAG_CMD subtable. "
        "Structural check before pre-calibration flagging."
    ),
    annotations={
        "title": "Shadowing Report",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_shadowing_report(params: ShadowingInput) -> ToolResult:
    """
    Layer 2, Tool 5: Detect antenna shadowing events.

    Uses msmd.shadowedAntennas() (CASA 6.x). Falls back to reporting only
    FLAG_CMD entries if the method is unavailable.

    Also checks FLAG_CMD subtable for pre-existing online shadow flags.

    Args:
        params.ms_path:     Path to the Measurement Set.
        params.tolerance_m: Shadowing tolerance in metres (default 0.0).

    Returns:
        JSON with shadowing_detected, n_shadow_events, total_shadowed_seconds,
        method (with completeness flag), shadowed_events array, and
        flag_cmd_shadow_entries.
    """
    return await _run_tool(shadowing.run, params.ms_path, params.tolerance_m)


@mcp.tool(
    name="ms_flag_preflight",
    description=(
        "Fast FLAG-column probe: row count, shape, data volume, runtime estimate, "
        "recommended n_workers. Call before ms_antenna_flag_fraction on any large MS."
    ),
    annotations={
        "title": "Flag Column Preflight Probe",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_flag_preflight(params: MSPathInput) -> ToolResult:
    """
    Fast pre-flight probe for the FLAG column — no data read, completes in seconds.

    Call this BEFORE ms_antenna_flag_fraction to:
    - Estimate wall-clock runtime and data volume
    - Get the recommended worker count to pass as n_workers
    - Decide whether to warn the user before committing to a long read

    A warning is added to the response if estimated_runtime_min > 10.

    Args:
        params.ms_path: Path to the Measurement Set.

    Returns:
        JSON with n_rows, flag_col_shape, n_spw, data_volume_gb,
        estimated_runtime_s, estimated_runtime_min, recommended_workers,
        will_parallelize.
    """
    return await _run_tool(flags.run_preflight, params.ms_path)


@mcp.tool(
    name="ms_antenna_flag_fraction",
    description=(
        "Pre-existing flag fraction per antenna via parallel FLAG reads. "
        "Autocorrelations excluded. Slow on large MS — call ms_flag_preflight first."
    ),
    annotations={
        "title": "Antenna Flag Fraction",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_antenna_flag_fraction(params: AntennaFlagFractionInput) -> ToolResult:
    """
    Layer 2, Tool 6: Compute pre-existing flag fractions per antenna.

    Reads the FLAG column using adaptive multiprocessing. Worker count is
    computed from row count (collapses to 1 for small MSs where fork overhead
    dominates) or overridden via n_workers. Call ms_flag_preflight first to
    get the recommended worker count and runtime estimate.

    Autocorrelations excluded. Also reports online flag command counts from
    FLAG_CMD subtable.

    Args:
        params.ms_path:   Path to the Measurement Set.
        params.n_workers: Worker count override (1–8). If omitted, adaptive.

    Returns:
        JSON with overall_flag_fraction, autocorrelations_excluded, n_workers_used,
        and per_antenna array of {antenna_id, name, flag_fraction, n_flagged_elements,
        n_total_elements, n_flag_commands_online}.
    """
    return await _run_tool(
        flags.run, params.ms_path, n_workers=params.n_workers, verbosity=params.verbosity
    )


# ---------------------------------------------------------------------------
# Reference antenna selection
# ---------------------------------------------------------------------------


@mcp.tool(
    name="ms_refant",
    description=(
        "Ranked refant list combining geometry (distance_from_centre_m, max_distance_m) "
        "and field/spw flagging heuristics (null score when disabled/unavailable; "
        "refant=None/UNAVAILABLE when unscored/empty)."
    ),
    annotations={
        "title": "Reference Antenna Selection",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_refant(params: RefAntInput) -> ToolResult:
    """
    Select the best reference antenna using geometry and flagging heuristics.

    Scores each antenna on two independent criteria (each normalised to
    [0, n_antennas]) and returns a full ranked list:

      Geometry score: antennas closest to the array centre score highest
      (accompanied by raw distance_from_centre_m and top-level max_distance_m).
      Flagging score: antennas with the most unflagged data score highest
      (falls back to null flag_score with warning if flagdata summary is unavailable).

    Combined score = geo_score + flag_score (when both enabled). When neither
    heuristic is available or ANTENNA is empty, returns refant=None,
    refant_list=[], and flag='UNAVAILABLE'.

    Args:
        params.ms_path:      Path to the Measurement Set.
        params.field:        CASA field selection for flagging heuristic (default = all fields).
        params.spw:          CASA SpW selection for flagging heuristic (default = all SpWs).
        params.use_geometry: Include geometry score (default True).
        params.use_flagging: Include flagging score (default True).

    Returns:
        JSON with refant, refant_list, max_distance_m, and ranked array with
        per-antenna distance_from_centre_m, geo_score, flag_score, combined_score.
    """
    return await _run_tool(
        refant.run,
        params.ms_path,
        params.field,
        params.use_geometry,
        params.use_flagging,
        spw=params.spw,
    )


# ---------------------------------------------------------------------------
# Calibration verification + RFI + flag summary
# ---------------------------------------------------------------------------


@mcp.tool(
    name="ms_verify_caltables",
    description=(
        "Filesystem + CASA row-count check for init_gain.g and BP0.b produced by "
        "ms_initial_bandpass. No CASA solve — quick structural gate."
    ),
    annotations={
        "title": "Verify Calibration Tables",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_verify_caltables(params: VerifyCaltablesInput) -> ToolResult:
    """
    Verify that caltables from ms_initial_bandpass exist and are structurally sound.

    Checks:
      1. Both paths exist as non-empty directories.
      2. init_gain.g has CPARAM column and > 0 rows.
      3. BP0.b has CPARAM or FPARAM column and > 0 rows.

    Run this after executing the script produced by ms_initial_bandpass.

    Args:
        params.ms_path:         Source MS (for provenance — not opened).
        params.init_gain_table: Path to init_gain.g.
        params.bp_table:        Path to BP0.b.

    Returns:
        JSON with caltables_valid, and per-table exists/n_rows/valid fields.
    """
    return await _run_tool(
        caltables.run,
        params.ms_path,
        params.init_gain_table,
        params.bp_table,
    )


@mcp.tool(
    name="ms_rfi_channel_stats",
    description=(
        "Per-channel flag fractions across SpWs to find persistent RFI bands. "
        "Annotated with known sources (GPS, GSM, Iridium, WiFi)."
    ),
    annotations={
        "title": "RFI Channel Statistics",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_rfi_channel_stats(params: RfiChannelStatsInput) -> ToolResult:
    """
    Identify RFI-contaminated channels from the FLAG column.

    Reads FLAG + DATA_DESC_ID in parallel chunks. Returns per-SpW bad-channel
    ranges with frequency annotations from a bundled RFI catalogue
    (GPS, GSM, Iridium, WiFi, etc.).

    Args:
        params.ms_path:         Path to the Measurement Set.
        params.flag_threshold:  Flag fraction threshold (default 0.5).
        params.min_bad_chan_run: Minimum contiguous bad channels for a range (default 1).

    Returns:
        JSON with per_spw array of bad channel ranges and RFI candidate annotations.
    """
    return await _run_tool(rfi.run, params.ms_path, params.flag_threshold, params.min_bad_chan_run)


@mcp.tool(
    name="ms_spw_amp_severity",
    description=(
        "Per-channel robust amplitude statistics (median, MAD, robust-sigma, min, max) "
        "of a data column (parallel hands only), aggregated per SpW. Estimates how much of "
        "each SpW is RFI-dominated and discardable. Read-only; no verdict, no flagging."
    ),
    annotations={
        "title": "SpW Amplitude Severity",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_spw_amp_severity(params: SpwAmpSeverityInput) -> ToolResult:
    """
    Robust per-channel/per-SpW amplitude statistics for RFI-severity assessment.

    Single memory-bounded pass: reads the data column in row chunks, one DDID at
    a time, keeping a uniform reservoir sample plus exact min/max/counts per
    channel. Returns per-SpW band floor, fraction of elevated channels, peak-to-
    floor, and an estimated discardable fraction. Run on two columns to compare
    before/after a flagging or applycal step.

    Args:
        params.ms_path:              Path to the Measurement Set.
        params.datacolumn:           'CORRECTED_DATA' (default), 'DATA', 'MODEL_DATA',
                                     or 'residual' (CORRECTED - MODEL).
        params.field:                CASA field selection (empty = all).
        params.spw:                  CASA SpW id/range selection (empty = all).
        params.sigma:                Elevation threshold multiplier (default 5.0).
        params.max_samples_per_chan: Reservoir size per channel (default 5000).
        params.row_chunk:            Rows per read block (default 20000).

    Returns:
        JSON with per_spw → per-channel robust stats and per-SpW severity aggregates.
    """
    return await _run_tool(
        spw_amp_severity.run,
        params.ms_path,
        params.datacolumn,
        params.field,
        params.sigma,
        params.max_samples_per_chan,
        params.row_chunk,
        params.max_per_chan_records,
        workdir=params.workdir,
        spw=params.spw,
        include_per_chan=params.include_per_chan,
    )


@mcp.tool(
    name="ms_flag_summary",
    description=(
        "flagdata(mode='summary') wrapper: per-field/SpW/antenna/scan flag fractions. "
        "Run before and after rflag to capture the delta."
    ),
    annotations={
        "title": "Flag Summary",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_flag_summary(params: FlagSummaryInput) -> ToolResult:
    """
    Return a complete flag statistics summary for the MS.

    Calls casatasks.flagdata(mode='summary'). Returns per-field, per-scan,
    per-SpW, and per-antenna flag fractions. Use before and after ms_apply_rflag
    to capture the flag delta.

    Args:
        params.ms_path: Path to the Measurement Set.
        params.field:   CASA field selection (empty = all).
        params.spw:     CASA SpW selection (empty = all).

    Returns:
        JSON with total_flag_fraction, per_field, per_spw, per_antenna, per_scan.
    """
    return await _run_tool(
        flag_summary.run, params.ms_path, params.field, params.spw, params.include_per_scan
    )


# ---------------------------------------------------------------------------
# Polarisation calibration conditions
# ---------------------------------------------------------------------------


@mcp.tool(
    name="ms_pol_cal_conditions",
    description=(
        "Polarisation-cal conditions (optional whole-SpW filter): pol calibrators "
        "at active-DDID band_centre_ghz, spin-2 (mod-180 deg) PA spread per field "
        "(0.0 deg equatorial) with mount flags, PA reference levels. Measures only."
    ),
    annotations={
        "title": "Polarisation Calibration Conditions",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_pol_cal_conditions(params: PolCalConditionsInput) -> ToolResult:
    """
    Measure the polarisation-calibration conditions of this dataset.

    Computes band_centre_ghz as the median across active full-Stokes SPWs
    (falling back to active SPWs), cross-matches observed fields against the
    bundled VLA pol calibrator catalogue (3C286, 3C138, 3C48, 3C147, 3C84, and
    Category B secondaries), interpolates their properties to band_centre_ghz,
    and computes the effective spin-2 (modulo 180 deg) parallactic-angle spread
    0.5 * circular_span(2 * PA) in [0, 180) deg per field (0.0 deg for
    equatorial mounts; PARTIAL/INFERRED flags and warnings for mixed or
    non-standard mounts).

    Whether polarisation calibration should proceed, and with which leakage
    calibrator, is the skill's decision: see 09-polcal-execution.md.

    Args:
        params.ms_path: Path to the Measurement Set.
        params.spw:     Whole-SpW CASA selection ('' = all; ':' rejected).

    Returns:
        JSON with spw, band_centre_ghz, pol_angle_calibrator (source, frac_pol_pct,
        pol_angle_deg, stable_pa, variability_warning), leakage_calibrator
        (effective_role_at_band, pa_spread_deg, pa_spread_note, n_calibrator_scans),
        leakage_cal_candidates ranked by spin-2 PA spread, recommended_df_poltype
        with its basis, and pa_spread_reference_levels.
    """
    return await _run_tool(
        pol_cal_conditions.run,
        params.ms_path,
        spw=params.spw,
    )


# ---------------------------------------------------------------------------
# Pre-calibration inspect tools
# ---------------------------------------------------------------------------


@mcp.tool(
    name="ms_online_flag_stats",
    description=(
        "Parse .flagonline.txt from importasdm: n_commands, antennas flagged, "
        "reason breakdown, time range. No CASA dependency — pure text."
    ),
    annotations={
        "title": "Online Flag File Statistics",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_online_flag_stats(params: OnlineFlagStatsInput) -> ToolResult:
    """
    Parse a .flagonline.txt and return summary statistics.

    No CASA dependency — pure text parsing. Reads the online flag file
    produced by importasdm and returns the total command count, antennas
    flagged, reason code breakdown, and first/last time range seen.

    Args:
        params.flag_file: Path to the .flagonline.txt file.

    Returns:
        JSON with n_commands, n_antennas_flagged, antennas_flagged,
        reason_breakdown, and time_range (first and last seen).
    """
    return await _run_tool(online_flags.run, params.flag_file)


@mcp.tool(
    name="ms_verify_priorcals",
    description=(
        "Check prior caltables after ms_generate_priorcals and resolve canonical "
        "telescope from OBSERVATION. Emits priorcals_list for gaincal/bandpass/applycal."
    ),
    annotations={
        "title": "Verify Prior Calibration Tables",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_verify_priorcals(params: VerifyPriorcalsInput) -> ToolResult:
    """
    Verify prior calibration tables from ms_generate_priorcals exist and are non-empty.

    Checks each expected table (gain_curves.gc, opacities.opac, requantizer.rq,
    antpos.ap by default) for filesystem presence and CASA table row count, and
    resolves canonical `telescope` from OBSERVATION.TELESCOPE_NAME (or None /
    UNAVAILABLE). On non-VLA telescopes (e.g. MeerKAT, uGMRT), missing VLA gencal
    tables are noted as expected. No casatasks required.

    Args:
        params.ms_path:     Path to the MS (provenance and OBSERVATION.TELESCOPE_NAME).
        params.workdir:     Directory where ms_generate_priorcals wrote its tables.
        params.table_names: Specific table filenames to check (default: all four).

    Returns:
        JSON with telescope, all_valid, n_checked, n_valid, n_missing, tables,
        and priorcals_list.
    """
    return await _run_tool(
        priorcals_check.run,
        params.ms_path,
        params.workdir,
        params.table_names or None,
    )


@mcp.tool(
    name="ms_corrected_stats",
    description=(
        "Per-field parallel-hand amp (median/std/p95) and phase RMS over spw or "
        "[chan_start:chan_end], honoring FLAG_ROW per DDID. Reports spws_measured, "
        "empty_fields, fields_not_measured. Measures only."
    ),
    annotations={
        "title": "Corrected Data Statistics",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_corrected_stats(params: CorrectedStatsInput) -> ToolResult:
    """
    Per-field amplitude/phase stats of a visibility column on parallel hands.

    Queries per DATA_DESC_ID (safe on mixed-correlation and mixed-channel MSs)
    and honors FLAG_ROW alongside FLAG. Pass spw (whole-SpW or per-SpW inclusive
    ':c0~c1') or chan_start/chan_end to exclude band edges. Under field='',
    zero-row setup fields are surfaced in empty_fields without downgrading
    completeness; missing or empty explicit fields appear in fields_not_measured.

    Args:
        params.ms_path:    Path to the MS.
        params.field:      CASA field-name selection or '' for all.
        params.spw:        CASA SpW or per-SpW inclusive ':c0~c1' selection.
        params.chan_start: First channel (default 0); use to drop band edges.
        params.chan_end:   One past the last channel (default n_chan).
        params.datacolumn: 'CORRECTED_DATA' (default), 'DATA', or 'MODEL_DATA'.
        params.max_rows:   Per-field row cap (default 500 000).

    Returns:
        JSON with spw, spws_measured, per_field amp_median, amp_robust_std,
        amp_p95, phase_rms_deg, plus optional empty_fields and fields_not_measured.
    """
    return await _run_tool(
        corrected_stats.run,
        params.ms_path,
        params.field,
        params.chan_start,
        params.chan_end,
        params.datacolumn,
        params.max_rows,
        spw=params.spw,
    )


@mcp.tool(
    name="ms_verify_model",
    description=(
        "Per-field MODEL_DATA probe (usescratch=True; whole-SpW filter): flags 1 Jy "
        "default (amp/phase/par_amp_std, zero cross-hands), out-of-band amp, "
        "missing/partial-band pol on polcal_fields (unpolarized_spws). Measures only."
    ),
    annotations={
        "title": "Verify MODEL_DATA",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_verify_model(params: VerifyModelInput) -> ToolResult:
    """
    Probe MODEL_DATA for untouched-default, out-of-band, and missing/partial-band
    polarization models after a setjy / setjy_polcal step.

    Default-pinned detection gates tightly on amp (1e-5), phase RMS (1e-3 deg),
    parallel-hand amplitude spread par_amp_std (1e-5), and zero cross-hands so
    genuine ~1 Jy point-source calibrators do not false-positive.

    Args:
        params.ms_path:               Path to the MS (MODEL_DATA / usescratch=True).
        params.field:                 CASA field-name selection or '' for all.
        params.spw:                   Whole-SpW CASA selection ('' = all; ':' rejected).
        params.polcal_fields:         Fields expected to carry a polarized model.
        params.default_amp_tol:       |par_amp - 1.0| tolerance (default 1e-5).
        params.default_phase_rms_deg: Phase RMS tolerance in deg (default 1e-3).
        params.default_amp_std_tol:   Parallel-hand amp std tolerance (default 1e-5).
        params.plausible_min_jy / plausible_max_jy: physical amplitude band.
        params.crosshand_ratio_thresh: polarization-present cut.
        params.max_rows:              Per-field row cap (default 200 000).

    Returns:
        JSON with spw, per_field par_amp, par_amp_std, par_phase_rms_deg, cross_amp,
        crosshand_ratio, n_spws_checked, unpolarized_spws, and status flagged
        COMPLETE / SUSPECT / UNAVAILABLE, plus thresholds.
    """
    return await _run_tool(
        verify_model.run,
        params.ms_path,
        params.field,
        params.polcal_fields,
        params.default_amp_tol,
        params.default_phase_rms_deg,
        params.plausible_min_jy,
        params.plausible_max_jy,
        params.crosshand_ratio_thresh,
        params.max_rows,
        default_amp_std_tol=params.default_amp_std_tol,
        spw=params.spw,
    )


@mcp.tool(
    name="ms_residual_stats",
    description=(
        "CORRECTED − MODEL amplitude distribution per SpW and per channel, parallel hands only. "
        "RFI-threshold guide for ms_apply_initial_rflag. Requires CORRECTED + MODEL."
    ),
    annotations={
        "title": "Residual Amplitude Statistics",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_residual_stats(params: ResidualStatsInput) -> ToolResult:
    """
    Compute per-SPW amplitude statistics of CORRECTED − MODEL for a field.

    Use before ms_apply_initial_rflag to choose thresholds, and after to verify
    the residual distribution improved. Requires CORRECTED and MODEL columns
    (run initial_bandpass.py and setjy.py first).

    Args:
        params.ms_path:   Path to the MS.
        params.field_id:  Integer FIELD_ID of the bandpass calibrator.
        params.max_rows:  Maximum rows to read per field (default 500 000).

    Returns:
        JSON with per-spw median_amp, std_amp, p95_amp, n_unflagged, n_flagged,
        and per-channel chan_median_amp, chan_robust_sigma, chan_p95_amp,
        chan_n_unflagged arrays (parallel hands only).
    """
    return await _run_tool(
        residual_stats.run,
        params.ms_path,
        params.field_id,
        params.max_rows,
        params.max_per_chan_records,
        workdir=params.workdir,
    )


@mcp.tool(
    name="ms_radiometer_estimate",
    description=(
        "Deterministic radiometer thermal noise estimate (thermal_rms_jy) and measured "
        "inputs (sefd_jy, n_ant_unflagged, on_source_s, eff_bw_hz, eta_c, weighting_factor). "
        "Read-only; zero threshold verdicts."
    ),
    annotations={
        "title": "Radiometer Thermal Noise Estimate",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_radiometer_estimate(params: RadiometerEstimateInput) -> ToolResult:
    """Compute thermal_rms_jy and exact measured inputs for an MS selection."""
    return await _run_tool(
        radiometer_estimate.run,
        params.ms_path,
        field=params.field,
        spw=params.spw,
        stokes=params.stokes,
        weighting=params.weighting,
        robust=params.robust,
    )


@mcp.tool(
    name="ms_antenna_amp_stats",
    description=(
        "Per-antenna parallel-hand visibility amplitude statistics (raw DATA by default, or "
        "CORRECTED_DATA / MODEL_DATA): median, MAD, IQR, min, max, p95, near_zero_fraction, "
        "unflagged_fraction, and ratio_to_array_median sorted ascending by ratio to surface "
        "dead or hot unflagged antennas. Read-only; measures only, no pass/fail verdicts."
    ),
    annotations={
        "title": "Per-Antenna Visibility Amplitude Statistics",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_antenna_amp_stats(params: AntennaAmpStatsInput) -> ToolResult:
    """Compute per-antenna parallel-hand visibility amplitude statistics."""
    return await _run_tool(
        antenna_amp_stats.run,
        params.ms_path,
        field=params.field,
        spw=params.spw,
        scans=params.scans,
        datacolumn=params.datacolumn,
        exclude_autocorr=params.exclude_autocorr,
        max_rows=params.max_rows,
        near_zero_ratio=params.near_zero_ratio,
    )


@mcp.tool(
    name="ms_vis_amp_time_stats",
    description=(
        "Compact per-integration parallel-hand amplitude stats vs time (per-DDID "
        "chunked, honoring FLAG_ROW): median_amp, robust_sigma_amp, median_npts, "
        "and top_outliers ranked by per-field ratio_to_median with amp_median/amp_p95."
    ),
    annotations={
        "title": "Visibility Amplitude vs Time Statistics",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_vis_amp_time_stats(params: VisAmpTimeStatsInput) -> ToolResult:
    """Compute per-integration parallel-hand visibility amplitude statistics vs time.

    Reads per DATA_DESC_ID in bounded row chunks honoring FLAG_ROW, computes
    per-field baselines so multi-pointing mosaics do not false-trigger, and
    returns top_outliers with exact amp_median, amp_p95, npts, and ratio_to_median.
    """
    return await _run_tool(
        vis_amp_time_stats.run,
        params.ms_path,
        field=params.field,
        spw=params.spw,
        datacolumn=params.datacolumn,
        top_k=params.top_k,
    )


@mcp.tool(
    name="ms_calsol_stats",
    description=(
        "Caltable (G/B/K/Kcross/Df/Xf) diagnostics: active_flagged_frac (+ *_by_field), "
        "antennas_lost (+ *_by_field), outliers, amp_median/phase_mean_abs_max_deg "
        "(complex), delay_median_ns/delay_abs_max_ns (delay, KCROSS corr 0), npz_path."
    ),
    annotations={
        "title": "Calibration Solution Statistics",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_calsol_stats(params: CalsolStatsInput) -> ToolResult:
    """
    Inspect a CASA calibration table and return per-antenna or per-(antenna, SPW, field) diagnostics.

    Supports G, B, K, Kcross, Df/D, and Xf/X tables. Compact mode (default) returns
    per-antenna rollups (with signed max-abs phase_mean_deg and delay_ns),
    overall_flagged_frac, active_flagged_frac, active_flagged_frac_by_field,
    antennas_lost, antennas_lost_by_field, outliers, table-wide amp_median /
    phase_mean_abs_max_deg (complex) or delay_median_ns / delay_rms_ns /
    delay_abs_max_ns (delay; corr 0 only for KCROSS), and writes full arrays to
    `npz_path` for ms_calsol_stats_detail.

    Args:
        params.caltable_path: Path to the caltable directory.
        params.snr_min:       SNR threshold for low_snr outliers (default 3.0).
        params.amp_sigma:     Robust-sigma threshold for amp_outliers (default 5.0).
        params.verbosity:     'compact' (default) or 'full'.
        params.workdir:       Optional writable workdir for NPZ sidecar.

    Returns:
        JSON with table_type, axis metadata, active/overall flagged fractions,
        antennas_lost (+ *_by_field), outliers, scalar summaries, and npz_path.
    """
    return await _run_tool(
        calsol_stats.run,
        params.caltable_path,
        snr_min=params.snr_min,
        amp_sigma=params.amp_sigma,
        verbosity=params.verbosity,
        workdir=params.workdir or None,
    )


@mcp.tool(
    name="ms_calsol_stats_detail",
    description=(
        "Deep-dive reader over the {caltable}.calsol_stats.npz sidecar written by "
        "ms_calsol_stats. Returns the full per-(antenna, SpW, field) detail that the "
        "stats response caps: kind='low_snr'|'amp_outliers'|'antenna', filterable by "
        "antenna/spw/field. Use when a gate needs detail beyond the bounded summary."
    ),
    annotations={
        "title": "Calibration Solution Detail",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_calsol_stats_detail(params: CalsolStatsDetailInput) -> ToolResult:
    """
    Slice the raw NPZ sidecar from ms_calsol_stats for full outlier/antenna detail.

    The stats tool returns a bounded summary (worst-N rows + per-antenna rollups);
    this tool returns the complete enumeration from disk for a requested slice, so
    drilling into a flagged antenna or SPW needs no re-solve and no generated script.

    Args:
        params.npz_path: Path to the {caltable}.calsol_stats.npz sidecar.
        params.kind: 'low_snr', 'amp_outliers', or 'antenna'.
        params.antenna / params.spw / params.field: optional filters.
        params.max_rows: row cap (hard-limited to 300).

    Returns:
        JSON with kind, filters, n_total, n_returned, truncated, rows, thresholds.
    """
    return await _run_tool(
        calsol_stats_detail.run,
        params.npz_path,
        kind=params.kind,
        antenna=params.antenna,
        spw=params.spw,
        field=params.field,
        max_rows=params.max_rows,
    )


@mcp.tool(
    name="ms_calsol_plot",
    description=(
        "Bokeh HTML dashboard + NPZ export for a caltable. "
        "For human visual inspection; not used for automated decisions."
    ),
    annotations={
        "title": "Calibration Solution Dashboard",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_calsol_plot(params: CalsolPlotInput) -> ToolResult:
    """
    Generate a Bokeh HTML dashboard and NPZ file from a CASA calibration table.

    Calls ms_calsol_stats internally, saves raw arrays to {name}_stats.npz, and
    writes a self-contained Bokeh dashboard to {name}_dashboard.html. Dashboard
    layout adapts to table type: G (amplitude/phase per antenna), B (bandpass
    spectrum per antenna), K (delay per antenna).

    Args:
        params.caltable_path: Path to the caltable directory.
        params.output_dir:    Directory to write output files.

    Returns:
        JSON with npz_path, html_path, table_type, and axis dimensions.
    """
    return await _run_tool(calsol_plot.run, params.caltable_path, params.output_dir)


@mcp.tool(
    name="ms_plot_caltable_library",
    description=(
        "Plot an explicit list of CASA calibration tables in one call. "
        "Produces a Bokeh HTML dashboard and NPZ per table. "
        "Partial success: a bad table records an error entry rather than aborting the batch."
    ),
    annotations={
        "title": "Plot Calibration Table Library",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_plot_caltable_library(params: CalsolPlotLibraryInput) -> ToolResult:
    """
    Generate Bokeh HTML dashboards for an explicit list of caltables.

    Each table is plotted independently — a bad table (not found, wrong type,
    CASA error) records an error entry without aborting the rest of the batch.

    Args:
        params.caltable_paths: Ordered list of caltable paths to plot.
        params.output_dir:     Directory to write all HTML and NPZ files.

    Returns:
        JSON with a per-table plots list (status, html_path, npz_path,
        table_type, error), plus n_ok and n_error counts.
    """
    return await _run_tool(
        calsol_plot_library.run,
        params.caltable_paths,
        params.output_dir,
        _lock_path=[*params.caltable_paths, params.output_dir],
    )


@mcp.tool(
    name="ms_verify_import",
    description=(
        "Post-importasdm filesystem check: MS has table.info and .flagonline.txt is "
        "non-empty. Pure filesystem — no CASA. Gate before ms_apply_preflag."
    ),
    annotations={
        "title": "Verify ASDM Import",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_verify_import(params: VerifyImportInput) -> ToolResult:
    """
    Verify that ms_import_asdm completed successfully.

    Checks that the output MS exists and contains a table.info file,
    and that the online flag file exists and is non-empty.
    No CASA dependency — pure filesystem checks.

    Args:
        params.ms_path:          Expected path to the output MS directory.
        params.online_flag_file: Expected path to the .flagonline.txt file.

    Returns:
        JSON with ms_exists, ms_valid, flag_file_exists,
        flag_file_n_commands, and ready_for_preflag.
    """
    return await _run_tool(verify_import.run, params.ms_path, params.online_flag_file)


@mcp.tool(
    name="ms_workflow_status",
    description=(
        "State probe over MS + workdir/stage_log.jsonl: ms_valid, stages_completed, "
        "products_recorded, intents_populated, calibrators_ms_present, "
        "missing_precal_steps, initial_rflag_mode, final_solves_completed, "
        "fluxscale_required, corrected_populated_{target,calibrators}, "
        "target_{fields,applied_all_fields,spectrum_checked}, stokes, "
        "next_recommended_step (plus polcal_solves_completed/pol_applied_target for IQUV)."
    ),
    annotations={
        "title": "Workflow Status",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_workflow_status(params: WorkflowStatusInput) -> ToolResult:
    """State probe over MS + workdir for pipeline resumption.

    Tracks completed stages from workdir/stage_log.jsonl (including flagmanager
    restore invalidation and single-calibrator calmode='ap' completion) alongside
    live MS probes (intents, CORRECTED_DATA, target field coverage).
    """
    return await _run_tool(workflow_status.run, params.ms_path, params.workdir, params.stokes)


@mcp.tool(
    name="ms_gaincal_snr_predict",
    description=(
        "Predictive SNR for gaincal(solint='inf'). Per-SpW SNR using SEFD table "
        "for VLA/MeerKAT/uGMRT. Returns n_spw_below_threshold and recommendation_hint."
    ),
    annotations={
        "title": "Gaincal SNR Prediction",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_gaincal_snr_predict(params: GaincalSnrPredictInput) -> ToolResult:
    """Predictive SNR for gaincal solint selection."""
    from ms_inspect.tools import gaincal_snr_predict

    return await _run_tool(
        gaincal_snr_predict.run,
        params.ms_path,
        params.field,
        params.solint_seconds,
        params.snr_threshold,
        flux_jy=params.flux_jy,
    )


@mcp.tool(
    name="ms_image_stats",
    description=(
        "CASA image quality metrics: robust RMS, peak, sibling flat-noise peak/min/"
        "negative_to_peak_ratio, dynamic_range, residual_dynamic_range (flat-noise "
        "only on .pbcor), beam, pixels_per_beam_minor, edge_pb_max, mask/model "
        "residual ratios, residual_outer_pb_peak_*, .model positivity, cube planes."
    ),
    annotations={
        "title": "Image Statistics",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_image_stats(params: ImageStatsInput) -> ToolResult:
    """
    Phase 3, Tool 1: Quality metrics for a CASA image produced by tclean.

    Returns whole-image MAD-based robust RMS, peak, min, dynamic_range,
    detection label, restoring beam, pixels_per_beam_minor, edge_pb_max,
    sibling flat-noise .image peak/min/negative_to_peak_ratio (never mixing
    PB-corrected peak with flat-noise residual_rms_jy on .pbcor inputs),
    mask-partitioned and |model|>0 residual stats inside .pb >= pb_level,
    outer-PB residual peak stats, .model positivity metrics, optional PSF beam
    cross-check, per-plane `planes` for cubes/multi-Stokes, and optional PNG.

    Args:
        params.image_path: Path to the CASA image (e.g. imagename.image.pbcor).
        params.psf_path:   Optional path to the PSF image for beam cross-check.
        params.pb_level:   PB cutoff for science-region residual/flat-noise stats (default 0.1).
        params.png_path:   Optional output PNG path for plane 0.
        params.mask_path:  Optional CASA .mask path (auto-discovers sibling .mask).

    Returns:
        JSON envelope with image, flat-noise, residual, mask, model-positivity,
        beam, sampling, and (for cubes/multi-Stokes) per-plane metrics.
    """
    return await _run_tool(
        image_stats.run,
        params.image_path,
        params.psf_path,
        params.pb_level,
        params.png_path,
        params.mask_path,
    )


# ---------------------------------------------------------------------------
# Phase calibrator catalog lookup
# ---------------------------------------------------------------------------


class PhaseCalLookupInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ra_deg: float = Field(..., description="Target RA in decimal degrees (J2000).")
    dec_deg: float = Field(..., description="Target Dec in decimal degrees (J2000).")
    band_code: str | None = Field(
        None,
        description="VLA band code: P, L, C, X, U, K, Q. Omit for position-only match.",
    )
    array_config: str | None = Field(
        None,
        description="Array configuration: A, B, C, or D. Omit to skip quality filter.",
    )
    max_sep_deg: float = Field(
        0.5,
        description="Search radius in degrees (default 0.5).",
    )
    min_quality: str = Field(
        "W",
        description="Minimum quality code: P (best), S, W, C, X (unusable). Default W.",
    )
    freq_ghz: float | None = Field(
        None,
        gt=0,
        description=(
            "Observing frequency in GHz. Sets flux_estimate's band when band_code is "
            "omitted, and is the frequency of the power law when the list has no row there."
        ),
    )


@mcp.tool(
    name="ms_phase_cal_lookup",
    description=(
        "Cross-match a J2000 position against the bundled VLA phase calibrator catalog. "
        "Returns nearest qualifying source within max_sep_deg with quality codes and flux_estimate."
    ),
    annotations={
        "title": "Phase Calibrator Lookup",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_phase_cal_lookup(params: PhaseCalLookupInput) -> ToolResult:
    """
    Cross-match a J2000 sky position against the bundled VLA phase calibrator catalog.

    Returns the source within IDENTITY_ARCSEC of the position if there is one (whatever its
    band row or grade), else the nearest source within max_sep_deg that meets the
    band/config quality filter (if specified).  The quality codes follow the NRAO convention:
      P = <3% closure errors (best), S = 3-10%, W = 10%+ (phase-only),
      C = confused, X = do not use.

    Args:
        params.ra_deg:       Target RA in decimal degrees.
        params.dec_deg:      Target Dec in decimal degrees.
        params.band_code:    VLA band code (L, C, X, ...).  None = position match only.
        params.array_config: Array config (A/B/C/D).  None = skip quality filter.
        params.max_sep_deg:  Search radius in degrees (default 0.5).
        params.min_quality:  Minimum quality code (default W).
        params.freq_ghz:     Observing frequency in GHz (optional).

    Returns:
        Standard wire envelope (status='ok', completeness_summary, data, field_flags,
        warnings). data contains: found, iau_name, alt_name, ra_deg, dec_deg,
        separation_deg, position_match, pos_accuracy, band (if requested) with
        quality_A/B/C/D, flux_jy, uvmin_kl, uvmax_kl; band_note when the band has
        no row; bare flux_estimate (dict or None, with flag/note in field_flags).
    """
    match = _pcc.lookup_nearest(
        ra_deg=params.ra_deg,
        dec_deg=params.dec_deg,
        band_code=params.band_code,
        array_config=params.array_config,
        max_sep_deg=params.max_sep_deg,
        min_quality=params.min_quality,
    )

    if match is None:
        msg = (
            f"No qualifying phase calibrator within {params.max_sep_deg} deg "
            f"of RA={params.ra_deg:.4f} Dec={params.dec_deg:.4f}"
            + (f" at band {params.band_code}/{params.array_config}" if params.band_code else "")
        )
        env = response_envelope(
            tool_name="ms_phase_cal_lookup",
            ms_path="",
            data={
                "found": False,
                "iau_name": fmt_field(None, flag="UNAVAILABLE", note=msg),
                "alt_name": None,
                "ra_deg": None,
                "dec_deg": None,
                "separation_deg": None,
                "position_match": False,
                "pos_accuracy": None,
                "band": None,
                "band_note": None,
                "flux_estimate": fmt_field(None, flag="UNAVAILABLE", note=msg),
            },
            warnings=[msg],
            casa_calls=[],
        )
        return envelope_result(wire_envelope(env))

    e = match.entry
    band_data: dict | None = None
    if match.band:
        b = match.band
        band_data = {
            "band_code": b.band_code,
            "wavelength": b.wavelength,
            "quality_A": b.quality_A,
            "quality_B": b.quality_B,
            "quality_C": b.quality_C,
            "quality_D": b.quality_D,
            "quality_at_config": match.quality,
            "flux_jy": b.flux_jy,
            "uvmin_kl": b.uvmin_kl,
            "uvmax_kl": b.uvmax_kl,
        }
    sep_arcsec = match.separation_deg * 3600.0
    position_match = sep_arcsec <= _pcc.IDENTITY_ARCSEC
    band_note = None
    if params.band_code and match.band is None:
        where = (
            "matches the position"
            if position_match
            else f"is the nearest source, {match.separation_deg:.3f} deg away,"
        )
        band_note = (
            f"{e.iau_name} {where} but the list has no row at band "
            f"{params.band_code.upper()}; catalogued bands: {', '.join(sorted(e.bands)) or 'none'}."
        )
    est, est_flag, est_note = _pcc.expected_flux(
        e,
        params.freq_ghz,
        band_code=params.band_code,
        position_match=position_match,
        identity_exact=sep_arcsec < _pcc.EXACT_ARCSEC,
    )
    flux_estimate = fmt_field(est, flag=est_flag, note=est_note)  # type: ignore[arg-type]

    env = response_envelope(
        tool_name="ms_phase_cal_lookup",
        ms_path="",
        data={
            "found": True,
            "iau_name": e.iau_name,
            "alt_name": e.alt_name,
            "ra_deg": e.ra_deg,
            "dec_deg": e.dec_deg,
            "separation_deg": round(match.separation_deg, 6),
            "position_match": position_match,
            "pos_accuracy": e.pos_accuracy,
            "band": band_data,
            "band_note": band_note,
            "flux_estimate": flux_estimate,
        },
        warnings=[band_note] if band_note else [],
        casa_calls=[],
    )
    return envelope_result(wire_envelope(env))


# ---------------------------------------------------------------------------
# CASA task documentation / source lookup
# ---------------------------------------------------------------------------


class CasaTaskLookupInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_name: str = Field(..., description="CASA task name, e.g. 'tclean', 'flagdata'.")


@mcp.tool(
    name="ms_casa_task_lookup",
    structured_output=False,
    description=("Resolve a CASA task name to its casadocs API page and casa6 source URLs."),
    annotations={
        "title": "CASA Task Documentation Lookup",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_casa_task_lookup(params: CasaTaskLookupInput) -> str:
    """
    Resolve a CASA task name to its documentation and source URLs.

    Args:
        params.task_name: CASA task name (case-insensitive), e.g. 'tclean'.

    Returns:
        JSON envelope. data contains: task_name, section, docs_url, source_url.
        status=NOT_FOUND if the task is not in the bundled index (it may not
        exist, or may have been added to CASA since this index was built).
    """
    location = _cti.lookup(params.task_name)

    if location is None:
        result = {
            "status": "NOT_FOUND",
            "data": None,
            "warnings": [
                f"'{params.task_name}' is not in the bundled CASA task index. "
                "Check spelling, or the task may not exist in CASA."
            ],
        }
        return json.dumps(result, separators=(",", ":"))

    result = {
        "status": "OK",
        "data": {
            "task_name": location.task_name,
            "section": location.section,
            "docs_url": location.docs_url,
            "source_url": location.source_url,
        },
        "warnings": [],
    }
    return json.dumps(result, separators=(",", ":"))


class CasaTaskSpecInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str = Field(
        default="",
        description="CASA task name, e.g. 'statwt'. Empty returns the task names.",
    )
    param_names: list[str] | None = Field(
        default=None,
        description="Optional subset of parameter names to return (omit for all).",
    )


@mcp.tool(
    name="ms_casa_task_spec",
    description=(
        "Parameters of a CASA task (name, type, default, description, sub-parameter, "
        "must-exist input), from the task schemas made for the pinned CASA version. "
        "Pass param_names to fetch only named parameters; empty task lists the tasks. "
        "docs_path is the task's CASA Docs page (prose and examples); for a large page "
        "it is an index of pieces -- Read only the piece you need."
    ),
    annotations={
        "title": "CASA Task Parameters",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_casa_task_spec(params: CasaTaskSpecInput) -> ToolResult:
    """Parameters of casatasks.<task>, from the CASA task schemas."""
    from ms_inspect.tools import casa_task_spec as _cts

    return await _run_tool(_cts.run, task=params.task, param_names=params.param_names)


class CasaToolSpecInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str = Field(
        default="",
        description="casatools class, e.g. 'table'. Empty returns the classes ms_casa_tool serves.",
    )
    method: str = Field(
        default="",
        description="Method name, e.g. 'getcol'. Empty lists the class's methods with their tier.",
    )


@mcp.tool(
    name="ms_casa_tool_spec",
    description=(
        "Methods of an installed casatools class (v1: table): signature and docstring "
        "from the installed casatools, and the tier ms_casa_tool gives each method "
        "(read / copy / edit / never). Empty tool lists the served classes; empty "
        "method lists the class's methods."
    ),
    annotations={
        "title": "CASA Tool Methods",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def ms_casa_tool_spec(params: CasaToolSpecInput) -> ToolResult:
    """Methods of casatools.<tool>, from the installed class."""
    from ms_inspect.tools import casa_tool_spec as _cts

    return await _run_tool(_cts.run, tool=params.tool, method=params.method)


strip_schema_titles(mcp)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    init_server_logging("ms-inspect")
    transport = os.environ.get("RADIO_MCP_TRANSPORT", "stdio").lower()

    if transport == "http":
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
