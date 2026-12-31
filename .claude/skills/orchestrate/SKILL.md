---
name: orchestrate
description: >
  Orchestrate a continuum reduction of one CASA Measurement Set (or raw ASDM/SDM),
  using polarization feasibility as the gate (full-Stokes IQUV whenever calibrators
  support it, else Stokes I; or explicit stokes=I / stokes=IQUV): optional import,
  inspect, precal, calibrate, polcal (when feasible), pre-imaging target RFI triage
  / postcal, image, each run by its own stage agent, each checked here before the
  next starts. Invoke when asked to orchestrate a reduction, or to run the stages
  with stage agents.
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
               mcp__plugin_radio-analyst_ms-inspect__ms_antenna_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_refant,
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

## Purpose

Coordinate a continuum reduction of one CASA MS (or raw ASDM/SDM), using the
`precal` polarization feasibility gate (`T.pol_scope`): run full-Stokes `IQUV`
whenever the MS has the required calibrators, otherwise stay Stokes `I` (or
honor explicit `stokes=I` / `stokes=IQUV`). Stage subagents execute CASA scripts;
this orchestrator never runs CASA, Bash, or direct file writes -- its only write
tools are `ms_record_stage_decision` (after every stage attempt) and `ms_report`
(at the end). "Orchestrator algorithm" drives every transition; the tables below
hold every stage prompt, bundle path, and verification check.

---

## Orchestrator algorithm

`{orch}` is this skill's directory; `{ri}` is sibling `radio-interferometry/`.
`{cal}` is `{workdir}/calibrators.ms` when `ms_workflow_status.calibrators_ms_present == true`,
else `{ms}`. Every stage check runs read-only MCP tools directly (never take
values from a stage handoff on trust).

```
O1.  Validate arguments and session context:
     - Require workdir= AND either (<ms_path> + online_flags=<path>|none) OR
       sdm_path=<asdm_dir>. If missing -> stop and ask.
     - Set {MODE} = explicit mode= ('batch' or 'interactive'); default 'batch'
       on unattended/headless runs ('interactive' only when explicitly
       requested). Forward mode: {MODE} to precal-stage and image-stage.
     - Set {STOKES_REQ} = explicit stokes= ('I' or 'IQUV'), or 'auto' if
       omitted (when 'auto', Stage 2 precal's feasibility gate T.pol_scope sets
       {STOKES} = 'IQUV' if feasible else 'I'). Set {STOKES} = 'I' initially.
     - Record all explicit user constraints verbatim (field, spw, spw_mode,
       cell, imsize, deconvolver, pblimit, pbmask, nsigma, cube_width,
       free-form constraints) and find python: and run_step: once from session
       context (or .pixi/envs/default/bin/python + scripts/plugin/run-step.sh
       in a clone).
     - Set {TARGET_VIS} = {ms} (updated by O2 if imported, or by O8/N4 if A13
       outer-beam peeling produces target_peeled.ms), {PEELED_MS_PATH} = 'none',
       {PRIOR_DEAD_ANTS} = set(), {IMG_INPUT_RETRIES} = 0, {POSTCAL_RAN} = False,
       {STAGE0_SPLIT} = False, {CONTINUUM_SPWS} = '', {BASE_SPW} = '',
       {POL_SPW_WHOLE} = '', {SURVIVING_SPWS} = '', {ACCEPTED_I_PREFIX} = '',
       seq = 0.

O2.  Stage 0 -- import (ONLY when sdm_path= is given):
     - Invoke radio-analyst:import-stage (Stage table row 0 + {ri}/bundles/import.md).
     - Read({orch}/checks-import.md) and run its check table.
     - Call ms_record_stage_decision(seq+=1, stage="import", try=k, ...).
     - Fail (terminal stop or cap hit) -> go to O11 (stop_ask_user).
     - Fail (recoverable, try < 5) -> retry O2 with named change.
     - Pass -> set {ms} = handoff ms_path, {TARGET_VIS} = {ms}, online_flags =
       handoff online_flags, {CONTINUUM_SPWS} = handoff continuum_spws, and
       {STAGE0_SPLIT} = True iff ms_path ends with /continuum.ms (suppresses
       re-forwarding pre-split user spw: to Stages 2--6).

O3.  Stage 1 -- inspect:
     - Invoke radio-analyst:inspect-stage (Stage table row 1; no bundle).
     - Run Section 1 check table and read bp_field_centre_ghz directly from
       ms_field_list({ms}).
     - Call ms_record_stage_decision(seq+=1, stage="inspect", try=k, ...).
     - Fail (try < 5) -> retry O3 with named change; else -> O11 (stop_ask_user).

O4.  Stage 2 -- precal (and polarization feasibility gate):
     - Resolve canonical whole-SPW {BASE_SPW} once (forwarded to Stages 2, 3,
       3b, 3c, 4b and orchestrator checks):
       * If {STAGE0_SPLIT} == True: ignore pre-split user spw: and set
         {BASE_SPW} = {CONTINUUM_SPWS}.
       * Else ({STAGE0_SPLIT} == False):
         - Inspect ms_spectral_window_list({ms}) to find active (has_data !=
           False, non-null correlations; within suggested.science_spw_string on
           ALMA) continuum science SPWs (active_cont; exempt spectral-line /
           maser / setup / WVR SPWs). If active_cont is empty -> call
           ms_record_stage_decision(seq+=1, stage="precal", try=1,
           decision="stop_ask_user", deciding_metric="zero continuum science
           SPWs on MS", reason=...) -> go to O11 (never leave '' fallback).
         - If {CONTINUUM_SPWS} == '': set {CONTINUUM_SPWS} = '' if active_cont
           covers every active SPW in {ms}, else whole-SPW IDs of active_cont.
         - Set user_spw = explicit user spw: stripped of any :chan suffix
           (whole-SPW IDs/ranges only, or '').
         - If user_spw == '': set {BASE_SPW} = {CONTINUUM_SPWS}.
         - Else: intersect user_spw with ({CONTINUUM_SPWS} if non-empty else
           active_cont) -> empty intersection (including ghost-only or
           out-of-range user_spw) -> call ms_record_stage_decision(seq+=1,
           stage="precal", try=1, decision="stop_ask_user",
           deciding_metric="empty intersection of continuum_spws and user spw",
           reason=...) -> go to O11 (never pass '', it selects every SPW);
           else set {BASE_SPW} to the whole-SPW intersection.
     - Invoke radio-analyst:precal-stage (Stage table row 2 + {ri}/bundles/precal.md;
       forward mode: {MODE}, spw: {BASE_SPW}; pass pol_scope: off ONLY when
       {STOKES_REQ} == 'I'; omit when {STOKES_REQ} in ('auto', 'IQUV') so
       precal evaluates T.pol_scope).
     - Run Section 2 check table. When {STOKES_REQ} != 'I', also
       Read({orch}/checks-polcal-iquv.md) and run its Stage 2 feasibility check
       (verify handoff pol_scope/angle_cal against
       ms_pol_cal_conditions({cal}, spw={BASE_SPW}) and
       ms_spectral_window_list({cal})). Determine (decision, reason, {STOKES}):
       * Any Section 2 check fails, OR handoff contradicts measured T.pol_scope
         or omits pol_scope:/angle_cal: lines -> decision = "stop_ask_user".
       * Verified pol_scope: off and {STOKES_REQ} == 'IQUV' -> decision =
         "stop_ask_user" (quote the missing prerequisite and ask user to re-run
         with stokes=I if Stokes I only is acceptable; never continue in-turn).
       * Verified pol_scope: on (angle_cal != none) -> set {STOKES} = 'IQUV',
         decision = "next".
       * Verified pol_scope: off and {STOKES_REQ} == 'auto' -> set {STOKES} =
         'I', decision = "next" (record missing calibrator prerequisite in reason
         and final caveats; continue Stokes I without stopping).
       * {STOKES_REQ} == 'I' and all Section 2 checks pass -> decision = "next".
     - When decision == "next", BEFORE Stage 3 runs, capture immutable
       {PRIOR_DEAD_ANTS} = {antennas with flag_score == 0.0 in
       ms_refant({cal}, spw={BASE_SPW})} union {antennas named in {BP_FIELD}'s
       ms_field_list({cal}) uvrange warning} (on direct Stage 3 resume without
       O4, exclude any antenna flagged by post-precal Stage 3 C5 flag_data
       entries in stage_log.jsonl).
     - ALWAYS call ms_record_stage_decision(seq+=1, stage="precal", try=k,
       decision=decision, ...).
     - If decision == "stop_ask_user" -> go to O11 (precal cannot re-run
       without undoing flags).

O5.  Stage 3 -- calibrate:
     - Invoke radio-analyst:calibrate-stage (Stage table row 3 +
       {ri}/bundles/calibrate.md; forward spw: {BASE_SPW}).
     - Run Section 3 check table (calsol stats, per-gainfield antenna
       intersection, ms_workflow_status, ms_corrected_stats coherence on phase
       cal + target).
     - Call ms_record_stage_decision(seq+=1, stage="calibrate", try=k, ...).
     - Hard-stop row fails (or try == 5) -> O11 (stop_ask_user).
     - Retryable row fails (try < 5) -> retry O5 with named change (debug if
       needed).

O6.  Stage 3b -- polcal (ONLY when {STOKES} == 'IQUV'):
     - Invoke radio-analyst:polcal-stage (Stage table row 3b +
       {ri}/bundles/polcal.md; pass angle_cal: from precal handoff and
       spw: {BASE_SPW}).
     - Read({orch}/checks-polcal-iquv.md) and run its Stage 3b check table.
     - Call ms_record_stage_decision(seq+=1, stage="polcal", try=k, ...).
     - Terminal hard stop or cap hit -> O11 (stop_ask_user); retryable fail ->
       retry O6 with named change.
     - Pass -> record {POL_SPW_WHOLE} = active 4-corr full-Stokes SPW scope
       from Stage 3b's dterms.D / pol applycal spw in stage_log.jsonl (else
       {BASE_SPW} if blank).

O7.  Stage 3c -- Pre-imaging continuum target RFI triage (ALWAYS before O8):
     - Reuse canonical whole-SPW {BASE_SPW} resolved in O4.
     - Run ms_spw_amp_severity({ms}, datacolumn='CORRECTED_DATA', field=<targets>,
       spw={BASE_SPW}, workdir=workdir) and ms_vis_amp_time_stats({ms},
       field=<targets>, spw={BASE_SPW}, datacolumn='CORRECTED_DATA', top_k=5)
       on continuum SPWs only (exempt spectral-line / maser SPWs).
     - Check Section 3c T.rfi_trigger:
       * Clean (no trigger fires) -> skip postcal-stage; set {EFFECTIVE_SPW} =
         {BASE_SPW}; go to O8.
       * Triggered -> invoke radio-analyst:postcal-stage (Stage table row 3c +
         {ri}/bundles/postcal.md, spw: {BASE_SPW}, force_rflag: true); set
         {POSTCAL_RAN} = True.
       * Verify Section 4b check table (if status == 'stopped' or
         surviving_spws == 'none', do NOT call ms_spw_amp_severity(spw='none');
         else verify rflag + after ms_spw_amp_severity + after
         ms_vis_amp_time_stats).
       * Call ms_record_stage_decision(seq+=1, stage="postcal", try=k, ...)
         BEFORE any retry or next step:
         - Stopped / surviving_spws == 'none' / failed after 2 cumulative rflag
           rounds -> decision="stop_ask_user" -> O11.
         - T.spectrum or T.time_outlier still fails with < 2 cumulative rflag
           rounds -> decision="retry" -> retry postcal-stage once with max_rounds: 1
           (timedevscale=4.0, freqdevscale=4.0, force_rflag: true), then
           re-verify and record try=k+1.
         - Pass -> decision="next", set {SURVIVING_SPWS} = handoff
           surviving_spws and {EFFECTIVE_SPW} = {SURVIVING_SPWS} (forward to
           O8, O9, O10).

O8.  Stage 4 -- image (Stokes I continuum):
     - Compute thermal_rms_jy via ms_radiometer_estimate({ms}, field=<targets>,
       spw={EFFECTIVE_SPW}, stokes='I', weighting='briggs', robust=0.5).
     - Invoke radio-analyst:image-stage (Stage table row 4 + {ri}/bundles/image.md,
       stokes: I, model_pass: if_gate_fails (selfcal runs only when a gate
       fails, and A12 then writes the model), spw: {EFFECTIVE_SPW},
       mode: {MODE}, plus every user imaging constraint).
     - Read peeled_ms_path: from STAGE HANDOFF: image (default 'none'). If
       peeled_ms_path != 'none', set {PEELED_MS_PATH} = peeled_ms_path and
       {TARGET_VIS} = peeled_ms_path (record Stokes I outer-beam peel and
       before/after dirty RMS in reason and O11 caveats).
     - Run Section 4 verification steps 1--5 (stage_log.jsonl hygiene,
       ms_image_stats vs inline T.gates table, input-fix checks,
       Read(<delivered>.png)).
     - Route:
       * stopcode=7 OR cap hit ({IMG_INPUT_RETRIES} >= 3 or k == 5 on
         retryable fail) -> ms_record_stage_decision(seq+=1, stage="image",
         try=k, decision="stop_ask_user") -> O11.
       * Hygiene crash / stopcode in (1, 5, 6) / input-fix row fails
         (edge_pb_max, fov, pixels_per_beam_minor) with {IMG_INPUT_RETRIES} < 3
         and k < 5 -> ms_record_stage_decision(seq+=1, stage="image", try=k,
         decision="retry"), set {IMG_INPUT_RETRIES} += 1 -> retry O8 with named
         input fix.
       * ANY non-input T.gates row fails OR PNG shows stripes, rings, or
         negative bowls -> MANDATORY Read({orch}/noise-ladder.md) and execute
         N0--N7 (N0 records this Stage 4 attempt before Check A, which uses
         stage="image_cal_check" try=1 so it never consumes a stage="image"
         slot; N1--N7 govern Check A, optional Check D + _rflag re-image, and
         routing to O9 selfcal, O10/O11 on Check D resolution, or O11
         stop_ask_user; never call ms_report while unresolved).
       * All T.gates pass AND PNG clean -> set {ACCEPTED_I_PREFIX} = delivered
         prefix, call ms_record_stage_decision(seq+=1, stage="image", try=k,
         decision="next", ...), then go to O10 if {STOKES} == 'IQUV', else O11.

O9.  Stage 5 -- selfcal (ONLY when noise-ladder.md N7 routes here; never when
     {PEELED_MS_PATH} != 'none'):
     - Let {POL_EFF_SPW} = intersect({EFFECTIVE_SPW}, {POL_SPW_WHOLE})
       (treating '' as all active SPWs: '' & B = B, A & '' = A, '' & '' = '';
       'none' = zero SPWs).
     - Invoke radio-analyst:selfcal-stage (Stage table row 5 +
       {ri}/bundles/selfcal.md; imagename={ACCEPTED_I_PREFIX},
       spw: {EFFECTIVE_SPW}, plus pol_tables: when {STOKES} == 'IQUV' and
       {POL_EFF_SPW} != 'none' -- 12-selfcal.md reads {POL_BASE_SPW} from
       stage_log.jsonl so pol tables apply only on 4-corr SPWs).
     - Verify Section 5 (direct stage_log.jsonl + ms_workflow_status check on
       clean stop / rollback, OR Section 5 table + Read(<prefix>_sc1.png) on
       accepted _sc1; plus {orch}/checks-polcal-iquv.md Stage 5 when
       {STOKES} == 'IQUV' and {POL_EFF_SPW} != 'none').
     - Call ms_record_stage_decision(seq+=1, stage="selfcal", try=k, ...).
     - Unrolled-back divergence or cap hit -> O11 (stop_ask_user).
     - Crash / incomplete execution (try < 5) -> retry O9 with named change.
     - Verified clean stop or verified rollback -> keep {ACCEPTED_I_PREFIX};
       accepted _sc1 -> set {ACCEPTED_I_PREFIX} = <prefix>_sc1.
     - Go to O10 if {STOKES} == 'IQUV', else O11.

O10. Stage 6 -- image_iquv (ONLY when {STOKES} == 'IQUV'):
     - Compute {IQUV_SPW} = intersect({EFFECTIVE_SPW}, {POL_SPW_WHOLE})
       (treating '' as all active SPWs; 'none' = zero SPWs). If {IQUV_SPW} ==
       'none' -> call ms_record_stage_decision(seq+=1, stage="image_iquv",
       try=1, decision="stop_ask_user", deciding_metric="empty intersection of
       surviving continuum SPWs and 4-corr polcal SPWs", reason=...) -> go to
       O11 (never pass '' or 2-corr SPWs to stokes='IQUV').
     - If {IQUV_SPW} != {EFFECTIVE_SPW}, call ms_radiometer_estimate({ms},
       field=<targets>, spw={IQUV_SPW}, stokes='IQUV', weighting='briggs',
       robust=0.5) for Stage 6's thermal_rms_jy and note the narrower 4-corr
       bandwidth {IQUV_SPW} vs Stokes-I {EFFECTIVE_SPW} in O11 caveats.
     - Invoke radio-analyst:image-stage on original {ms} (Stage table row 6 +
       {ri}/bundles/image.md; stokes: IQUV, imagename: {ACCEPTED_I_PREFIX}_iquv,
       spw: {IQUV_SPW}, mode: {MODE}, plus user constraints). If
       {PEELED_MS_PATH} != 'none', record in O11 caveats that Stage 4 Stokes I
       used {PEELED_MS_PATH} while Stage 6 imaged unpeeled full-Stokes {ms}
       (A13 peels Stokes I only).
     - Run Section 4 hygiene + input-geometry checks (converged == True,
       stopcode in (2, 8), masked pass, edge_pb_max < 0.02, fov,
       pixels_per_beam_minor >= 2.5 -- do NOT re-fail Stage 6 on Stokes-I
       thermal/deconvolution residual gates already handled by Stage 4/5 or
       wideband nterms=1 vs mtmfs; record Stokes-I residuals in caveats), then
       Read({orch}/checks-polcal-iquv.md) and run its Stage 6 table (Q/U/V
       residual RMS, flat-noise Stokes V noise floor & circular leakage, PNG
       review).
     - Call ms_record_stage_decision(seq+=1, stage="image_iquv", try=k, ...).
     - Retryable hygiene/stopcode (1, 5, 6), ms_image_stats failure, or
       input-fix fail (try <= 3) -> retry O10 with named change; terminal fail
       -> O11 (stop_ask_user); pass -> O11.

O11. End and Report:
     - Verify ALL THREE end invariants:
       1. Every Agent/task stage call executed (plus any pre-stage terminal
          stop such as O4/O10 empty SPW intersection / zero continuum SPWs)
          has a matching ms_record_stage_decision record (including terminal
          stops).
       2. After any decision="stop_ask_user", ZERO downstream Agent/task stage
          calls were invoked.
       3. Any target image with sigma_res (residual_out_mask_rms_jy, else
          residual_rms_jy) > 2x thermal_rms_jy after deconvolution converged
          ran noise-ladder Check A and closed the noise ladder via Check D
          resolution, Stage 5 selfcal (O9), or stop_ask_user.
     - Call ms_report(workdir, summary, decisions, caveats,
       image_path=<last accepted .image.pbcor, or "" if none was accepted>).
     - Reply in chat with the report path and concise status; end turn.
```

### Hard invariants and side rules

- **Two hard decision invariants (never violate):**
  1. Every `Agent`/`task` stage call (and any pre-stage terminal stop such as `O4`/`O10` empty SPW intersection / zero continuum SPWs) MUST be immediately followed by verification + `ms_record_stage_decision` (including terminal failures and `stop_ask_user`). Never launch another stage or call `ms_report` while any prior stage lacks its decision record.
  2. After `decision="stop_ask_user"`, NO downstream `Agent`/`task` call may EVER be invoked (in either `mode: batch` or `mode: interactive`; no live-chat continuation after `stop_ask_user`). Route to `O11`, call `ms_report` (with `image_path=""` if no target image was accepted), and end your turn immediately with plain text.
- **Never end a turn with text-only output after `"next"` or `"retry"`:** immediately invoke the next `Agent`/`task`, diagnostic tool, or `ms_report` call.
- **Retry cap: 5 attempts per stage.** Sub-caps: `image` and `image_iquv` allow `<= 3` orchestrator input-fix retries (`stage="image"` `try <= 5` covers initial Stage 4 + `<= 3` input-fix retries + Check D `<target>_rflag`, while noise-ladder Check A records under `stage="image_cal_check"`, `try=1` so it never starves Check D); `postcal` occupies at most one slot (3c OR 4b, never both) with `<= 2` cumulative `rflag` rounds; inside each `image-stage` call, failed-convergence retries are capped at `<= 2`.
- **Tool Authority & Anti-Looping:** Every MCP tool takes one `params` arg (returning bare values in `data` + non-`COMPLETE` flags in `field_flags`). Treat MCP tool outputs as authoritative; never instruct a stage agent to import or run `casatasks` or `casatools` directly in bash. If two constraints conflict, call the closest MCP tool, inspect, and proceed.
- **Constraint & SPW forwarding:** Forward every explicit non-SPW user constraint verbatim as `name: value`. Forward canonical whole-SPW `spw: {BASE_SPW}` (resolved once in `O4`, `""` = all SPWs; never raw pre-split or `:chan` `spw:`) to Stages 2, 3, 3b, 3c, and 4b, forward `spw: {EFFECTIVE_SPW}` (`surviving_spws`, whole-SPW CASA syntax, `""` if all survived, `"none"` only on hard stop -- never `'all'`) to post-check `ms_spw_amp_severity`, Stage 4 `image` + `ms_radiometer_estimate`, and Stage 5 `selfcal`, and forward `spw: {IQUV_SPW}` (`intersect({EFFECTIVE_SPW}, {POL_SPW_WHOLE})`) to Stage 6 `image_iquv`.

---

## Stages

Invoke each stage with the `Agent` tool (`subagent_type` as named; in OpenCode, pass the `task` tool's `subagent_type` without `radio-analyst:`, e.g. `inspect-stage`). Prompt format: stage arguments first, then one `name: value` line per handed-down value (`python: <path>`, `run_step: <path>` if named in context, scope/constraints), then the `retry:` block on a retry, and as the last line `SKILL EXCERPT FILE: <path>` (except `inspect`).

| # | Stage | Agent | Arguments |
|---|---|---|---|
| 0 | import (when starting from `sdm_path`) | `radio-analyst:import-stage` | `sdm_path=<asdm_dir> workdir=<workdir>` (plus `ms_name:`, `spw:`, or `spw_mode: continuum\|all` if requested) |
| 1 | inspect | `radio-analyst:inspect-stage` | `<ms_path>` |
| 2 | precal | `radio-analyst:precal-stage` | `<ms_path> workdir=<workdir> online_flags=<...>`, the INSPECT HANDOFF lines, `mode: {MODE}`, `spw: {BASE_SPW}`, `pol_scope: off` ONLY when user requested `stokes=I` (omit when `stokes` omitted or `stokes=IQUV` so precal checks `T.pol_scope` feasibility; orchestrated runs always split `calibrators.ms`) |
| 3 | calibrate | `radio-analyst:calibrate-stage` | `<ms_path> workdir=<workdir>`, `spw: {BASE_SPW}` |
| 3b | polcal (`stokes=IQUV` only) | `radio-analyst:polcal-stage` | `<ms_path> workdir=<workdir>`, `angle_cal: <the precal handoff's angle_cal>`, `spw: {BASE_SPW}` (plus any non-SPW `constraints:`) |
| 3c | postcal (pre-imaging, when Section 3c RFI triage detects target outliers) | `radio-analyst:postcal-stage` | `<ms_path> workdir=<workdir>`, `field: <target fields>`, `spw: {BASE_SPW}`, `force_rflag: true` |
| 4 | image | `radio-analyst:image-stage` | `<ms_path> workdir=<workdir>`, `stokes: I`, `model_pass: if_gate_fails`, `spw: {EFFECTIVE_SPW}`, `mode: {MODE}`, plus EVERY explicit user imaging constraint (`field:`, `cell:`, `imsize:`, `deconvolver:`, `pblimit:`, `pbmask:`, `nsigma:`, `constraints:`) |
| 4b | postcal (post-imaging fallback, if 3c did not run and noise-ladder B or C finds outliers) | `radio-analyst:postcal-stage` | `{TARGET_VIS} workdir=<workdir>`, `field: <target fields>`, `spw: {BASE_SPW}`, `force_rflag: true` |
| 5 | selfcal (when noise-ladder N7 routes here) | `radio-analyst:selfcal-stage` | `<ms_path> workdir=<workdir> imagename=<prefix of the image to improve>`, `spw: {EFFECTIVE_SPW}`; with `stokes=IQUV` and `{POL_EFF_SPW} != 'none'` (`intersect({EFFECTIVE_SPW}, {POL_SPW_WHOLE}) != 'none'`), `pol_tables: <kcross.K, dterms.D, polangle.X full paths>` |
| 6 | image, IQUV continuum (`stokes=IQUV` only, last) | `radio-analyst:image-stage` | `<ms_path> workdir=<workdir>`, `stokes: IQUV`, `imagename: <accepted Stokes I prefix>_iquv` (`<prefix>_sc1_iquv` if Stage 5 improved DR without rollback, else `<Stage 4 delivered prefix>_iquv`), `spw: {IQUV_SPW}` (`intersect({EFFECTIVE_SPW}, {POL_SPW_WHOLE})`), `mode: {MODE}`, plus any explicit user constraints (`cell:`, `imsize:`, `pblimit:`, `pbmask:`, `nsigma:`, `constraints:`) |

---

## Skill excerpts: static stage bundles

Do **not** `Read` bundle files yourself in the orchestrator -- append one `SKILL EXCERPT FILE: <path>` line at the end of the stage prompt (`inspect` takes none). `07b-gaincal-recovery.md` is deferred by design (`bundles/calibrate.md` directs `calibrate-stage` to `Read` it only when a `C8a` or `C13r` check fails).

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

---

## Stage verification tables

### 0. import (when starting from `sdm_path`)

`Read({orch}/checks-import.md)` and apply its table. Use handoff `ms_path` as `{ms}`, `online_flags`, and `continuum_spws` (in `{ms}`'s SPW numbering; never re-forward pre-split user `spw:` once Stage 0 split `continuum.ms`).

### 1. inspect (`commands/inspect.md`)

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Handoff has all five lines; `cal_fields`, `bp_field` non-empty | handoff | all present | retry |
| `bp_field` is a field of the MS | `ms_field_list({ms})` field names | present | retry |

Extract `bp_field_centre_ghz` directly from `ms_field_list({ms})` (`observing_frequency.centre_ghz`).

### 2. precal (`10-precal-workflow.md` Precal algorithm & Thresholds)

Precal cannot re-run on the same MS without undoing flags; any failing row stops. Unless user explicitly requested `stokes=I`, also `Read({orch}/checks-polcal-iquv.md)` Stage 2 to verify the polarization feasibility gate and set `{STOKES}` (`'IQUV'` if feasible, else `'I'`).

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| `gain_curves.gc` valid (`T.priorcals`) | `ms_verify_priorcals({cal}, workdir)` `telescope`, `tables[].valid` | true when `telescope == 'VLA'` (`skipped` allowed on MeerKAT / uGMRT, where `priorcals_list == []` is valid; on ALMA, `priorcals_list == []` is valid only if `Tsys`/WVR calibration was already applied or `SYSCAL` is absent, otherwise stop) | stop (VLA; or ALMA with unapplied `SYSCAL`) |
| `opacities.opac` valid when `telescope == 'VLA'` and `bp_field_centre_ghz >= 18` (`T.priorcals`) | same | true | stop |
| Initial bandpass caltables present (`P9`) | `ms_verify_caltables({cal}, init_gain_table={workdir}/init_gain.g, bp_table={workdir}/BP0.b)` `caltables_valid` | true | stop |
| Bandpass model not 1 Jy default (`T.model`) | `ms_verify_model({cal}, field=bp_field, spw={BASE_SPW})` `per_field[].status` and `note`; with `pol_scope: on`, `field=<bp_field>,<angle_cal>, spw={BASE_SPW}` and `polcal_fields=<angle_cal>` | not default, or default with `ms_workflow_status({ms}, workdir)` `initial_rflag_mode == 'skipped_no_model'` (`P10`); when `pol_scope: on`, cross-hands present on `angle_cal` | stop |
| Pre-calibration complete (`T.done`) | `ms_workflow_status({ms}, workdir)` `missing_precal_steps`, `next_recommended_step` | `[]` and `delay_bandpass_gain` | stop |

### 3. calibrate (`07-calibration-execution.md` `T.gate` / `T.ant_intersection`; `11-imaging.md` `Step 0.5` / `T.coherence`)

Read calibrator fields (`{CAL_FIELDS}`) and phase calibrator fields (or primary flux cal on a single-cal MS) from `ms_field_list({cal})`, targets from `ms_field_list({ms})`, `{N_ANT} = n_antennas_in_main_table` from `ms_antenna_list({cal})`, and `{COHERENCE_SPW}` from `ms_spectral_window_list({cal})` `suggested.center_channels_string` (already excludes inactive ghost SPWs) filtered to SPW IDs in `{BASE_SPW}` when non-empty; pass `spw={COHERENCE_SPW}` directly to `ms_corrected_stats` and omit `chan_start`/`chan_end` (handles mixed `n_channels` SPWs natively). `{final_gain}` is `{workdir}/gain.fluxscaled` when `fluxscale_required == true`, else `{workdir}/gain.G`. `{PRIOR_DEAD_ANTS}` is the immutable pre-Stage-3 dead-antenna set captured at the end of `O4` (fallback on direct Stage 3 resume: `ms_refant({cal}, spw={BASE_SPW})` `flag_score == 0.0` excluding any antenna flagged by Stage 3 `C5` `flag_data` entries in `stage_log.jsonl`, plus `{BP_FIELD}`'s uvrange-excluded antennas).

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| BP flagged fraction (`T.gate`) | `ms_calsol_stats({workdir}/bandpass.B)` `active_flagged_frac` (surviving non-lost antennas) | non-null and `< 0.20` | stop (needs precal RFI excision) |
| Gain flagged fraction (`T.gate`) | `ms_calsol_stats({workdir}/gain.G)` (and `{final_gain}` if distinct) `active_flagged_frac_by_field` (and `active_flagged_frac` when no `uvrange_by_field` exclusions apply) | for every `<f>` in `{CAL_FIELDS}`, `active_flagged_frac_by_field[<f>]` is non-null and `< 0.15` (and table-wide `active_flagged_frac` non-null and `< 0.15` when no `uvrange_by_field` exclusions apply) | stop |
| Antennas lost (`T.gate`) | `ms_calsol_stats` `antennas_lost` on `initial_phase.G0`, `delay.K`, `bandpass.B`, plus `antennas_lost_by_field` on `gain.G` (and `{final_gain}` if distinct), vs immutable `{PRIOR_DEAD_ANTS}` and `{N_ANT}` (`ms_antenna_list({cal})` `n_antennas_in_main_table`) | `len(set(antennas_lost) - {PRIOR_DEAD_ANTS}) <= max(3, int(0.15 * {N_ANT}))` on each of `G0`, `K`, `B`; and on `gain.G` / `{final_gain}`, `len(set(antennas_lost_by_field[<f>]) - ({PRIOR_DEAD_ANTS} | f_uvrange_ants)) <= max(3, int(0.15 * {N_ANT}))` for every `<f>` in `{CAL_FIELDS}` | stop (`T.gate`) |
| Antenna-set intersection (`T.ant_intersection`) | `delay.K`, `bandpass.B`, `{final_gain}` (`ms_calsol_stats`) and `{N_ANT}` (`ms_antenna_list({cal})` `n_antennas_in_main_table`); guard empty tables (`surviving = set()` if `active_flagged_frac is None` on `K`/`B` or `active_flagged_frac_by_field.get(<f>) is None` on `{final_gain}`), else `set(ant_names) - set(antennas_lost)` on `K`/`B` and `set(ant_names) - set(antennas_lost_by_field.get(<f>, ant_names))` per `<f>` in `{CAL_FIELDS}` on `{final_gain}` | `len(common(<f>)) / {N_ANT} >= 0.50` for every `<f>` in `{CAL_FIELDS}` | stop (`T.ant_intersection`) |
| Final solves complete (`T.done`) | `ms_workflow_status({ms}, workdir)` `fluxscale_required`, `final_solves_completed`, `next_recommended_step` | `next_recommended_step != "delay_bandpass_gain"` (`"fluxscale"` in `final_solves_completed` if required) | retry |
| CORRECTED on target (`T.done`) | same, `corrected_populated_target` (and `{ms}` in `products_recorded.applycal`) | true (or when `{BASE_SPW}` is non-empty: `field_flags['corrected_populated_target']['flag'] == 'PARTIAL'` with non-empty all-`list[int]` `uncalibrated_target_spws` disjoint from `{BASE_SPW}`) | retry |
| Phase cal coherence (`11-imaging.md` `T.coherence`) | `ms_corrected_stats({ms}, field=<phase cals or flux cal on single-cal MS>, spw={COHERENCE_SPW})` `phase_rms_deg` (`07` Step 7 writes full MS; omit `chan_start`/`chan_end`) | `< 30` | retry, re-solve |
| Phase cal gains (`11-imaging.md` `T.coherence`) | same, `amp_robust_std` vs `amp_median` | `< ~20%` | retry |
| Target not decorrelated (`11-imaging.md` `T.coherence`) | `ms_corrected_stats({ms}, field=<targets>, spw={COHERENCE_SPW})` `amp_median`, `amp_robust_std` (omit `chan_start`/`chan_end`) | `amp_median > 0`, std not `>>` median (report target `phase_rms_deg` per pointing; no phase gate) | retry |

Record as `not_checked` in final `caveats`: `C5`/`T.dead_ant` (MS-wide dead-antenna flagging verification on both MSs), `T.fluxscale` (note stage handoff value), and `T.flag_jump` (note stage handoff deltas).

### 3b. polcal (`stokes=IQUV` only)

`Read({orch}/checks-polcal-iquv.md)` and apply its Stage 3b check table and `not_checked` caveats.

### 3c. Pre-imaging continuum target RFI triage (`T.rfi_trigger`)

Scope strictly to continuum SPWs (`spw={BASE_SPW}`; exempt spectral-line / maser SPWs). Run `ms_spw_amp_severity` + `ms_vis_amp_time_stats` on target `CORRECTED_DATA`. Trigger `postcal-stage` (`force_rflag: true`) if ANY row below fires; otherwise skip `postcal-stage`.

| Trigger (`T.rfi_trigger`) | Tool, field | Fires when |
|---|---|---|
| Within-SPW spectral non-Gaussianity | `ms_spw_amp_severity` `chan_diff_std_over_mad` / `max_spw_chan_diff_std_over_mad` | `>= 1.5` OR `>= 1.8` |
| >10-sigma channel outliers | `ms_spw_amp_severity` `chan_diff_gt10sigma_frac` | `>= 0.001` |
| Time-domain amplitude outlier | `ms_vis_amp_time_stats` `top_outliers[]` with `npts >= 0.25 * median_npts` | `ratio_to_median >= 2.0` |

Treat `spw_noise_density_ratio` / `spw_rms_ratio` strictly as a secondary smoothness diagnostic (not a hard trigger).

### 4. image (`11-imaging.md` Imaging algorithm & Thresholds)

Run these five checks in order on Stage 4's delivered target prefix (`<delivered>`), using `D_min` from `ms_antenna_list({ms}, workdir=workdir)` (`dish_diameter_m` on homogeneous arrays, or `min(diameter_m)` from `antennas[]` -- `Read(detail_path)` when offloaded -- on heterogeneous arrays) and `pb_fwhm(nu_low, D_min) = (1.15 * c / nu_low / D_min) * 206264.8` arcsec. Define `sigma_res = residual_out_mask_rms_jy` (else `residual_rms_jy` when unmasked / `UNAVAILABLE`).

```
1. Hygiene: Read {workdir}/stage_log.jsonl for the tclean entry whose product is
   <delivered>.image (or .image.tt0 for mtmfs -- not simply the last line, as
   noise-ladder Check A writes <cal>_noise). Require converged == true
   (stopcode in (2, 8)), masked pass (never <name>_hogbom or <name>_mtmfs_init),
   and no rejected image outside {workdir}/rejected/.
   - stopcode == 7 -> stop_ask_user (never retried).
   - stopcode in (1, 5, 6) or crash -> retry with named change (11 Step 8).
2. Measure: ms_image_stats(<delivered>.image.pbcor [or .image.tt0.pbcor /
   .image.pbcor.tt0 + .psf.tt0 for mtmfs], psf_path, pb_level=<user pbmask or
   0.1>). Evaluate every counted T.gates row in the inline table below against
   thermal_rms_jy.
3. Input fixes (retry image-stage, <= 3 input-fix retries within stage="image"
   try <= 5):
   - edge_pb_max >= 0.02 OR fov < extent + 4.0 * pb_fwhm(nu_low, D_min) ->
     phasecenter = mosaic_groups[].bbox_center_j2000 (psfphasecenter =
     central_field_id if central_field_offset_arcmin > 0.5 * (pb_fwhm_arcsec / 60.0))
     and imsize padded by 2.0 * pb_fwhm per side (grow +1.0 * pb_fwhm/side if
     still failing; even 2^a * 3^b * 5^c within RAM; integer ID or J2000 d/m/s
     or ., never : or FK5).
   - pixels_per_beam_minor < 2.5 -> finer cell (<= beam_minor_arcsec / 3.0).
   - Never coarsen cell, shrink imsize, or raise threshold on a rerun.
4. Non-input T.gates fail OR PNG stripes/rings/negative bowls -> MANDATORY
   Read({orch}/noise-ladder.md) and execute N0--N7. Do not rerun image-stage
   for deconvolution gates.
5. Report: failing rows, inline T.report numbers below, detection label,
   peeled_ms_path (when != 'none'), and png_reviewed (Read(<delivered>.png)
   when vision is available; beam_major_arcsec and peak_jy are not_checked
   unless handoff gives expected beam).
```

Inline Stage 4 `T.gates` (counted) and `T.report` (reported only) summary (aligned verbatim with `11-imaging.md`):

| Category | Metric (`ms_image_stats` / `stage_log.jsonl`) | Pass rule | On fail |
|---|---|---|---|
| Hygiene (input) | `converged`, `stopcode`, delivered prefix | `converged == True` (`stopcode in (2, 8)`), masked pass, rejected files in `{workdir}/rejected/` | `stopcode=7` -> `stop_ask_user`; `1/5/6` or crash -> input-fix retry |
| Geometry / FOV (input) | `edge_pb_max`, `imsize * cell` vs `extent + 4.0 * pb_fwhm(nu_low, D_min)` | `edge_pb_max < 0.02` AND `fov >= extent + 4.0 * pb_fwhm(nu_low, D_min)` (`4.0 * pb_fwhm` single pointing) | input-fix retry (Step 3 above) |
| Nyquist sampling (input) | `pixels_per_beam_minor` | `>= 2.5` (prefer `>= 3.0`) | input-fix retry (finer `cell`) |
| `.model` positivity (non-input, Stokes I) | `model_neg_to_pos_flux_ratio` | `< 0.25` (fail `>= 0.25`; skipped when `UNAVAILABLE` on `stokes='IQUV'`) | `noise-ladder.md` (`N0`--`N7`) |
| Deconvolution residuals (non-input) | `residual_out_mask_peak_snr`, `residual_in_mask_peak_snr`, `residual_in_to_out_rms_ratio`, `residual_in_model_rms_ratio` | `< 5.0`, `< 3.5`, `< 1.5`, `< 1.5` | `noise-ladder.md` (`N0`--`N7`) |
| Thermal noise floor (non-input) | `sigma_res` (`residual_out_mask_rms_jy`, else `residual_rms_jy`) vs `thermal_rms_jy` | `sigma_res <= 2 * thermal_rms_jy` (skip when `thermal_rms_jy` is `null`/`UNAVAILABLE`; record `thermal_rms_jy: not_checked (UNAVAILABLE)` in caveats) | `noise-ladder.md` (`N0`--`N7`) |
| Flat-noise negative bowl (non-input, Stokes I) | `flat_noise_min_jy`, `flat_noise_peak_jy`, `sigma_res` | `abs(min(0, flat_noise_min_jy)) <= max(0.05 * flat_noise_peak_jy, 5.5 * sigma_res)` (fail `>`; skip when ANY of `flat_noise_min_jy`, `flat_noise_peak_jy`, or `sigma_res` is `null`/`UNAVAILABLE` -- expected on `IQUV`, record `bowl_gate: not_checked (UNAVAILABLE)` in caveats on Stokes I) | `noise-ladder.md` (`N0`--`N7`) |
| `T.report` (not counted) | `mask_growth_fraction`, `mask_fraction_in_pb`, `residual_dynamic_range`, `dynamic_range`, `detection`, `beam_major_arcsec`, `peak_jy`, `negative_to_peak_ratio`, `flat_noise_min_jy`, `flat_noise_peak_jy`, `residual_outer_pb_peak_*`, `model_neg_to_pos_peak_ratio`, `model_neg_pixel_fraction`, `model_outer_pb_flux_frac`, `peeled_ms_path` | report always | none |

### 4b. postcal (`13-postcal-rfi-flagging.md` Postcal algorithm & Thresholds)

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| rflag ran on continuum SPWs of targets (`<= 2` rounds, `T.rflag` / `T.done`) | handoff `status`, `scripts` (`.rc` 0), `surviving_spws:` line, and `ms_workflow_status({TARGET_VIS}, workdir)` (`"rflag" in stages_completed` and `{TARGET_VIS}` in `products_recorded.rflag` when `rflag` ran) | rc 0, `<= 2` cumulative `rflag` rounds on continuum SPWs only (line/maser SPWs exempt), whole-SPW CASA syntax (`2,3,4,5`, `0~15`, or `""` only when input `spw` was `""` and all survived -- never `all`) | `status == "stopped"` with `surviving_spws == "none"` or after `2` rounds -> `stop_ask_user` (never call `ms_spw_amp_severity(spw="none")`); non-zero `.rc` or malformed `surviving_spws:` -> retry (`<= 2` cumulative rounds) |
| Flagged fraction before/after (`T.flag_warn`) | stage handoff `ms_flag_summary` numbers | report before/after fractions and deltas; emit prominent `T.flag_warn` caveat (citing `{FLAG_VER_1}`) if after-rflag `total_flag_fraction >= 0.90` OR any continuum SPW that passed per-SPW `T.spectrum` before `rflag` (`chan_diff_std_over_mad < 1.8` and `chan_diff_gt10sigma_frac < 0.001`) increased `flag_fraction` by `> 0.50` | none |
| Surviving continuum SPWs clean (`T.spectrum`) | `ms_spw_amp_severity({TARGET_VIS}, datacolumn='CORRECTED_DATA', field=<targets>, spw=<surviving_spws>, workdir=workdir)` (skip if `surviving_spws == "none"`) | `chan_diff_std_over_mad < 1.5`, `max_spw_chan_diff_std_over_mad < 1.8`, `chan_diff_gt10sigma_frac < 0.001` (`spw_noise_density_ratio` / `spw_rms_ratio` secondary only) | if `< 2` cumulative `rflag` rounds ran, retry once (`timedevscale=4.0, freqdevscale=4.0, max_rounds: 1, force_rflag: true`) on continuum SPWs; else `stop_ask_user` (never destructively flag whole SPWs or drop line/maser SPWs) |
| No time burst left (`T.time_outlier`) | `ms_vis_amp_time_stats({TARGET_VIS}, field=<targets>, spw=<surviving_spws>, datacolumn='CORRECTED_DATA', top_k=5)` `top_outliers[]` with `npts >= 0.25 * median_npts` (skip if `surviving_spws == "none"`) | `ratio_to_median < 2.0` | same as the `T.spectrum` row |

### 5. selfcal (`12-selfcal.md` Selfcal algorithm & Thresholds)

If `selfcal-stage` reports a clean stop (`S2`/`S3`) or rollback (`S5`/`S6`), **verify directly** via `Read({workdir}/stage_log.jsonl)` and `ms_workflow_status({ms}, workdir, stokes=...)` (let `{POL_CHK_SPW} = {POL_SPW_WHOLE} if {POL_EFF_SPW} == 'none' else {POL_EFF_SPW}`):
- **Clean stop verified** iff no unrolled-back `pcal1.g` `applycal` ran on `{ms}` and (for calibrated MSs) `corrected_populated_target` is `true` (or verified `PARTIAL` when `{EFFECTIVE_SPW} != ''`: non-empty all-`list[int]` `uncalibrated_target_spws` disjoint from `{EFFECTIVE_SPW}`), AND if `IQUV`, `pol_applied_target` is `true` (or verified `PARTIAL` when `{POL_CHK_SPW} != ''`: non-empty all-`list[int]` `uncalibrated_pol_target_spws` disjoint from `{POL_CHK_SPW}`).
- **Rollback verified** iff `stage_log.jsonl` records `ms_casa_task:flagmanager` (`mode='restore'`) followed by a completed post-restore non-`pcal1.g` `applycal`, `corrected_populated_target` is `true` (or verified `PARTIAL` when `{BASE_SPW} != ''`: non-empty all-`list[int]` `uncalibrated_target_spws` disjoint from `{BASE_SPW}`), AND if `IQUV`, `pol_applied_target` is `true` (or verified `PARTIAL` when `{POL_SPW_WHOLE} != ''`: non-empty all-`list[int]` `uncalibrated_pol_target_spws` disjoint from `{POL_SPW_WHOLE}`), and `Read` confirms `<prefix>_sc1.image/table.info` (or `.image.tt0/table.info`) and `<prefix>_sc1.png` are absent outside `{workdir}/rejected/`.

When verified, accept Stage 4's prefix (do **not** retry). With `stokes=IQUV` and `{POL_EFF_SPW} != 'none'`, also apply `{orch}/checks-polcal-iquv.md` Stage 5. When `<prefix>_sc1` is accepted, `Read(<prefix>_sc1.png)` for `png_reviewed`.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Selfcal image measures (`T.converge` / `T.done`) | `ms_image_stats(<prefix>_sc1.image.pbcor` or `.tt0` variant, `pb_level)` (skip on verified clean stop / rollback) | status ok (`converged == True`) | crash / incomplete -> retry; verified rollback -> accept rollback (no retry) |
| `dynamic_range` change (`T.improve`) | `ms_image_stats`, both images (skip on verified clean stop / rollback) | report `dr_change_pct`, `residual_dynamic_range`, `negative_to_peak_ratio`, `flat_noise_min_jy`, `flat_noise_peak_jy`, `model_neg_to_pos_flux_ratio` (if any of `flat_noise_min_jy`, `flat_noise_peak_jy`, or `sigma_res` is `null`/`UNAVAILABLE`, record `bowl_gate: not_checked (UNAVAILABLE)` in caveats) | `0..10%`: negligible, proceed; `>= 10%`: recommend more rounds to user (one pass only), proceed; `<= 0%`, `model_neg_to_pos_flux_ratio >= 0.25`, or (when all three non-null) `abs(min(0, flat_noise_min_jy)) > max(0.05 * flat_noise_peak_jy, 5.5 * sigma_res)` without verified rollback: `stop_ask_user` pointing at `pcal1.g` (never run Stage 6 on unrolled-back diverged `CORRECTED_DATA`) |

### 6. image, IQUV continuum (`stokes=IQUV` only)

Apply Section 4 hygiene (`converged == True`, `stopcode in (2, 8)`, masked pass) and input-geometry (`edge_pb_max < 0.02`, `fov`, `pixels_per_beam_minor >= 2.5`) checks to Stage 6's delivered prefix (do **not** re-fail Stage 6 on Stokes-I `residual_*` thermal/deconvolution gates already settled in Stages 4--5 or affected by wideband `nterms=1` vs `mtmfs`; record Stokes-I residuals in caveats), then `Read({orch}/checks-polcal-iquv.md)` Stage 6 table (Q/U/V `residual_rms_jy`, flat-noise Stokes V leakage, PNG review).

---

## Decision record, retries, and debug mode

Call `ms_record_stage_decision` (`ms-create_ms_record_stage_decision` in OpenCode) after every stage attempt -- never call `Write` and never emit prose `<stage_decision>` XML. It writes `{workdir}/orchestrator/{seq:02d}_{stage}_try{try}.json` (enriched by `scripts/plugin/audit_hook.sh`).

```python
ms_record_stage_decision(
    seq=1,                                # increments across all stage attempts
    stage="precal",                       # use "image_cal_check" for Check A, "image_iquv" for Stage 6
    try=1,                                # 1..5 per stage
    workdir="<workdir>",
    decision="next",                      # "next" | "retry" | "stop_ask_user"
    deciding_metric="ms_workflow_status.next_recommended_step = delay_bandpass_gain (10-precal-workflow.md T.done)",
    reason="Priorcals, BP0.b, and bandpass model verified.",  # list any not_checked items
    debug_directive=None,                 # null or {"call", "params"} on debug: allowed retries
    png_reviewed=None,                    # null on non-imaging stages, 1 sentence after Read, or "not_viewed"
)
```

**Retry rule:** Every retry must name a concrete change (if none exists, emit `stop_ask_user`). Debug mode is allowed ONLY on a retry (`try >= 2`) and ONLY for a CASA parameter not exposed by the stage tool (`ms_casa_task_spec(task, param_names=[...])` -> `Read(docs_path)` if a value must be chosen). Put this block in the stage prompt before the `SKILL EXCERPT FILE:` line:

```
retry: <k> of 5
failed_check: <criterion> (<source>): <tool>.<field> = <value>
change: <what is different this time>
debug: allowed | not allowed
debug_call: <tool name>   (only when debug is allowed)
debug_params: {<task>: {<param>: <value>}}   (only when debug is allowed)
```

**Report (`O11`):** `ms_report(workdir, summary, decisions, caveats, image_path=<last accepted .image.pbcor, or "" on stop_ask_user with no accepted target image>)`. Summary: each stage, its attempts, and deciding check. Decisions: each retry, debug use, and selfcal decision with numbers. Caveats: every `not_checked` row. Backticks only around short `name = value` items. Do not judge science beyond the checks.
