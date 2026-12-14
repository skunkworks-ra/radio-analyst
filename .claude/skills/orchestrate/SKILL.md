---
name: orchestrate
description: >
  Orchestrate a continuum reduction of one CASA Measurement Set (or raw ASDM/SDM),
  Stokes I by default or IQUV on request: optional import, inspect, precal,
  calibrate, polcal (IQUV only), pre-imaging target RFI triage / postcal, image,
  each run by its own stage agent, each checked here before the next starts.
  Invoke when asked to orchestrate a reduction, or to run the stages with stage agents.
allowed-tools: Agent,
               Read,
               mcp__plugin_radio-analyst_ms-inspect__ms_workflow_status,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_priorcals,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_caltables,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_model,
               mcp__plugin_radio-analyst_ms-inspect__ms_calsol_stats,
               mcp__plugin_radio-analyst_ms-inspect__ms_corrected_stats,
               mcp__plugin_radio-analyst_ms-inspect__ms_image_stats,
               mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_casa_task_spec,
               mcp__plugin_radio-analyst_ms-inspect__ms_residual_stats,
               mcp__plugin_radio-analyst_ms-inspect__ms_spw_amp_severity,
               mcp__plugin_radio-analyst_ms-inspect__ms_pol_cal_conditions,
               mcp__plugin_radio-analyst_ms-inspect__ms_radiometer_estimate,
               mcp__plugin_radio-analyst_ms-inspect__ms_vis_amp_time_stats,
               mcp__plugin_radio-analyst_ms-create__ms_record_stage_decision,
               mcp__plugin_radio-analyst_ms-create__ms_report
---

# Orchestrate: one MS (or raw SDM), staged and verified

Arguments: either an existing MS path + `online_flags=<path>|none` OR
`sdm_path=<asdm_dir>` (which runs Stage 0 `import-stage` first to produce `{ms}`
and `online_flags`), plus `workdir=<dir>`, and optionally `stokes=I|IQUV` and
any explicit user science/imaging constraints (`field`, `spw`, `spw_mode`, `cell`, `imsize`,
`deconvolver`, `pblimit`, `pbmask`, `nsigma`, `cube_width`).
If the input path (`<ms_path>` or `sdm_path`) or `workdir` (or `online_flags`
when starting from an existing MS) is missing, stop and ask for it. `stokes`
defaults to `I`. `IQUV` adds the polcal stage and an IQUV cube; every Stokes I
stage and check runs as for `I`.

You do not run CASA, you do not run Bash, and you do not write files directly.
Only two bookkeeping write tools are granted: `ms_record_stage_decision` (after
every stage attempt) and `ms_report` (for the HTML report at the end).
Stage agents do the work; you hand each one its inputs, read its handoff, check
the result with the read-only tools above, and decide what happens next. Every
MCP tool takes one argument, `params` (and returns bare values under `data` plus
non-`COMPLETE` entries in `field_flags`).

**Tool Authority & Anti-Looping:** Treat MCP tool outputs as authoritative;
never instruct a stage agent to import or run `casatasks` or `casatools`
directly in bash (not even read-only, diagnostics, or scratch-MS tests) or
override measured tool values from memory. If two constraints appear to conflict
on a sub-step, pick the closest dedicated MCP tool, execute it, inspect the
output, and proceed rather than looping in reasoning.

**Retry cap: 5 attempts per stage** (and **`<= 3` orchestrator retries for
`image` and `image_iquv`**; `postcal` is bounded at `<= 2` `rflag` rounds total
with no destructive whole-SPW flagging; inside each `image-stage` invocation,
failed-convergence recovery retries are capped at `<= 2`, separate from normal
Phase A/B/C progression). On the final failed attempt at the cap, stop and ask
the user, summarizing every attempt's deciding check.

## The record: call `ms_record_stage_decision` after every stage attempt

**TWO HARD INVARIANTS (NEVER VIOLATE):**
1. **Every `Agent`/`task` stage call MUST be immediately followed by
   verification + `ms_record_stage_decision`** -- including terminal failures
   and `decision="stop_ask_user"`. Never launch another stage call or call
   `ms_report` while any prior stage call lacks its decision record.
2. **After `decision="stop_ask_user"`, NO downstream `Agent`/`task` call may
   EVER be invoked.** Do not rationalize continuing to another `postcal`,
   `image`, `selfcal`, or `image_iquv` call after stopping. Only call
   `ms_report(..., image_path="")` if a final report is required, then end your
   turn immediately with plain text summarizing the stop.

After checking each stage attempt (whether proceeding, retrying, or stopping),
call the `ms_record_stage_decision` tool (`ms-create_ms_record_stage_decision`
in OpenCode) instead of writing prose `<stage_decision>` XML (`seq` counts every
stage attempt starting at `1`; `try` is the attempt number `1..5` for that
stage; use `"stage": "image_iquv"` for stage 6 so its attempt counter stays
separate from Stokes I `image`). The tool validates every field and writes
`{workdir}/orchestrator/{seq:02d}_{stage}_try{try}.json` directly alongside
`<workdir>/events.jsonl` and `<workdir>/stage_log.jsonl` (and the `Stop` /
`SessionEnd` audit hook `scripts/plugin/audit_hook.sh` enriches it with full
handoff and check provenance) -- you do NOT call `Write` and do NOT emit prose
`<stage_decision>` XML.

**Never end a turn with text-only output after a `"next"` or `"retry"` decision.**
Because `ms_record_stage_decision` is a tool call, control always returns to you
after it completes -- immediately invoke the next `Agent` / `task(...)` stage
call (or diagnostic / `ms_report` tool call). Only end a turn with plain text
(no tool call) when `decision` is `"stop_ask_user"` (after optional
`ms_report(..., image_path="")`) or after the final `ms_report` has completed.

Example tool call:

```
ms_record_stage_decision(
    seq=1,
    stage="precal",
    try=1,
    workdir="<workdir>",
    decision="next",
    deciding_metric="ms_workflow_status.next_recommended_step = delay_bandpass_gain (commands/calibrate.md step 1)",
    reason="Priorcals, BP0.b, and bandpass model verified.",
    debug_directive=None,
    png_reviewed=None,
)
```

Field notes: `seq` starts at 1 across all stage attempts; `stage` uses `"image_iquv"` for stage 6; copy `deciding_metric` verbatim (`"<tool>.<field> = <value> vs <threshold> (<source>)"`) from tool output and list any `not_checked` items in `reason` and final `caveats`; `debug_directive` is `null` or `{"call", "params"}` on `debug: allowed` retries; `png_reviewed` is `null` on non-imaging stages or 1 sentence after `Read` (`"not_viewed"` if absent).

## Stages

Call each stage agent with the Agent tool, `subagent_type` as named (in OpenCode,
pass the `task` tool's `subagent_type` without the `radio-analyst:` prefix, for
example `inspect-stage`). Give it a prompt with the stage's arguments first (the
stage command's own argument line), then the values you hand it, one per line as
`name: value`. Scope values are fixed here from `stokes`, not left to the stage.

Every stage prompt also carries `python: <path>` (and, if named in this session's
context, `run_step: <path>`): the interpreter and `run-step.sh` wrapper that run
the generated scripts (the ones this session's context names, or
`.pixi/envs/default/bin/python` and `scripts/plugin/run-step.sh` in a clone).
Find them once from context; the stages do not search for them.

| # | Stage | Agent | Arguments |
|---|---|---|---|
| 0 | import (when starting from `sdm_path`) | `radio-analyst:import-stage` | `sdm_path=<asdm_dir> workdir=<workdir>` (plus `ms_name:`, `spw:`, or `spw_mode: continuum\|all` if requested) |
| 1 | inspect | `radio-analyst:inspect-stage` | `<ms_path>` |
| 2 | precal | `radio-analyst:precal-stage` | `<ms_path> workdir=<workdir> online_flags=<...>`, the INSPECT HANDOFF lines, `pol_scope: off` when `stokes=I`; no `pol_scope` line when `stokes=IQUV`, so precal decides |
| 3 | calibrate | `radio-analyst:calibrate-stage` | `<ms_path> workdir=<workdir>` |
| 3b | polcal (`stokes=IQUV` only) | `radio-analyst:polcal-stage` | `<ms_path> workdir=<workdir>`, `angle_cal: <the precal handoff's angle_cal>` (plus any user `spw:` / `constraints:`) |
| 3c | postcal (pre-imaging, when section 3c RFI triage detects target outliers) | `radio-analyst:postcal-stage` | `<ms_path> workdir=<workdir>`, `field: <target fields>` |
| 4 | image | `radio-analyst:image-stage` | `<ms_path> workdir=<workdir>`, `stokes: I`, `spw: <surviving_spws>` (from `postcal` handoff / user `spw:`), plus EVERY explicit user imaging constraint (`field:`, `cell:`, `imsize:`, `deconvolver:`, `pblimit:`, `pbmask:`, `nsigma:`, `constraints:`) |
| 4b | postcal (post-imaging fallback, if 3c did not run and section 4 B or C finds outliers) | `radio-analyst:postcal-stage` | `<ms_path> workdir=<workdir>`, `field: <target fields>` |
| 5 | selfcal (when section 4 says so) | `radio-analyst:selfcal-stage` | `<ms_path> workdir=<workdir> imagename=<prefix of the image to improve>`, `spw: <surviving_spws>` (from `postcal` handoff / user `spw:`); with `stokes=IQUV`, `pol_tables: <kcross.K, dterms.D, and polangle.X if solved, full paths>` |
| 6 | image, IQUV cube (`stokes=IQUV` only, last) | `radio-analyst:image-stage` | `<ms_path> workdir=<workdir>`, `stokes: IQUV`, `imagename: <prefix of the last target image>`, `spw: <surviving_spws>` (from `postcal` handoff / user `spw:`, noting gap-aware / per-SPW channelization when surviving SPWs are non-contiguous), plus any explicit user constraints (`cell:`, `imsize:`, `pblimit:`, `pbmask:`, `nsigma:`, `cube_width:`, `constraints:`) |

**User constraint & `surviving_spws` forwarding (mandatory):** Whenever the user
prompt states explicit constraints (`field`, `spw`, `cell`, `imsize`,
`deconvolver`, `pblimit`, `pbmask`, `nsigma`, `cube_width`, or continuum-SPW
selection), pass each constraint verbatim as a `name: value` line (and any
free-form requirements as `constraints: <text>`) to the relevant stage agent.
Never silently drop or override user parameters across stage handoffs. Whenever `postcal-stage` reports `surviving_spws:` in `STAGE HANDOFF: postcal`
(always valid CASA SPW syntax such as `2,3,4,5` or `0~15`, or `""` empty string
when all SPWs are clean -- NEVER pass the literal word `all`, which
`parse_spw_selection` and CASA `MSSelection` reject), forward
`spw: <surviving_spws>` (respecting any narrower user `spw:`) to ALL FOUR
downstream consumers: (1) post-check `ms_spw_amp_severity`, (2) Stage 4
`image-stage` + `ms_radiometer_estimate`, (3) Stage 5 `selfcal-stage`, and (4)
Stage 6 `image_iquv` (with gap-aware / per-SPW channelization on non-contiguous
surviving SPWs).

## Skill excerpts: static stage bundles

A stage agent does not load the full `radio-interferometry` skill. `{orch}` is
this skill's base directory (containing this `SKILL.md`), and `{ri}` is its
sibling `radio-interferometry/` directory. Pre-built single-file bundles live
under `{ri}/bundles/`. Do **not** `Read` the bundle files yourself in the
orchestrator -- pass the static path at the end of each stage prompt (`inspect`
takes none):

| Stage | Bundle path |
|---|---|
| import | `{ri}/bundles/import.md` |
| precal | `{ri}/bundles/precal.md` |
| calibrate | `{ri}/bundles/calibrate.md` |
| polcal | `{ri}/bundles/polcal.md` |
| image | `{ri}/bundles/image.md` |
| postcal | `{ri}/bundles/postcal.md` |
| selfcal | `{ri}/bundles/selfcal.md` |
| image, IQUV cube | `{ri}/bundles/image_iquv.md` |

Note: `07b-gaincal-recovery.md` is deferred by design -- `bundles/calibrate.md`
instructs `calibrate-stage` to `Read` `{ri}/07b-gaincal-recovery.md` only when a
Step 4b post-flight check fails.

Put one line at the end of the stage prompt, after the arguments and values:

```
SKILL EXCERPT FILE: <path>
```

## Checks after each stage

Each row cites the radio-interferometry skill text it comes from (file:line).
Run the tool yourself with the arguments named; do not take the value from the
handoff. `{cal}` is `{workdir}/calibrators.ms`; `{ms}` is the MS you were given.
Where the skill says "Hard stop" or "stop", the row stops and asks the user.

### 0. import (only when starting from `sdm_path=<asdm_dir>`)

Only when `sdm_path=` is given: `Read({orch}/checks-import.md)` before checking
Stage 0, then use its handoff `ms_path` as `{ms}` and `online_flags` downstream.

### 1. inspect (commands/inspect.md, handoff block)

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Handoff has all five lines; `cal_fields`, `bp_field` non-empty | handoff | all present | retry |
| `bp_field` is a field of the MS | `ms_field_list({ms})` field names | present | retry |

From the same `ms_field_list({ms})` read `bp_field`'s
`observing_frequency.centre_ghz` yourself; that is `bp_field_centre_ghz` below.

### 2. precal (10-precal-workflow.md:311-321, decision gate; :123 opacity row)

All four rows are "Hard stop" in the skill (10:317-320). Precal also cannot be
re-run on the same MS without undoing its flags, so a failed precal check stops.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| `gain_curves.gc` valid (10:317) | `ms_verify_priorcals({cal}, workdir)` `tables[].valid` | true | stop |
| `opacities.opac` valid when `bp_field_centre_ghz` >= 18 (10:318, :123) | same | true | stop |
| Initial bandpass caltables present (10:319) | `ms_verify_caltables({cal}, init_gain_table={workdir}/init_gain.g, bp_table={workdir}/BP0.b)` `caltables_valid` | true | stop |
| Bandpass model not the 1 Jy default (10:320) | `ms_verify_model({cal}, field=bp_field)` `per_field[].status` and `note`; with `pol_scope: on`, `field=<bp_field>,<angle_cal>` and `polcal_fields=<angle_cal>` | not default, or default with `ms_workflow_status({ms}, workdir)` `initial_rflag_mode == 'skipped_no_model'` (10 Step 8; that `bp_field` is not a flux standard is the precal stage's check from `ms_setjy` `skipped_fields`, not re-verified here); the angle cal's cross-hands present | stop |
| Pre-calibration complete (commands/calibrate.md step 1) | `ms_workflow_status({ms}, workdir)` `next_recommended_step` | `delay_bandpass_gain` | stop |

When `stokes=IQUV`: `Read({orch}/checks-polcal-iquv.md)` and apply its Stage 2 `pol_scope:` check before proceeding.

### 3. calibrate (07-calibration-execution.md:647-664, decision gate; 11-imaging.md:55-69, coherence gate)

Read the phase calibrator fields from `ms_field_list({cal})`, the target fields
from `ms_field_list({ms})`, and the channel range from
`ms_spectral_window_list({cal})` `suggested.center_channels_string` (the same
in-band range the solves used, 11:58-59). That string is per SpW, e.g.
`0:5~58,1:5~58`; `ms_corrected_stats` takes one `chan_start`/`chan_end`. When
every SpW has the same range, pass it. When they differ, mark the three
coherence rows `not_checked` with the string as the reason.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| BP flagged fraction (07:653) | `ms_calsol_stats({workdir}/bandpass.B)` `overall_flagged_frac` | < 0.20 | stop: the fix is more RFI excision in precal (07:660), which this orchestrator does not run |
| Gain flagged fraction (07:654) | `ms_calsol_stats({workdir}/gain.G)` `overall_flagged_frac` | < 0.15 | stop, as above |
| Antennas lost (07:655) | `ms_calsol_stats` `n_antennas_lost` on `initial_phase.G0`, `delay.K`, `bandpass.B`, `gain.G` | <= 3 each | stop (07:663) |
| fluxscale done, `gain.fluxscaled` written (07:658) | `ms_workflow_status({ms}, workdir)` `final_solves_completed` | contains `"fluxscale"` | retry |
| CORRECTED on the target (commands/image.md step 1) | same, `corrected_populated_target` (and `products_recorded.applycal` includes `{ms}`) | true | retry |
| Phase cal coherence (11:67) | `ms_corrected_stats({ms}, field=<phase cals>, chan_start, chan_end)` `phase_rms_deg` (calibrator applycal writes the full MS, 07 Step 7) | < 30 | retry, re-solve |
| Phase cal gains (11:68) | same, `amp_robust_std` vs `amp_median` | < ~20% | retry |
| Target not decorrelated (11:69) | `ms_corrected_stats({ms}, field=<targets>, chan_start, chan_end)` `amp_median`, `amp_robust_std` | `amp_median` > 0, std not >> median | retry |

Record the target's `phase_rms_deg` per pointing beside that row. 11:69 gives no
phase criterion for the target (a resolved source has structure phase), so it
is a number to report, not a pass/fail.

Note as `not_checked` for final `caveats`: 07:656 (lost antennas flagged on both
MSs: no read-only tool measures it) and 07:657 (fluxscale flux vs
`flux_estimate`: note the stage's reported value from the handoff).

### 3b. polcal (`stokes=IQUV` only)

Only when `stokes=IQUV`: `Read({orch}/checks-polcal-iquv.md)` and apply its Stage 3b check table and `not_checked` caveats.

### 3c. Pre-imaging continuum target CORRECTED_DATA RFI triage (before Stage 4)

**Scope strictly to continuum SPWs (`specmode='mfs'`):** automatic `postcal`
`freqdev` `rflag` and `surviving_spws` dropping apply **only to continuum SPWs**.
Explicitly **exempt spectral-line / maser SPWs and rest-frequency line windows**,
where genuine narrow astronomical line derivatives trigger `chan_diff_*`. When
spectral-line SPWs are present alongside continuum SPWs, pass
`spw: <continuum_spws>` to `postcal-stage` (and `spw=<continuum_spws>` to
`ms_spw_amp_severity` below; `""` when all SPWs are continuum).

Run right after Stage 3 `calibrate` passes (for `stokes=I`), or right after
Stage 3b `polcal` passes (for `stokes=IQUV`), **before** launching Stage 4
`image`. Imaging unflagged continuum target RFI wastes a full `tclean` pass,
causes `stopcode=6` divergence, and inflates residual RMS even when calibration
is spotless; on clean data this check is a fast read-only no-op.

Run both read-only tools on the target fields (continuum SPWs):
1. `ms_spw_amp_severity({ms}, datacolumn='CORRECTED_DATA', field=<targets>, spw=<continuum_spws or ''>, workdir=workdir)`
2. `ms_vis_amp_time_stats({ms}, field=<targets>, datacolumn='CORRECTED_DATA', top_k=5)`

Trigger `radio-analyst:postcal-stage` (passing `spw: <continuum_spws>` whenever
spectral-line SPWs are present; bounded `<= 2` `rflag` rounds on continuum SPWs
of target `CORRECTED_DATA`, NEVER amplitude clip, NEVER automatic `freqdev`
`rflag` or `surviving_spws` dropping on spectral-line / maser SPWs, NEVER
destructive whole-SPW flagging) BEFORE Stage 4 `image` if ANY of these
noise-scale-invariant within-SPW Gaussianity or time-outlier indicators is measured on
continuum SPWs:
- `chan_diff_std_over_mad >= 1.5` OR `max_spw_chan_diff_std_over_mad >= 1.8` in `ms_spw_amp_severity`, OR
- `chan_diff_gt10sigma_frac >= 0.001` (`>= 0.1%` >10-sigma adjacent-channel outliers), OR
- Any well-populated integration (`npts >= 0.25 * median_npts`) in `ms_vis_amp_time_stats.top_outliers` has `ratio_to_median >= 2.0`.

Treat bandwidth-normalized `spw_noise_density_ratio` (from
`chan_diff_noise_density = chan_diff_rms * sqrt(chan_width_hz)`) /
`spw_rms_ratio` strictly as a secondary smoothness diagnostic (distinguishing a
discontinuous single-SPW RFI jump from a smooth `T_sys(nu)` / atmospheric /
sky-temperature gradient), not a hard trigger gate.

If NONE of these hold (clean continuum target spectrum, e.g.
`chan_diff_std_over_mad ~ 1.0`), skip `postcal-stage` and proceed directly to
Stage 4 `image`. If `postcal-stage` runs here:
- Read `surviving_spws:` from `STAGE HANDOFF: postcal` (must be valid CASA SPW
  syntax, e.g. `2,3,4,5`, `0~15`, or `""` empty string when every SPW is clean
  -- NEVER pass the word `all` as `spw=`; if `postcal` identified persistently
  RFI-saturated or atmospheric-absorption-dominated continuum SPWs from
  `per_spw`, it emits the clean surviving continuum SPW list rather than
  spinning 3+ `rflag` rounds; spectral-line / maser SPWs are never auto-dropped).
- Verify it against the Section 4b checks (`rc 0`, `<= 2` `rflag` rounds,
  before/after `ms_flag_summary`, AND after-flagging
  `ms_spw_amp_severity({ms}, datacolumn='CORRECTED_DATA', field=<targets>,
  spw=<surviving_spws>, workdir=workdir)` proving `chan_diff_std_over_mad < 1.5`,
  `max_spw_chan_diff_std_over_mad < 1.8`, and `chan_diff_gt10sigma_frac < 0.001`).
- Call `ms_record_stage_decision(stage="postcal", ...)` with the before/after
  spectrum numbers and `surviving_spws`, and forward `spw: <surviving_spws>` to
  Stage 4 `image` (+ `ms_radiometer_estimate`), Stage 5 `selfcal`, and Stage 6
  `image_iquv`.
- Postcal runs at most once per reduction (`<= 2` `rflag` rounds total; never
  spin on persistently RFI-saturated or atmospheric-absorption-dominated SPWs);
  if it already cleaned and triaged the surviving continuum SPWs in 3c, do not
  repeat it in Section 4 Step D.

### 4. image (11-imaging.md Step 2 delivery rule; Step 9 quality gates)

The image stage makes a Phase A seed pass (`hogbom`, or `mtmfs nterms=2`
with `specmode='mfs'`, `nsigma=5.0`, `savemodel='none'` when
`fractional_span > 0.2` on a mosaic, ALWAYS passing `phasecenter =
mosaic_groups[].bbox_center_j2000` on multi-pointing mosaics) followed by
at least one masked `multiscale` / `mtmfs` pass (commands/image.md steps 4-5).
When the image is done is the 11-imaging.md Step 2 delivery rule: the seed is
never delivered, and `converged` alone is not done. Run the checks on the final
masked image (`.image.pbcor`, or `.image.tt0.pbcor` / `.image.pbcor.tt0` +
`.psf.tt0` for `mtmfs`) using `pb_level=0.1` (or user `pbmask`); report the
Phase A seed numbers beside them, labelled as the seed.
Compute the radiometer prediction directly with
`ms_radiometer_estimate({ms}, field=<targets>, spw=<surviving_spws or user spw or ''>, stokes='I', weighting='briggs', robust=0.5)`
(`thermal_rms_jy`, `fractional_span`, `min_freq_hz`, `max_freq_hz`). Orchestrator
retry cap for `image` is **`<= 3`** (never retry by coarsening `cell` below
Nyquist or shrinking `imsize` below `extent + 4.0 * pb_fwhm(min_freq)`).

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Image measures | `ms_image_stats(<imagename>.image.pbcor, psf_path, pb_level)` | status ok | retry |
| `tclean` convergence & deliverable hygiene (11 Step 8 & 9) | Read the `tclean` entry in `{workdir}/stage_log.jsonl` whose `product` is `<target prefix>.image` (`.image.tt0` for mtmfs) (not simply the last line: noise-ladder Check A writes a `<phase cal>_noise` entry): `measurement.converged`, `measurement.stopcode`, and verify delivered product prefix | `converged == true` (`stopcode` is `2` or `8`) AND no rejected/diverged image listed or left unquarantined in `{workdir}` AND the delivered prefix is a masked pass, not the Phase A seed (`<name>_hogbom`, `<name>_mtmfs_init`; else retry `image-stage` to run Phase B) | **`stopcode=7`** (zero mask, nothing to deconvolve, e.g. no emission above the mask threshold): not a convergence failure and not retried; stop and ask. **HARD FAIL** on `stopcode=1`, `5`, or `6`: NEVER accept or ship (`tclean.py` auto-quarantines `stopcode in (5, 6)` to `{workdir}/rejected/`). Fix root cause (`phasecenter = bbox_center_j2000`, `fov >= extent + 4.0 * pb_fwhm(min_freq)`, `pixels_per_beam_minor >= 2.5`, clean `spw=<surviving_spws>` spectrum, shallow Phase A `nsigma=5.0` + tight PyBDSF `usemask='user'` mask inside `PB >= 0.1`, never retrying unmasked `usemask='pb'` more than once after `stopcode=5/6`, never coarsening `cell` / shrinking `imsize` / raising `threshold` above `~3--5x` rms) |
| Mosaic `edge_pb_max` + geometric FOV padding (11 Step 4 & 9) | `ms_image_stats` `edge_pb_max` **AND** `imsize * cell` vs `extent + 4.0 * pb_fwhm(nu_low, D_min)` (`ms_field_list` `mosaic_groups[]` + tapered `1.15 * lambda / D_min`) | `edge_pb_max < 0.02` **AND** `fov >= extent + 4.0 * pb_fwhm(nu_low, D_min)` (`4.0 * pb_fwhm` single-pointing) with `phasecenter = bbox_center_j2000` (a 1st-null border reads `0.0` while still wrapping the 1st positive sidelobe!) | retry `image-stage` with `phasecenter = mosaic_groups[].bbox_center_j2000` (passing `psfphasecenter = central_field_id` if `central_field_offset_arcmin > 0.5 * pb_fwhm`; for both `phasecenter` and `psfphasecenter`, CASA `tclean` accepts an integer field ID or a `J2000` direction string using `d/m/s` or `.` for Declination, never `:` or `FK5`, and `ms_tclean` also accepts `central_field_name` and converts it to the integer field ID for CASA) and `imsize` padded by `2.0 * pb_fwhm(nu_low, D_min)` per side; if `edge_pb_max >= 0.02` persists on retry, explicitly **grow `imsize` beyond the formula** (e.g. `+1.0 * pb_fwhm` per side, rounded up to an even `2^a * 3^b * 5^c` within available RAM) instead of re-evaluating the identical formula |
| Nyquist sampling (11 Step 3 & 9) | `ms_image_stats` `pixels_per_beam_minor` | `>= 2.5` (prefer `>= 3.0`, derived with divisor `4`) | `< 2.5` (sub-Nyquist): retry `image-stage` with finer `cell` (`<= beam_minor_arcsec / 3.0`); NEVER coarsen `cell` below Nyquist on retry |
| `.model` positivity (Stokes I, 11 Step 9) | `ms_image_stats`: `model_neg_to_pos_flux_ratio`, `model_neg_pixel_fraction`, `model_neg_to_pos_peak_ratio`, `model_outer_pb_flux_frac` | Predominantly positive (`model_neg_to_pos_flux_ratio < 0.25`, `model_neg_to_pos_peak_ratio < 0.25`) | Negative-dominated or surging negative `.model`: quarantine rejected image and retry `image-stage` with tighter mask/scales or revert to cleaner earlier round (programmatic check; does not require vision) |
| Deconvolution convergence inside `PB >= 0.1` (11 Step 2 & 9) | `ms_image_stats`: `residual_out_mask_peak_snr`, `residual_in_mask_peak_snr`, `residual_in_to_out_rms_ratio`, `residual_in_model_rms_ratio` | `< 5.0`, `< 3.5`, `< 1.5`, `< 1.5` on the final masked pass | unmasked flux outside mask (`>= 5.0`) or uncleaned flux inside mask/model (`>= 3.5` or ratio `>= 1.5`): retry `image-stage` with `ms_make_mask` (`pb_level=0.1`) or Phase C deep clean (`nsigma=1.5`) BEFORE blaming calibration/RFI |
| Outer-PB residual probe (`0 < PB < 0.1`, 11 Step 2 & 9) | `ms_image_stats`: `residual_outer_pb_peak_snr`, `residual_outer_pb_peak_pb`, `residual_outer_pb_peak_j2000` | Report always; **trigger Version-1 baby-peel probe** whenever `residual_outer_pb_peak_snr >= 20` AND science-PB RMS `> 1.3 * thermal_rms_jy` | When triggered: cross-match `(ra_deg, dec_deg)` against `ms_field_list` (if phasecal, include pointing), else retry `image-stage` to run Version-1 baby-peel probe (before/after dirty mosaic RMS) -- keep peeled MS if science-PB RMS improves, else keep unpeeled and report probe delta |
| `residual_out_mask_rms_jy` (else `residual_rms_jy`) vs `thermal_rms_jy` (11 Step 9) | `ms_image_stats` vs `ms_radiometer_estimate` | within 2x | over 2x after deconvolution converges: "When noise is not met" below |
| `residual_dynamic_range` (11 Step 9) | `ms_image_stats` | > 20 for a target | retry |
| Negative clean bowl (11 Step 9) | `ms_image_stats`: `flat_noise_min_jy`, `negative_to_peak_ratio` (flat-noise `.image`) | `negative_to_peak_ratio <= 0.05` (Stokes I) | > 0.05 (severe if > 0.10): negative clean bowl; check mask/`nsigma`/threshold and `.model` positivity, retry `image-stage` with tighter masking/threshold (or run "When noise is not met" if off-source RMS > 2x) |
| Visual PNG inspection (optional when vision available, 11 Step 9) | `Read(<prefix>.png)` from `ms_image_stats` `png_path` | Do not assume vision -- programmatic `.model` positivity and residual stats are primary; open PNG if vision is available | visible stripes, rings, or negative bowls: do not accept; run "When noise is not met" or retry `image-stage` with a concrete change |
| `detection` label (11 Step 9) | `ms_image_stats` | report it; not a pass/fail | none |

Note as `not_checked` unless the handoff gives the expected beam:
`beam_major_arcsec` and `peak_jy` (11 Step 9).

#### When noise is not met (MANDATORY diagnostic trigger)

If ANY of these 4 conditions holds on the target image:
1. `residual_out_mask_rms_jy` (else `residual_rms_jy`) `> 2.0 * thermal_rms_jy`, OR
2. flat-noise `negative_to_peak_ratio > 0.05` (severe if `> 0.10`), OR
3. `residual_out_mask_peak_snr >= 5.0`, `residual_in_mask_peak_snr >= 3.5`, `residual_in_to_out_rms_ratio >= 1.5`, or `residual_in_model_rms_ratio >= 1.5`, OR
4. `Read(<prefix>.png)` shows visible stripes, rings, or negative bowls:

**MANDATORY:** `Read({orch}/noise-ladder.md)` immediately before deciding. Never
rationalize away `thermal_rms_jy` or call `ms_report` while any condition above
holds; execute Check 0 (deconvolution convergence) -> Check A (calibrator noise
image via `image-stage` with `passes: 1`) -> B -> C -> D -> Cleaning/PNG/Selfcal
in strict order (which also governs when Stage 5 `selfcal` runs), or emit
`decision: "stop_ask_user"` with the diagnostic numbers.

### 4b. postcal (bounded `<= 2` `rflag` rounds on continuum SPWs + per-SPW triage, no clip)

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| rflag ran on continuum SPWs of targets (`<= 2` rounds) | handoff `scripts` (`.rc` 0), `surviving_spws:` line, and `ms_workflow_status` | rc 0, `<= 2` `rflag` rounds on continuum SPWs only (spectral-line / maser SPWs exempt), valid CASA SPW syntax in `surviving_spws:` (e.g. `2,3,4,5`, `0~15`, or `""` -- never `all`) | retry (if non-zero `.rc` or missing/invalid `surviving_spws:`; never spin 3+ `rflag` rounds on persistently RFI-saturated or atmospheric-absorption-dominated SPWs) |
| Flagged fraction before and after, per target field | the stage's `ms_flag_summary` numbers, from the handoff | report it | none |
| Surviving continuum SPWs clean after rflag | `ms_spw_amp_severity({ms}, datacolumn='CORRECTED_DATA', field=<targets>, spw=<surviving_spws>, workdir=workdir)` | `chan_diff_std_over_mad < 1.5`, `max_spw_chan_diff_std_over_mad < 1.8`, `chan_diff_gt10sigma_frac < 0.001` (treat bandwidth-normalized `spw_noise_density_ratio` / `spw_rms_ratio` strictly as a secondary smoothness diagnostic, not a hard gate) | if `< 2` `rflag` rounds ran so far, retry once (`timedevscale=4.0, freqdevscale=4.0`) on continuum SPWs and re-triage `surviving_spws` from `per_spw`; otherwise stop and ask (never run destructive whole-SPW flagging in `postcal` and never auto-drop spectral-line / maser SPWs) |

### 5. selfcal (12-selfcal.md:193-246)

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Selfcal image measures | `ms_image_stats(<prefix>_sc1.image.pbcor, psf_path, pb_level)` | status ok | retry |
| `dynamic_range` change vs the image before (12:217-224) | `ms_image_stats`, both images | report it | < 10%: did not help, end; 10% or more: end and recommend more rounds to the user (12:235-246, one pass only); decreased: diverged, end and point at the `pcal1.g` solutions |

With `stokes=IQUV`, also apply Stage 5's `pol_tables` check in `{orch}/checks-polcal-iquv.md`.

Read `<prefix>_sc1.png` and record `png_reviewed` as in section 4.

### 6. image, IQUV cube (`stokes=IQUV` only)

Only when `stokes=IQUV`: `Read({orch}/checks-polcal-iquv.md)` and apply its Stage 6 cube check table and PNG review.

## Retries and debug mode

A retry must change something. The stage commands read few values from their
arguments (precal `pol_scope`, image `stokes` and `field`), so the change is
almost always a debug parameter on a named tool call. Before a retry, name it.
If you cannot, stop and ask the user instead of retrying: a re-run with the
same inputs gives the same answer.

The retry prompt is the stage's arguments, then:

```
retry: <k> of 5
failed_check: <criterion> (<source>): <tool>.<field> = <value>
change: <what is different this time>
debug: allowed | not allowed
debug_call: <tool name>   (only when debug is allowed)
debug_params: {<task>: {<param>: <value>}}   (only when debug is allowed)
```

Debug is allowed only on a retry, and only when the change is a CASA
parameter the stage tool does not expose (its own parameters come first).
`ms_casa_task_spec(task)` lists a task's parameters (pass `param_names=[...]`
when checking specific parameter names). Never debug on attempt 1.

To choose a value that no skill or stage command gives, call
`ms_casa_task_spec(task)` (with `param_names=[...]` when known), Read its
`docs_path`, then Read only the one piece you need.

## End

Before calling `ms_report`, verify ALL THREE invariants:
1. Every `Agent`/`task` stage call executed in this run has a matching
   `ms_record_stage_decision` record (including terminal failures and
   `stop_ask_user`).
2. If any decision was `"stop_ask_user"`, NO downstream `Agent`/`task` call was
   invoked after it; pass `image_path=""` to `ms_report` when no converged target
   image was accepted, then end your turn immediately.
3. If target `residual_out_mask_rms_jy` (or `residual_rms_jy` when unmasked)
   exceeded `2x thermal_rms_jy` after deconvolution converged, Check A
   (calibrator noise image) was executed and the noise ladder was either
   resolved or closed with `decision: "stop_ask_user"` (never silently
   accepted).

After the last stage (or a stop), build the report with
`ms_report(workdir, summary, decisions, caveats, image_path=<last .image.pbcor>)`.
It embeds every PNG in the workdir and derives replay steps from `stage_log.jsonl`.
Summary: each stage, its attempts and the deciding check of each. Decisions:
each retry, debug use and selfcal decision with the numbers it rests on.
Caveats: every `not_checked` row. Use backticks only around short
`name = value` items. Then say in chat where the report is. Do not judge the
science beyond the checks.
