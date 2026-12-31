# Noise Ladder (`orchestrate` Stage 4 diagnostic)

## Purpose

Triggered from `orchestrate/SKILL.md` `O8` whenever ANY non-input `11-imaging.md`
`T.gates` row fails on Stage 4's delivered Stokes I target image OR
`Read(<delivered>.png)` shows stripes, rings, or negative bowls. Execute
`N0`--`N7` in strict order -- never rationalize away `thermal_rms_jy`, never
re-run `image-stage` to improve deconvolution, never leave any `Agent`/`task`
call without its `ms_record_stage_decision`, and never call `ms_report` while
any condition below is unresolved.

---

## Noise-ladder algorithm

Set `{SPW_SCOPE}` = `{EFFECTIVE_SPW}` (set in `O7`).
Define `sigma_res = residual_out_mask_rms_jy` (else `residual_rms_jy` when
unmasked / `UNAVAILABLE`).
Let `k` be the `try` number of the Stage 4 `image-stage` attempt that entered
`N0`. Maintain `{LAST_IMG_TRY} = k` (tracks `stage="image"` `try` count only;
Check A records separately under `stage="image_cal_check", try=1` so it never
consumes a `stage="image"` slot).
**MS split:** `N0`--`N1` (Check A on calibrator `<cal>`) ALWAYS run on original
`{ms}` (`target_peeled.ms` holds target fields only); `N2`--`N4` (`postcal`,
`<target>_rflag`, `ms_radiometer_estimate`) run on `{TARGET_VIS}` (`{PEELED_MS_PATH}`
if `A13` peeled Stage 4, else `{ms}`); `N7` escalates (`stop_ask_user`) whenever
`{TARGET_VIS} != {ms}`.

```
N0.  Probe Check A thermal floor and record Stage 4 attempt when Check A runs (Check 0):
     - Gather every failing T.gates row, stopcode, deconvolver, delivered prefix
       <target_prefix>, and png_reviewed from Stage 4's ms_image_stats,
       stage_log.jsonl, and Read(<target_prefix>.png).
     - Do NOT re-run image-stage to improve cleaning or masking.
     - Pick Check A calibrator <cal> = phase calibrator (or primary flux
       calibrator on a single-cal MS with no separate phase cal) and call
       ms_radiometer_estimate({ms}, field=<cal>, spw={SPW_SCOPE}, stokes='I',
       weighting='briggs', robust=0.5).
     - Branch on calibrator thermal_rms_jy:
       * If thermal_rms_jy is null / UNAVAILABLE (e.g. ALMA or band without
         tabulated SEFD) -> Check A is skipped (no image-stage call in N1):
         do NOT call ms_record_stage_decision here; set {LAST_IMG_TRY} = k,
         {PENDING_STAGE} = "image", {PENDING_TRY} = k, record "Check A skipped:
         thermal_rms_jy UNAVAILABLE" in caveats, and go directly to N2 (N4 or
         N7 will record stage="image", try=k exactly once).
       * If thermal_rms_jy != null:
         - Call ms_record_stage_decision(seq+=1, stage="image", try=k,
           decision="next", deciding_metric=<failing T.gates row>, reason=<all
           failing T.gates rows, stopcode, deconvolver, <target_prefix>;
           advancing to noise-ladder Check A (stage="image_cal_check")>,
           png_reviewed=...) -> set {LAST_IMG_TRY} = k -> go to N1.

N1.  Check A -- Calibrator noise image (tests calibrator solutions on original
     {ms}; reached only when N0 confirmed calibrator thermal_rms_jy != null):
     - Invoke radio-analyst:image-stage ({ms} workdir=<workdir>, field: <cal>,
       stokes: I, spw: {SPW_SCOPE}, passes: 1, imagename: <cal>_noise,
       mode: {MODE}, python: <python>, run_step: <run_step>,
       SKILL EXCERPT FILE: {ri}/bundles/image.md).
     - Verify execution and measure <cal>_noise:
       * Read {workdir}/stage_log.jsonl for the tclean entry producing
         <cal>_noise.image (or .image.tt0 for mtmfs) and check handoff status
         and script .rc.
       * If image-stage crashed, non-zero .rc, stopcode == 7, converged != True
         (stopcode not in (2, 8)), or <cal>_noise image is missing -> call
         ms_record_stage_decision(seq+=1, stage="image_cal_check", try=1,
         decision="stop_ask_user", deciding_metric=<stopcode / .rc / status>,
         reason="Check A calibrator noise image failed to converge or execute;
         calibration/imaging of <cal> requires inspection") -> go to O11.
       * Otherwise call ms_image_stats(<cal>_noise.image.pbcor [or
         .image.tt0.pbcor / .image.pbcor.tt0 + .psf.tt0 for mtmfs], psf_path,
         pb_level=0.1). Set S_cal = flat_noise_peak_jy (fallback peak_jy ONLY
         when flat_noise_peak_jy is null; NEVER take abs() on Stokes I so an
         inverted/negative peak fails).
     - Evaluate T.cal_noise (DR-aware bound on 1-pass unmasked Phase A snapshot):
       * If residual_rms_jy is null OR S_cal is null OR S_cal <= 0 OR
         residual_rms_jy > max(2 * thermal_rms_jy, S_cal / 100) -> calibration
         suspect; call ms_record_stage_decision(seq+=1, stage="image_cal_check",
         try=1, decision="stop_ask_user", ...) quoting residual_rms_jy,
         thermal_rms_jy, S_cal, and S_cal / residual_rms_jy -> go to O11.
       * Else (residual_rms_jy <= max(2 * thermal_rms_jy, S_cal / 100)) ->
         calibrator's own solutions ruled out (if residual_rms_jy > 2 *
         thermal_rms_jy, note "Check A DR-limited pass: DR_cal = S_cal /
         residual_rms_jy >= 100" in reason and O11 caveats); keep
         {LAST_IMG_TRY} = k and set {PENDING_STAGE} = "image_cal_check",
         {PENDING_TRY} = 1 (recorded before N4 launches postcal-stage, or at
         N7 if N4 is skipped) -> go to N2.

N2.  Check B -- Target amplitude vs frequency (on {TARGET_VIS}):
     - Call ms_spw_amp_severity({TARGET_VIS}, datacolumn='CORRECTED_DATA',
       field=<targets>, spw={SPW_SCOPE}, workdir=workdir).
     - Evaluate 13-postcal-rfi-flagging.md T.spectrum
       (chan_diff_std_over_mad >= 1.5, max_spw_chan_diff_std_over_mad >= 1.8,
       chan_diff_gt10sigma_frac >= 0.001; spw_noise_density_ratio /
       spw_rms_ratio secondary only) and per_spw[]. Record {RFI_FREQ_FAIL}.
     - Go to N3.

N3.  Check C -- Target amplitude vs time (on {TARGET_VIS}):
     - Call ms_vis_amp_time_stats({TARGET_VIS}, field=<targets>, spw={SPW_SCOPE},
       datacolumn='CORRECTED_DATA', top_k=5).
     - Evaluate T.time_outlier: any top_outliers[] entry with
       npts >= 0.25 * median_npts AND ratio_to_median >= 2.0 -> set
       {RFI_TIME_FAIL}.
     - If {RFI_FREQ_FAIL} OR {RFI_TIME_FAIL} -> go to N4.
     - Else (both B and C clean) -> skip N4; go to N5.

N4.  Check D -- Bounded postcal fallback and re-image (ONLY if N2/N3 fired):
     - BEFORE launching postcal-stage (before mutating MS flags), check budget:
       if {POSTCAL_RAN} == True (Stage 3c already ran; postcal has at most 1
       slot per reduction) OR {LAST_IMG_TRY} >= 5 (no stage="image" try slot
       left for <target>_rflag) -> call ms_record_stage_decision(seq+=1,
       stage={PENDING_STAGE}, try={PENDING_TRY}, decision="stop_ask_user", ...)
       -> go to O11.
     - Close {PENDING_STAGE}/{PENDING_TRY} BEFORE launching postcal-stage: call
       ms_record_stage_decision(seq+=1, stage={PENDING_STAGE},
       try={PENDING_TRY}, decision="next", reason="Check A passed (or skipped:
       thermal_rms_jy UNAVAILABLE); Check B/C detected target RFI, routing to
       Stage 4b postcal").
     - Invoke radio-analyst:postcal-stage (Stage 4b, postcal_try=1, on
       {TARGET_VIS}: field: <targets>, spw: {BASE_SPW}, force_rflag: true,
       python: <python>, run_step: <run_step>,
       SKILL EXCERPT FILE: {ri}/bundles/postcal.md); set {POSTCAL_RAN} = True.
     - Verify Section 4b check table (on {TARGET_VIS}) -> call
       ms_record_stage_decision(seq+=1, stage="postcal", try=postcal_try, ...)
       BEFORE any retry or next step:
       * status == 'stopped' OR surviving_spws == 'none' OR T.spectrum or
         T.time_outlier still fails after 2 cumulative rflag rounds ->
         decision="stop_ask_user" (never call ms_spw_amp_severity(spw='none'))
         -> go to O11.
       * T.spectrum or T.time_outlier still fails with < 2 cumulative rflag
         rounds -> decision="retry" -> retry postcal-stage once with
         max_rounds: 1 (timedevscale=4.0, freqdevscale=4.0, force_rflag: true),
         re-verify, and record postcal_try=2.
       * Pass -> re-run N2 (Check B) and N3 (Check C) on {TARGET_VIS} with
         spw=<surviving_spws>:
         - Either still fires -> decision="stop_ask_user" (do NOT re-image) ->
           go to O11.
         - Both clean -> decision="next"; update {SURVIVING_SPWS} =
           {EFFECTIVE_SPW} = {SPW_SCOPE} = <surviving_spws> (forwarded to O9
           and O10) and recompute thermal_rms_jy via
           ms_radiometer_estimate({TARGET_VIS}, field=<targets>,
           spw=<surviving_spws>, stokes='I', weighting='briggs', robust=0.5).
     - Re-image as <target>_rflag (initialize img_try = {LAST_IMG_TRY} + 1):
       * Invoke radio-analyst:image-stage ({TARGET_VIS} workdir=<workdir>,
         imagename: <target>_rflag, field: <targets>, stokes: I,
         model_pass: if_gate_fails, spw: <surviving_spws>, mode: {MODE},
         python: <python>, run_step: <run_step>, plus EVERY explicit user
         imaging constraint and ALL prior O8 input fixes [cell, imsize,
         phasecenter, psfphasecenter, deconvolver, pblimit, pbmask, nsigma,
         constraints], SKILL EXCERPT FILE: {ri}/bundles/image.md).
       * Read peeled_ms_path: from STAGE HANDOFF: image (default 'none'); if
         peeled_ms_path != 'none', update {PEELED_MS_PATH} = peeled_ms_path and
         {TARGET_VIS} = peeled_ms_path (record peel caveat for O11).
       * Run Section 4 steps 1--5 on <target>_rflag (against recomputed
         thermal_rms_jy):
         - stopcode=7 OR cap hit ({IMG_INPUT_RETRIES} >= 3 or img_try == 5 on
           retryable fail) -> ms_record_stage_decision(seq+=1, stage="image",
           try=img_try, decision="stop_ask_user", ...) -> go to O11.
         - Hygiene crash / stopcode in (1, 5, 6) / input-fix row fails with
           {IMG_INPUT_RETRIES} < 3 and img_try < 5 ->
           ms_record_stage_decision(seq+=1, stage="image", try=img_try,
           decision="retry", ...), increment img_try += 1 and
           {IMG_INPUT_RETRIES} += 1 -> retry <target>_rflag with named input
           fix (preserving all forwarded constraints above).
         - All T.gates pass AND PNG clean -> set {ACCEPTED_I_PREFIX} =
           <target>_rflag, call ms_record_stage_decision(seq+=1, stage="image",
           try=img_try, decision="next", ..., png_reviewed=...), and go
           DIRECTLY to O10 if {STOKES} == 'IQUV' else O11 (do NOT re-enter O8).
         - Converged with remaining non-input T.gates failure or bad PNG ->
           set <target_prefix> = <target>_rflag, {LAST_IMG_TRY} = img_try,
           {PENDING_STAGE} = "image", {PENDING_TRY} = img_try -> go to N5.

N5.  Cleaning and masking check (Step 1):
     - Already recorded in N0 (or N4's <target>_rflag check). Never rerun
       image-stage to improve cleaning or masking. Go to N6.

N6.  Visual PNG verification (Step 2):
     - Confirm Read(<target_prefix>.png) (re-Read if N4 wrote <target>_rflag).
     - If PNG shows stripes, rings, or negative bowls -> set {PNG_CLEAN} =
       False (never selfcal against a bowled model). Else {PNG_CLEAN} = True.
     - Go to N7.

N7.  Selfcal warrant & MODEL_DATA gate (Step 3):
     - Check T.selfcal_route:
       1. {TARGET_VIS} == {ms} (i.e. {PEELED_MS_PATH} == 'none'; if A13 peeled
          into target_peeled.ms, peeled visibilities live in CORRECTED_DATA
          only while 12-selfcal.md gaincal/applycal read unpeeled DATA ->
          escalate via stop_ask_user noting CORRECTED_DATA must first be split
          into a DATA-only MS).
       2. {PNG_CLEAN} == True.
       3. 12-selfcal.md T.warrant: dynamic_range >= 30; flat_noise_min_jy,
          flat_noise_peak_jy, and sigma_res ALL non-null with
          abs(min(0, flat_noise_min_jy)) <= max(0.05 * flat_noise_peak_jy,
          5.5 * sigma_res) (if any of the three is null/UNAVAILABLE, cannot
          verify an unbowled model -> fail and record bowl_gate: not_checked
          (UNAVAILABLE)); model_neg_to_pos_flux_ratio < 0.25 (fail >= 0.25).
       4. When CORRECTED_DATA exists: ms_residual_stats({ms}, ...) on every
          target pointing, checking ONLY per_spw[] entries in {SPW_SCOPE} with
          median_amp > 0 -> all p95_amp / median_amp <= 10.0 (else
          RFI-dominated).
       5. Delivered <target_prefix> is itself the Stokes I A12 pass
          (<name>_<deconvolver>, NOT a Phase B _rN pass left after a rejected
          Phase C pass).
       6. ms_verify_model({ms}, field=<target field names>, spw={SPW_SCOPE})
          passes 12-selfcal.md T.prereq (every target field in per_field[], no
          'pinned at MODEL=1 Jy default' note, status != 'UNAVAILABLE' on single
          pointing or >= 1 pointing on a multi-pointing mosaic).
     - All 6 hold -> set {ACCEPTED_I_PREFIX} = <target_prefix>, call
       ms_record_stage_decision(seq+=1, stage={PENDING_STAGE},
       try={PENDING_TRY}, decision="next", reason="Noise ladder Checks A--C
       clear (or Check A skipped: thermal_rms_jy UNAVAILABLE); routing to
       Stage 5 selfcal", png_reviewed=...) -> go to O9 (Stage 5 selfcal-stage
       with imagename=<target_prefix>, never <cal>_noise or a quarantined
       prefix).
     - Any fails -> call ms_record_stage_decision(seq+=1, stage={PENDING_STAGE},
       try={PENDING_TRY}, decision="stop_ask_user", reason=<diagnostic numbers
       + peel/bowl/gain-phase transfer (scan interpolation, cal-target
       separation) and deconvolution limits as candidate causes>,
       png_reviewed=...) -> go to O11.
```

---

## Thresholds

| Name | Limit | Source |
|---|---|---|
| `T.cal_noise` | `<cal>_noise` converged (`stopcode in (2, 8)`), `S_cal > 0` (`flat_noise_peak_jy`, fallback `peak_jy` only if null; no `abs()`), and `residual_rms_jy <= max(2 * thermal_rms_jy, S_cal / 100)` | `orchestrate` `N1` / `11-imaging.md` |
| `T.spectrum` | `chan_diff_std_over_mad < 1.5`, `max_spw_chan_diff_std_over_mad < 1.8`, `chan_diff_gt10sigma_frac < 0.001` | `13-postcal-rfi-flagging.md` `T.spectrum` |
| `T.time_outlier` | No integration with `npts >= 0.25 * median_npts` and `ratio_to_median >= 2.0` | `11-imaging.md` `T.time_outlier` |
| `T.selfcal_route` | `{TARGET_VIS} == {ms}` (no `A13` `CORRECTED_DATA`-only peel), clean PNG, `DR >= 30`, `flat_noise_min_jy`/`flat_noise_peak_jy`/`sigma_res` non-null with `abs(min(0, flat_noise_min_jy)) <= max(0.05 * flat_noise_peak_jy, 5.5 * sigma_res)`, `model_neg_to_pos_flux_ratio < 0.25`, in-scope `p95_amp / median_amp <= 10.0`, delivered A12 pass (`11-imaging.md` A12), `ms_verify_model` passes `12-selfcal.md` `T.prereq` | `12-selfcal.md` `T.warrant` / `T.prereq` |
