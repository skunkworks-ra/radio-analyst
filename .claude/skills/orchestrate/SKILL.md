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
defaults to `I`. `IQUV` adds the polcal stage and an IQUV continuum image (stage 6); every Stokes I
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

**Retry cap: 5 attempts per stage** (for `image` and `image_iquv`, capped at
`<= 3` orchestrator input-fix retries; noise-ladder Check A calibrator
diagnostic and Check D post-postcal `_rflag` re-image are separate from
input-fix retries, but all `stage="image"` calls share `ms_record_stage_decision`'s
hard `try <= 5` ceiling: `1` initial + input-fix retries + Check A + Check D
`<= 5`, so if already at `try == 5` emit `decision="stop_ask_user"`; `postcal`
is bounded at `<= 2` cumulative `rflag` rounds total with no destructive
whole-SPW flagging; inside each `image-stage` invocation, failed-convergence
recovery retries are capped at `<= 2`, separate from normal Phase A/B/C
progression). On the final failed attempt at the cap, stop and ask the user,
summarizing every attempt's deciding check.

## The record: call `ms_record_stage_decision` after every stage attempt

**TWO HARD INVARIANTS (NEVER VIOLATE):**
1. **Every `Agent`/`task` stage call MUST be immediately followed by
   verification + `ms_record_stage_decision`** -- including terminal failures
   and `decision="stop_ask_user"`. Never launch another stage call or call
   `ms_report` while any prior stage call lacks its decision record.
2. **After `decision="stop_ask_user"`, NO downstream `Agent`/`task` call may
   EVER be invoked.** Do not rationalize continuing to another `postcal`,
   `image`, `selfcal`, or `image_iquv` call after stopping. Only call
   `ms_report(..., image_path=<last accepted .image.pbcor, or "" when no target image was accepted>)`
   if a final report is required, then end your turn immediately with plain
   text summarizing the stop.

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
`ms_report(..., image_path=<last accepted .image.pbcor, or "" when no target image was accepted>)`)
or after the final `ms_report` has completed.

Example tool call:

```
ms_record_stage_decision(
    seq=1,
    stage="precal",
    try=1,
    workdir="<workdir>",
    decision="next",
    deciding_metric="ms_workflow_status.next_recommended_step = delay_bandpass_gain (10-precal-workflow.md T.done)",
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
| 2 | precal | `radio-analyst:precal-stage` | `<ms_path> workdir=<workdir> online_flags=<...>`, the INSPECT HANDOFF lines, `pol_scope: off` when `stokes=I` (omit when `stokes=IQUV` so precal decides), plus explicit user `spw:` if requested and NOT already split by Stage 0 `import-stage` (orchestrated runs always split `calibrators.ms`) |
| 3 | calibrate | `radio-analyst:calibrate-stage` | `<ms_path> workdir=<workdir>` (plus explicit user `spw:` if requested and NOT already split by Stage 0) |
| 3b | polcal (`stokes=IQUV` only) | `radio-analyst:polcal-stage` | `<ms_path> workdir=<workdir>`, `angle_cal: <the precal handoff's angle_cal>` (plus any user `spw:` if not already split by Stage 0 / `constraints:`) |
| 3c | postcal (pre-imaging, when section 3c RFI triage detects target outliers) | `radio-analyst:postcal-stage` | `<ms_path> workdir=<workdir>`, `field: <target fields>`, `spw: <continuum_spws or user spw (if not split in Stage 0) or "">`, `force_rflag: true` |
| 4 | image | `radio-analyst:image-stage` | `<ms_path> workdir=<workdir>`, `stokes: I`, `spw: <surviving_spws or continuum_spws or user spw (if not split in Stage 0) or "">`, plus EVERY explicit user imaging constraint (`field:`, `cell:`, `imsize:`, `deconvolver:`, `pblimit:`, `pbmask:`, `nsigma:`, `constraints:`) |
| 4b | postcal (post-imaging fallback, if 3c did not run and noise-ladder B or C finds outliers) | `radio-analyst:postcal-stage` | `<ms_path> workdir=<workdir>`, `field: <target fields>`, `spw: <continuum_spws or user spw (if not split in Stage 0) or "">`, `force_rflag: true` |
| 5 | selfcal (when section 4 says so) | `radio-analyst:selfcal-stage` | `<ms_path> workdir=<workdir> imagename=<prefix of the image to improve>`, `spw: <surviving_spws or continuum_spws or user spw (if not split in Stage 0) or "">`; with `stokes=IQUV`, `pol_tables: <kcross.K, dterms.D, and polangle.X if solved, full paths>` |
| 6 | image, IQUV continuum (`stokes=IQUV` only, last, after Stage 5 selfcal -- or after Stage 4 if selfcal was skipped) | `radio-analyst:image-stage` | `<ms_path> workdir=<workdir>`, `stokes: IQUV`, `imagename: <prefix of the accepted Stokes I target image>_iquv` (`<prefix>_sc1_iquv` when Stage 5 improved DR without rollback, else `<Stage 4 delivered prefix>_iquv` after skip, clean stop, or verified rollback), `spw: <surviving_spws or continuum_spws or user spw (if not split in Stage 0) or "">`, plus any explicit user constraints (`cell:`, `imsize:`, `pblimit:`, `pbmask:`, `nsigma:`, `constraints:`) |

**User constraint & `surviving_spws` forwarding (mandatory):** Whenever the user
prompt states explicit constraints (`field`, `spw`, `cell`, `imsize`,
`deconvolver`, `pblimit`, `pbmask`, `nsigma`, `cube_width`, or continuum-SPW
selection), pass each constraint verbatim as a `name: value` line (and any
free-form requirements as `constraints: <text>`) to the relevant stage agent
(exception: if Stage 0 `import-stage` already split `spw:` into `continuum.ms`,
do **not** re-forward the pre-split `spw:` to Stages 2--6 because `continuum.ms`
SPWs are renumbered from `0`; use `continuum_spws` from Stage 0's handoff instead).
Never silently drop or override user parameters across stage handoffs. Whenever `postcal-stage` reports `surviving_spws:` in `STAGE HANDOFF: postcal`
(whole-SPW ID/range CASA syntax such as `2,3,4,5` or `0~15`, no `:` or `*`; `""`
ONLY when input `spw:` was `""` and every SPW survived; `"none"` ONLY on a
hard stop when no clean surviving continuum SPWs remain -- NEVER pass the
literal word `all`, which `parse_spw_selection` and CASA `MSSelection` reject),
forward
`spw: <surviving_spws>` (respecting any narrower user `spw:`) to ALL FOUR
downstream consumers: (1) post-check `ms_spw_amp_severity`, (2) Stage 4
`image-stage` + `ms_radiometer_estimate`, (3) Stage 5 `selfcal-stage`, and (4)
Stage 6 `image_iquv` (IQUV continuum).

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
| image, IQUV continuum | `{ri}/bundles/image.md` |

Note: `07b-gaincal-recovery.md` is deferred by design -- `bundles/calibrate.md`
instructs `calibrate-stage` to `Read` `{ri}/07b-gaincal-recovery.md` only when a
`C8a` or `C13r` check fails.

Put one line at the end of the stage prompt, after the arguments and values:

```
SKILL EXCERPT FILE: <path>
```

## Checks after each stage

Each row cites the radio-interferometry skill text it comes from.
Run the tool yourself with the arguments named; do not take the value from the
handoff. `{cal}` is `{workdir}/calibrators.ms` when `ms_workflow_status.calibrators_ms_present == true`, else `{ms}` (in-place `do_split=False`); `{ms}` is the MS you were given.
Where the skill says "Hard stop" or "stop", the row stops and asks the user.

### 0. import (only when starting from `sdm_path=<asdm_dir>`)

Only when `sdm_path=` is given: `Read({orch}/checks-import.md)` before checking
Stage 0, then use its handoff `ms_path` as `{ms}`, `online_flags` as
`online_flags`, and `continuum_spws` (in `{ms}`'s SPW numbering; never re-forward
pre-split user `spw:` once Stage 0 split `continuum.ms`) downstream.

### 1. inspect (commands/inspect.md, handoff block)

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Handoff has all five lines; `cal_fields`, `bp_field` non-empty | handoff | all present | retry |
| `bp_field` is a field of the MS | `ms_field_list({ms})` field names | present | retry |

From the same `ms_field_list({ms})` read `bp_field`'s
`observing_frequency.centre_ghz` yourself; that is `bp_field_centre_ghz` below.

### 2. precal (10-precal-workflow.md Precal algorithm and Thresholds)

All five rows follow `T.priorcals`, `T.model`, and `T.done` in `10-precal-workflow.md`.
Precal also cannot be re-run on the same MS without undoing its flags, so a
failed precal check stops.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| `gain_curves.gc` valid (`T.priorcals`) | `ms_verify_priorcals({cal}, workdir)` `tables[].valid` | true | stop |
| `opacities.opac` valid when `bp_field_centre_ghz >= 18` (`T.priorcals`) | same | true | stop |
| Initial bandpass caltables present (`P9`) | `ms_verify_caltables({cal}, init_gain_table={workdir}/init_gain.g, bp_table={workdir}/BP0.b)` `caltables_valid` | true | stop |
| Bandpass model not the 1 Jy default (`T.model`) | `ms_verify_model({cal}, field=bp_field)` `per_field[].status` and `note`; with `pol_scope: on` and `angle_cal != none`, `field=<bp_field>,<angle_cal>` and `polcal_fields=<angle_cal>` | not default, or default with `ms_workflow_status({ms}, workdir)` `initial_rflag_mode == 'skipped_no_model'` (`P10`; that `bp_field` is not a flux standard is the precal stage's check from `ms_setjy` `skipped_fields`, not re-verified here); when `angle_cal != none`, the angle cal's cross-hands present | stop |
| Pre-calibration complete (`T.done`) | `ms_workflow_status({ms}, workdir)` `missing_precal_steps`, `next_recommended_step` | `[]` and `delay_bandpass_gain` | stop |

When `stokes=IQUV`: `Read({orch}/checks-polcal-iquv.md)` and apply its Stage 2 `pol_scope:` check before proceeding.

### 3. calibrate (`07-calibration-execution.md` `T.gate` / `T.ant_intersection`; `11-imaging.md` `Step 0.5` / `T.coherence`)

Read the phase calibrator fields (or primary flux calibrator when single-calibrator MS has no separate phase cal) from `ms_field_list({cal})`, the target fields
from `ms_field_list({ms})`, and the channel range from
`ms_spectral_window_list({cal})` `suggested.center_channels_string` (the same
in-band range the solves used, `11-imaging.md` `Step 0.5`). That string is per SpW, e.g.
`0:5~58,1:5~58`; `ms_corrected_stats` takes one `chan_start`/`chan_end`. When
every SpW has the same range, pass it. When they differ, mark the three
coherence rows `not_checked` with the string as the reason. Let `{final_gain}` be
`{workdir}/gain.fluxscaled` when `fluxscale_required == true`, else `{workdir}/gain.G`.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| BP flagged fraction (`T.gate`) | `ms_calsol_stats({workdir}/bandpass.B)` `overall_flagged_frac` | < 0.20 | stop: the fix is more RFI excision in precal, which this orchestrator does not run |
| Gain flagged fraction (`T.gate`) | `ms_calsol_stats({workdir}/gain.G)` `overall_flagged_frac` (and `{final_gain}` if distinct) | < 0.15 | stop, as above |
| Antennas lost (`T.gate`) | `ms_calsol_stats` `n_antennas_lost` on `initial_phase.G0`, `delay.K`, `bandpass.B`, `gain.G` (and `{final_gain}` if distinct) | <= 3 each | stop (`T.gate`) |
| Antenna-set intersection (`T.ant_intersection`) | `len(common) / n_antennas_in_main_table` across `delay.K`, `bandpass.B`, `{final_gain}` (`surviving = {ant_names[i] for f is not None and f < 1.0}`) | >= 0.50 | stop (`T.ant_intersection`) |
| Final solves complete (`T.done`) | `ms_workflow_status({ms}, workdir)` `fluxscale_required`, `final_solves_completed`, `next_recommended_step` | `next_recommended_step != "delay_bandpass_gain"` (`"fluxscale"` in `final_solves_completed` when `fluxscale_required == true`) | retry |
| CORRECTED on the target (`T.done`) | same, `corrected_populated_target` (and `products_recorded.applycal` includes `{ms}`) | true | retry |
| Phase cal coherence (`11-imaging.md` `T.coherence`) | `ms_corrected_stats({ms}, field=<phase cals or flux cal on single-cal MS>, chan_start, chan_end)` `phase_rms_deg` (calibrator applycal writes the full MS, `07` Step 7) | < 30 | retry, re-solve |
| Phase cal gains (`11-imaging.md` `T.coherence`) | same, `amp_robust_std` vs `amp_median` | < ~20% | retry |
| Target not decorrelated (`11-imaging.md` `T.coherence`) | `ms_corrected_stats({ms}, field=<targets>, chan_start, chan_end)` `amp_median`, `amp_robust_std` | `amp_median` > 0, std not >> median | retry |

Record the target's `phase_rms_deg` per pointing beside that row. `11-imaging.md` `Step 0.5` gives no
phase criterion for the target (a resolved source has structure phase), so it
is a number to report, not a pass/fail.

Note as `not_checked` for final `caveats`: `C5` / `T.dead_ant` (lost antennas flagged on both
MSs: no read-only tool measures it), `T.fluxscale` (fluxscale flux vs
`flux_estimate`: note the stage's reported value from the handoff), and
`T.flag_jump` (before/after `applycal` flag deltas: note the stage's reported
values from the handoff).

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

Run both read-only tools on the target fields (continuum SPWs; omit pre-split `user spw` whenever Stage 0 `import-stage` already split `continuum.ms`):
1. `ms_spw_amp_severity({ms}, datacolumn='CORRECTED_DATA', field=<targets>, spw=<continuum_spws or user spw (if not split in Stage 0) or ''>, workdir=workdir)`
2. `ms_vis_amp_time_stats({ms}, field=<targets>, spw=<continuum_spws or user spw (if not split in Stage 0) or ''>, datacolumn='CORRECTED_DATA', top_k=5)`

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
Stage 4 `image`. If `postcal-stage` runs here (`13-postcal-rfi-flagging.md`
`R1`--`R6`, passing `spw: <continuum_spws or user spw (if not split in Stage 0) or "">` and
`force_rflag: true`):
- Read `surviving_spws:` from `STAGE HANDOFF: postcal` (whole-SPW ID/range CASA
  syntax, e.g. `2,3,4,5` or `0~15`, `""` ONLY when input `spw:` was `""` and
  every SPW survived, or `"none"` on a hard stop when no clean surviving
  continuum SPWs remain -- NEVER `'all'`; spectral-line / maser SPWs are never
  auto-dropped).
- Verify it against the Section 4b checks (if `status: stopped` or
  `surviving_spws: none`, record `decision="stop_ask_user"` without calling
  `ms_spw_amp_severity(spw="none")`; otherwise verify `rc 0`, `<= 2` `rflag`
  rounds, before/after `ms_flag_summary`, after-flagging
  `ms_spw_amp_severity({ms}, datacolumn='CORRECTED_DATA', field=<targets>,
  spw=<surviving_spws>, workdir=workdir)` against `13-postcal-rfi-flagging.md`
  `T.spectrum`, and re-run `ms_vis_amp_time_stats({ms}, field=<targets>,
  spw=<surviving_spws>, datacolumn='CORRECTED_DATA', top_k=5)` recording the
  before/after `top_outliers` delta as a diagnostic note).
- Call `ms_record_stage_decision(stage="postcal", ...)` with the before/after
  spectrum/time numbers and `surviving_spws`, and forward
  `spw: <surviving_spws>` to Stage 4 `image` (+ `ms_radiometer_estimate`),
  Stage 5 `selfcal`, and Stage 6 `image_iquv`.
- Postcal occupies at most one slot per reduction (either Stage 3c or Stage 4b,
  never both; `<= 2` cumulative `rflag` rounds total across attempt + any
  single-round retry with `max_rounds: 1`); if it already ran in 3c, do not
  repeat it in Section 4 Step D.

### 4. image (11-imaging.md Imaging algorithm and Thresholds)

The image stage runs the 11-imaging.md Imaging algorithm and delivers its last
kept masked pass with every failing `T.gates` row listed (A14). The Phase A seed
is never delivered. Compute the radiometer prediction with
`ms_radiometer_estimate({ms}, field=<targets>, spw=<surviving_spws or continuum_spws or user spw (if not split in Stage 0) or ''>, stokes='I', weighting='briggs', robust=0.5)`
(`thermal_rms_jy`, `fractional_span`, `min_freq_hz`, `max_freq_hz`). Orchestrator
input-fix retry cap for `image` is `<= 3` (separate from noise-ladder Check A
calibrator diagnostic and Check D `_rflag` re-image, all sharing the hard
`try <= 5` `ms_record_stage_decision` ceiling for `stage="image"`), and every
rerun names its change.

1. **Hygiene.** Read the `tclean` entry in `{workdir}/stage_log.jsonl` whose
   `product` is `<target prefix>.image` (`.image.tt0` for mtmfs), not simply the
   last line (noise-ladder Check A writes a `<phase cal>_noise` entry). Pass:
   `converged == true` (`stopcode` 2 or 8), the delivered prefix is a masked pass
   (not `<name>_hogbom` or `<name>_mtmfs_init`), and no rejected image is left
   outside `{workdir}/rejected/`.
   - `stopcode=7` -> stop and ask. Not retried.
   - `stopcode` 1, 5, 6, or the stage crashed -> rerun `image-stage` with a named
     change (11 Step 8 recovery list).
2. **Measure.** `ms_image_stats(<delivered>.image.pbcor` (or `.image.tt0.pbcor`
   / `.image.pbcor.tt0` + `.psf.tt0` for mtmfs)`, psf_path, pb_level=0.1` (or
   user `pbmask`)`)`. Read every 11 `T.gates` row.
3. **Input fixes (rerun `image-stage`):**
   - `edge_pb_max >= 0.02` or `fov < extent + 4.0 * pb_fwhm(nu_low, D_min)` ->
     `phasecenter = mosaic_groups[].bbox_center_j2000` (`psfphasecenter =
     central_field_id` if `central_field_offset_arcmin > 0.5 * (pb_fwhm_arcsec / 60.0)`) and
     `imsize` padded by `2.0 * pb_fwhm(nu_low, D_min)` per side. Still failing
     -> grow `imsize` by `+1.0 * pb_fwhm` per side (even `2^a * 3^b * 5^c`,
     within RAM). `phasecenter` / `psfphasecenter`: integer field ID or `J2000`
     with `d/m/s` or `.` in Declination, never `:` or `FK5`; `ms_tclean` also
     accepts `central_field_name`.
   - `pixels_per_beam_minor < 2.5` -> finer `cell` (`<= beam_minor_arcsec / 3.0`).
   - Never coarsen `cell`, shrink `imsize`, or raise `threshold` on a rerun.
4. **Any other failing `T.gates` row** -> "When noise is not met" below. Do not
   rerun `image-stage` for it.
5. **Report:** the failing rows, the `T.report` numbers, the `detection` label,
   and `png_reviewed` (`Read(<prefix>.png)` when vision is available).
   `beam_major_arcsec` and `peak_jy` are `not_checked` unless the handoff gives
   the expected beam.

#### When noise is not met (MANDATORY diagnostic trigger)

If any `T.gates` row other than the step 3 input rows fails on the delivered
target image, or `Read(<prefix>.png)` shows stripes, rings, or negative bowls:

**MANDATORY:** `Read({orch}/noise-ladder.md)` immediately before deciding. Never
rationalize away `thermal_rms_jy` or call `ms_report` while any condition above
holds; execute Check 0 (record what the image stage found) -> Check A
(calibrator noise image via `image-stage` with `passes: 1`) -> B -> C -> D (if
B or C finds outliers) -> Steps 1--3 (Cleaning/PNG/Selfcal) in strict order
(which also governs when Stage 5 `selfcal` runs), or emit
`decision: "stop_ask_user"` with the diagnostic numbers.

### 4b. postcal (`13-postcal-rfi-flagging.md` Postcal algorithm & Thresholds)

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| rflag ran on continuum SPWs of targets (`<= 2` rounds, `T.rflag` / `T.done`) | handoff `status`, `scripts` (`.rc` 0), `surviving_spws:` line, and `ms_workflow_status({ms}, workdir)` (`"rflag" in stages_completed` and `{ms}` in `products_recorded.rflag` when `rflag` ran) | rc 0, `<= 2` cumulative `rflag` rounds on continuum SPWs only (spectral-line / maser SPWs exempt), whole-SPW CASA syntax in `surviving_spws:` (`2,3,4,5`, `0~15`, or `""` only when input `spw` was `""` and all SPWs survived -- never `all`) | `status == "stopped"` with `surviving_spws == "none"` or after `2` rounds -> `stop` (`decision="stop_ask_user"`, do NOT call `ms_spw_amp_severity(spw="none")`); non-zero `.rc` or missing/malformed `surviving_spws:` -> retry (never spin `> 2` cumulative `rflag` rounds) |
| Flagged fraction before and after, per target field & SPW (`T.flag_warn`) | the stage's `ms_flag_summary` numbers, from the handoff | report it (note any `T.flag_warn` alert) | none |
| Surviving continuum SPWs clean after rflag (`T.spectrum`) | `ms_spw_amp_severity({ms}, datacolumn='CORRECTED_DATA', field=<targets>, spw=<surviving_spws>, workdir=workdir)` (skip if stopped with `surviving_spws == "none"`) | `chan_diff_std_over_mad < 1.5`, `max_spw_chan_diff_std_over_mad < 1.8`, `chan_diff_gt10sigma_frac < 0.001` (`spw_noise_density_ratio` / `spw_rms_ratio` secondary smoothness diagnostic only) | if `< 2` cumulative `rflag` rounds ran so far, retry once (`timedevscale=4.0, freqdevscale=4.0, max_rounds: 1, force_rflag: true`) on continuum SPWs and re-triage `surviving_spws` from `per_spw`; otherwise stop and ask (never destructively flag whole SPWs and never auto-drop spectral-line / maser SPWs) |

### 5. selfcal (`12-selfcal.md` Selfcal algorithm & Thresholds)

If `selfcal-stage` reports a clean stop (`S2` `T.warrant` or `S3` `T.pcal`
near-zero phase / excessive flagging / zero solutions) OR a `S5`/`S6` rollback,
**verify it directly** via `Read({workdir}/stage_log.jsonl)` and
`ms_workflow_status({ms}, workdir, stokes=...)` (do not take the handoff on
trust):
- **Clean stop verified** iff no unrolled-back `pcal1.g` `applycal` ran on `{ms}`
  and (for calibrated MSs, i.e. not a `DATA`-only split MS) `ms_workflow_status`
  reports `corrected_populated_target == true` (plus `pol_applied_target == true`
  when `stokes=IQUV`).
- **Rollback verified** iff `stage_log.jsonl` records `ms_casa_task:flagmanager`
  (`mode='restore'`) followed by a completed post-restore non-`pcal1.g`
  `applycal`, `ms_workflow_status` reports `corrected_populated_target == true`
  (and `pol_applied_target == true` when `stokes=IQUV`), and `Read` confirms
  `<prefix>_sc1.image/table.info` (or `.image.tt0/table.info`) and
  `<prefix>_sc1.png` are absent outside `{workdir}/rejected/`.

When verified, do **not** retry; keep Stage 4's accepted prefix and proceed to
Stage 6 (`<Stage 4 delivered prefix>_iquv`) when `stokes=IQUV`, else end and
pass Stage 4's accepted `.image.pbcor` to `ms_report`.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Selfcal image measures (`T.converge` / `T.done`) | `ms_image_stats(<prefix>_sc1.image.pbcor` or `.image.tt0.pbcor` / `.image.pbcor.tt0` + `.psf.tt0` for `mtmfs`, `pb_level)` (skip when clean stop or verified rollback) | status ok (`converged == True`) | crash / incomplete execution -> retry; verified rollback -> accept rollback (no retry) |
| `dynamic_range` change vs first-pass (`T.improve`) | `ms_image_stats`, both images (skip when clean stop or verified rollback) | report `dr_change_pct`, `residual_dynamic_range`, `negative_to_peak_ratio`, `model_neg_to_pos_flux_ratio` | `0..10%`: negligible, proceed to Stage 6 (`<prefix>_sc1_iquv`) when `stokes=IQUV`, else end; `>= 10%`: recommend more rounds to user (`12-selfcal.md` `T.improve`, one pass only), proceed to Stage 6 (`<prefix>_sc1_iquv`) when `stokes=IQUV`, else end; `<= 0%` or bowl/positivity violated without verified rollback: emit `decision="stop_ask_user"` pointing at `pcal1.g` (never run Stage 6 on unrolled-back diverged `CORRECTED_DATA`) |

With `stokes=IQUV`, also apply Stage 5's `pol_tables` check in `{orch}/checks-polcal-iquv.md`.

When `<prefix>_sc1` was accepted (not clean stop or rollback), Read `<prefix>_sc1.png` and record `png_reviewed` as in section 4.

### 6. image, IQUV continuum (`stokes=IQUV` only)

Only when `stokes=IQUV`: apply section 4 steps 1--3 and 5 to the delivered IQUV
image (the two Stokes-I-only `T.gates` rows `model_neg_to_pos_flux_ratio` and
`negative_to_peak_ratio` return `UNAVAILABLE` on `IQUV` and do not apply; if a
remaining non-input `T.gates` row fails on Stage 6 after Stage 4/5 already ran,
emit `decision="stop_ask_user"` rather than re-entering Stage 4's Stokes-I
`noise-ladder.md` / Stage 5 `selfcal`), then `Read({orch}/checks-polcal-iquv.md)`
and apply its Stage 6 Stokes checks and PNG review.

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
`ms_report(workdir, summary, decisions, caveats, image_path=<last accepted .image.pbcor, or "" on stop_ask_user when no target image was accepted>)`.
It embeds every PNG in the workdir and derives replay steps from `stage_log.jsonl`.
Summary: each stage, its attempts and the deciding check of each. Decisions:
each retry, debug use and selfcal decision with the numbers it rests on.
Caveats: every `not_checked` row. Use backticks only around short
`name = value` items. Then say in chat where the report is. Do not judge the
science beyond the checks.
