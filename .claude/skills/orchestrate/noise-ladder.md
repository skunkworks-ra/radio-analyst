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
Let `k` be the `try` number of the Stage 4 `image-stage` attempt that entered `N0`.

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
         {PENDING_IMG_TRY} = k, record "Check A skipped: thermal_rms_jy
         UNAVAILABLE" in caveats, and go directly to N2 (N4 or N7 will record
         try=k exactly once).
       * If thermal_rms_jy != null:
         - If k == 5 (stage="image" already at try == 5 ceiling, no slot left
           for Check A) -> call ms_record_stage_decision(seq+=1, stage="image",
           try=5, decision="stop_ask_user", ...) -> go to O11.
         - Else -> call ms_record_stage_decision(seq+=1, stage="image", try=k,
           decision="retry", deciding_metric=<failing T.gates row>, reason=<all
           failing T.gates rows, stopcode, deconvolver, <target_prefix>;
           running noise-ladder Check A>, png_reviewed=...) -> go to N1.

N1.  Check A -- Calibrator noise image (tests calibrator solutions; reached
     only when N0 confirmed calibrator thermal_rms_jy != null):
     - Invoke radio-analyst:image-stage (try = k+1; field: <cal>,
       stokes: I, spw: {SPW_SCOPE}, passes: 1, imagename: <cal>_noise,
       SKILL EXCERPT FILE: {ri}/bundles/image.md).
     - Compare <cal>_noise residual_rms_jy (unmasked Phase A science-beam RMS)
       against N0's calibrator thermal_rms_jy (T.cal_noise):
       * residual_rms_jy > 2 * thermal_rms_jy -> calibration suspect; call
         ms_record_stage_decision(seq+=1, stage="image", try=k+1,
         decision="stop_ask_user", ...) with both numbers -> go to O11.
       * residual_rms_jy <= 2 * thermal_rms_jy -> calibrator's own solutions
         ruled out; set {LAST_IMG_TRY} = k+1, {PENDING_IMG_TRY} = k+1
         (recorded before N4 launches postcal-stage, or at N7 if N4 is
         skipped) -> go to N2.

N2.  Check B -- Target amplitude vs frequency:
     - Call ms_spw_amp_severity({ms}, datacolumn='CORRECTED_DATA',
       field=<targets>, spw={SPW_SCOPE}, workdir=workdir).
     - Evaluate 13-postcal-rfi-flagging.md T.spectrum
       (chan_diff_std_over_mad >= 1.5, max_spw_chan_diff_std_over_mad >= 1.8,
       chan_diff_gt10sigma_frac >= 0.001; spw_noise_density_ratio /
       spw_rms_ratio secondary only) and per_spw[]. Record {RFI_FREQ_FAIL}.
     - Go to N3.

N3.  Check C -- Target amplitude vs time:
     - Call ms_vis_amp_time_stats({ms}, field=<targets>, spw={SPW_SCOPE},
       datacolumn='CORRECTED_DATA', top_k=5).
     - Evaluate T.time_outlier: any top_outliers[] entry with
       npts >= 0.25 * median_npts AND ratio_to_median >= 2.0 -> set
       {RFI_TIME_FAIL}.
     - If {RFI_FREQ_FAIL} OR {RFI_TIME_FAIL} -> go to N4.
     - Else (both B and C clean) -> skip N4; go to N5.

N4.  Check D -- Bounded postcal fallback and re-image (ONLY if N2/N3 fired):
     - BEFORE launching postcal-stage (before mutating MS flags), check budget:
       if {POSTCAL_RAN} == True (Stage 3c already ran; postcal has at most 1
       slot per reduction) OR {LAST_IMG_TRY} >= 5 (no try slot left for
       <target>_rflag) -> call ms_record_stage_decision(seq+=1, stage="image",
       try={PENDING_IMG_TRY}, decision="stop_ask_user", ...) -> go to O11.
     - Close {PENDING_IMG_TRY} BEFORE launching postcal-stage: call
       ms_record_stage_decision(seq+=1, stage="image", try={PENDING_IMG_TRY},
       decision="next", reason="Check A passed (or skipped: thermal_rms_jy
       UNAVAILABLE); Check B/C detected target RFI, routing to Stage 4b
       postcal").
     - Invoke radio-analyst:postcal-stage (Stage 4b, postcal_try=1:
       field: <targets>, spw: {BASE_SPW}, force_rflag: true,
       SKILL EXCERPT FILE: {ri}/bundles/postcal.md); set {POSTCAL_RAN} = True.
     - Verify Section 4b check table -> call ms_record_stage_decision(seq+=1,
       stage="postcal", try=postcal_try, ...) BEFORE any retry or next step:
       * status == 'stopped' OR surviving_spws == 'none' OR T.spectrum or
         T.time_outlier still fails after 2 cumulative rflag rounds -> decision="stop_ask_user"
         (never call ms_spw_amp_severity(spw='none')) -> go to O11.
       * T.spectrum or T.time_outlier still fails with < 2 cumulative rflag
         rounds -> decision="retry" -> retry postcal-stage once with max_rounds: 1
         (timedevscale=4.0, freqdevscale=4.0, force_rflag: true), re-verify,
         and record postcal_try=2.
       * Pass -> re-run N2 (Check B) and N3 (Check C) on spw=<surviving_spws>:
         - Either still fires -> decision="stop_ask_user" (do NOT re-image) ->
           go to O11.
         - Both clean -> decision="next"; update {SURVIVING_SPWS} =
           {EFFECTIVE_SPW} = {SPW_SCOPE} = <surviving_spws> (forwarded to O9
           and O10) and recompute thermal_rms_jy via
           ms_radiometer_estimate({ms}, field=<targets>, spw=<surviving_spws>,
           stokes='I', weighting='briggs', robust=0.5).
     - Re-image as <target>_rflag (img_try = {LAST_IMG_TRY} + 1):
       * Invoke radio-analyst:image-stage (imagename: <target>_rflag,
         stokes: I, model_pass: if_gate_fails,
         spw: <surviving_spws>, SKILL EXCERPT FILE: {ri}/bundles/image.md).
       * Run Section 4 steps 1--5 on <target>_rflag (against recomputed
         thermal_rms_jy):
         - stopcode=7 OR cap hit (img_try == 5 on retryable fail) ->
           ms_record_stage_decision(seq+=1, stage="image", try=img_try,
           decision="stop_ask_user", ...) -> go to O11.
         - Hygiene crash / stopcode in (1, 5, 6) / input-fix row fails
           (img_try < 5) -> ms_record_stage_decision(seq+=1, stage="image",
           try=img_try, decision="retry", ...) -> retry <target>_rflag with
           named input fix.
         - All T.gates pass AND PNG clean -> set {ACCEPTED_I_PREFIX} =
           <target>_rflag, call ms_record_stage_decision(seq+=1, stage="image",
           try=img_try, decision="next", ..., png_reviewed=...), and go
           DIRECTLY to O10 if {STOKES} == 'IQUV' else O11 (do NOT re-enter O8).
         - Converged with remaining non-input T.gates failure or bad PNG ->
           set <target_prefix> = <target>_rflag, {LAST_IMG_TRY} = img_try,
           {PENDING_IMG_TRY} = img_try -> go to N5.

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
       1. {PNG_CLEAN} == True.
       2. 12-selfcal.md T.warrant: dynamic_range >= 30,
          negative_to_peak_ratio <= 0.05, model_neg_to_pos_flux_ratio < 0.25.
       3. When CORRECTED_DATA exists: ms_residual_stats on every target
          pointing, checking ONLY per_spw[] entries in {SPW_SCOPE} with
          median_amp > 0 -> all p95_amp / median_amp <= 10.0 (else RFI-dominated).
       4. Delivered <target_prefix> is itself the Stokes I A12 pass
          (<name>_<deconvolver>, NOT a Phase B _rN pass left after a rejected
          Phase C pass).
       5. ms_verify_model({ms}, field=<target field names>) passes 12-selfcal.md
          T.prereq (every target field in per_field[], no 'pinned at MODEL=1 Jy
          default' note, status != 'UNAVAILABLE' on single pointing or >= 1
          pointing on a multi-pointing mosaic).
     - All 5 hold -> set {ACCEPTED_I_PREFIX} = <target_prefix>, call
       ms_record_stage_decision(seq+=1, stage="image", try={PENDING_IMG_TRY},
       decision="next", reason="Noise ladder Checks A--C clear (or Check A
       skipped: thermal_rms_jy UNAVAILABLE); routing to Stage 5 selfcal",
       png_reviewed=...) -> go to O9 (Stage 5 selfcal-stage with
       imagename=<target_prefix>, never <cal>_noise or a quarantined prefix).
     - Any fails -> call ms_record_stage_decision(seq+=1, stage="image",
       try={PENDING_IMG_TRY}, decision="stop_ask_user", reason=<diagnostic
       numbers + gain/phase transfer (scan interpolation, cal-target separation)
       and deconvolution limits as candidate causes>, png_reviewed=...) -> go
       to O11.
```

---

## Thresholds

| Name | Limit | Source |
|---|---|---|
| `T.cal_noise` | `<cal>_noise` `residual_rms_jy <= 2 * thermal_rms_jy` | `11-imaging.md` `T.gates` |
| `T.spectrum` | `chan_diff_std_over_mad < 1.5`, `max_spw_chan_diff_std_over_mad < 1.8`, `chan_diff_gt10sigma_frac < 0.001` | `13-postcal-rfi-flagging.md` `T.spectrum` |
| `T.time_outlier` | No integration with `npts >= 0.25 * median_npts` and `ratio_to_median >= 2.0` | `11-imaging.md` `T.time_outlier` |
| `T.selfcal_route` | Clean PNG, `DR >= 30`, `negative_to_peak_ratio <= 0.05`, `model_neg_to_pos_flux_ratio < 0.25`, in-scope `p95_amp / median_amp <= 10.0`, delivered A12 pass (`11-imaging.md` A12), `ms_verify_model` passes `12-selfcal.md` `T.prereq` | `12-selfcal.md` `T.warrant` / `T.prereq` |
