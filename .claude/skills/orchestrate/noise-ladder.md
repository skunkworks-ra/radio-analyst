# Stage 4 Diagnostic Ladder: When Noise, Convergence, Bowls, or Visual Checks Fail

Read and follow this file whenever a Stage 4 trigger holds: any failing
11-imaging.md `T.gates` row other than the input rows (SKILL.md section 4
step 3), or `Read(<prefix>.png)` shows stripes, rings, or negative bowls.
Imaging is the image skill's job: this ladder records what the image stage
found and looks for causes outside imaging. It never reruns `image-stage` to
improve cleaning.

**No bailout or rationalization on unresolved noise or bowls.** Never accept a
target image and proceed to `ms_report` while `residual_out_mask_rms_jy` (or
`residual_rms_jy` if unmasked) `> 2x thermal_rms_jy`, flat-noise
`negative_to_peak_ratio > 0.10`, or `Read(<prefix>.png)` shows severe stripes,
rings, or negative bowls. "Products exist", "stage status completed",
"deliverable just says produce mosaic", perceived time constraints, or
speculating that `thermal_rms_jy` is "optimistic" / "only for point sources"
are NEVER a pass. If you suspect `thermal_rms_jy` is unreachable, **Check A
(calibrator noise image) is the mandatory empirical test -- never skip Check A
to jump straight to B/C and bail out.** You MUST record the image stage's findings
(Check 0), execute Checks A -> B -> C in strict order and follow through
(postcal, re-image, or selfcal) until the gate passes, or emit
`decision: "stop_ask_user"` with the diagnostic numbers explaining why it could
not be resolved.

0. **Record what the image stage found.** From the handoff and
   `ms_image_stats`, record in `ms_record_stage_decision`: every failing
   `T.gates` row (metric, value, limit), `stopcode`, `deconvolver`, and the
   delivered prefix. Do not rerun `image-stage`. Go to Check A.

Then rule out calibration and data errors in this
strict order, running A, B, and C in order even when slow; a later step NEVER
stands in for an earlier one:

A. **Noise on the calibrator.** A point-source calibrator images to the noise
   when its own calibration is good. It is calibrated with its own gains
   (`gainfield=<self>`, 07 Step 7a/7b), so this tests the solutions on the
   calibrator, not their transfer to the target (time interpolation between
   scans, angular separation, ionosphere). Use `<cal>` = the phase calibrator
   (or the primary flux calibrator on a single-calibrator MS with no separate
   phase cal). Invoke
   the `radio-analyst:image-stage` subagent via the Agent/task tool (never call
   `ms_tclean` yourself -- the orchestrator does not execute scripts) with
   arguments `<ms_path> workdir=<workdir>`, `field: <cal>`, `stokes: I`,
   `spw: <surviving_spws or continuum_spws or user spw or "">`,
   `passes: 1`, `imagename: <cal>_noise` (its own name, so the target
   images are not overwritten), plus its `SKILL EXCERPT FILE:` line
   (`{ri}/bundles/image.md`). Compare its `residual_rms_jy` against
   `ms_radiometer_estimate({ms}, field=<cal>, spw=<surviving_spws or
   continuum_spws or user spw or ''>, stokes='I',
   weighting='briggs', robust=0.5)` `thermal_rms_jy` (11 Step 9): within 2x
   rules out errors in the calibrator's own solutions. Over 2x: the calibration
   is suspect; stop and ask.
B. **Target amplitude against frequency.** `ms_spw_amp_severity({ms},
   datacolumn='CORRECTED_DATA', field=<targets>, spw=<surviving_spws or
   continuum_spws or ''>, workdir=workdir)`. Evaluate `13-postcal-rfi-flagging.md`
   `T.spectrum` (`chan_diff_std_over_mad`, `max_spw_chan_diff_std_over_mad`,
   `chan_diff_gt10sigma_frac`) and `per_spw[]` (plus `spw_noise_density_ratio` /
   `spw_rms_ratio` as secondary smoothness diagnostics). Note any residual RFI
   on that reading, then run C.
C. **Target amplitude against time.** `ms_vis_amp_time_stats({ms},
   field=<targets>, spw=<surviving_spws or continuum_spws or ''>,
   datacolumn='CORRECTED_DATA', top_k=5)`. Read `median_amp`, `median_npts`,
   and the `top_outliers` entries (`utc`, `amp_mean`, `ratio_to_median`, and
   `npts` against `median_npts` -- a mostly flagged integration's mean rests on
   few points). If B found residual RFI or integrations stand apart here
   (`npts >= 0.25 * median_npts` and `ratio_to_median >= 2.0`), go to D.
D. **Flag, then check again.** If Stage 3c did not already run `postcal-stage`,
   run stage 4b (`postcal-stage`: bounded `<= 2` `rflag` rounds on continuum
   target `CORRECTED_DATA`, no clip) with `field: <target fields>`,
   `spw: <continuum_spws or user spw or "">`, `force_rflag: true`. Read
   `surviving_spws:` from its handoff (if `status: stopped` or
   `surviving_spws: none`, stop and ask). Then run B and C again on
   `spw=<surviving_spws>` and note both. Then re-run the image stage with
   `imagename: <target>_rflag` and `spw: <surviving_spws>`, so the earlier
   images stay for comparison. Postcal runs at most once per reduction across
   3c + 4b combined (`<= 2` cumulative `rflag` rounds; a retry after a non-zero
   `.rc` counts against the cap of 5 like any stage); if 3c already ran or if
   B or C still finds outliers on `spw=<surviving_spws>` after postcal, stop
   and ask. From here on, "the image" in the steps below is the `_rflag` set.

With A to C clear, the calibrator's solutions and the target data are ruled
out. Gain transfer to the target is not: if A passed, B and C found no RFI, and
the target is still above 2x thermal after Check D, stop and ask, naming
gain transfer (interpolation between phase-calibrator scans, calibrator-target
separation) as a candidate cause in `reason`. Otherwise the remaining gap is
the imaging. Work down this order, one step per attempt:

1. **Cleaning and masking.** Recorded in Check 0. Do not rerun `image-stage`
   for it.
2. **Verify the image visually.** Confirm `Read(<prefix>.png)` from the primary
   check table (re-Read after any retry) and pass what you see in
   `ms_record_stage_decision(..., png_reviewed=...)`: is the source structure
   clean, or are there stripes, rings or negative bowls around it? Never run
   selfcal against a bowled model.
3. **Selfcal, if the model is good.** Apply 12 Step 0 (12:36-62): `dynamic_range`
   from `ms_image_stats` (< 30: selfcal unlikely to help, stop and ask; 30 and
   up: proceed), and `ms_residual_stats` on each target pointing (check only
   `per_spw[]` entries whose `spw_id` is in `<surviving_spws or continuum_spws
   or user spw>`, never unflagged dropped/line SPWs; any in-scope SpW with
   `p95_amp / median_amp` > 10: RFI-dominated, stop and ask). If the PNG shows a
   clean, bowl-free model and both pass, call `ms_verify_model({ms},
   field=<target field names>)`. The image stage writes MODEL_DATA only on a
   Phase C pass with `savemodel='modelcolumn'` (commands/image.md step 5), so a
   Phase B image leaves the 1 Jy default or no model. Stop and ask if
   `per_field` misses a target field, any target field is `UNAVAILABLE`, or a
   `note` says `pinned at MODEL=1 Jy default` (`outside plausible band` alone is
   expected for a faint target). Otherwise run stage 5
   (selfcal) with `imagename=` the prefix of the target image whose pass wrote
   the model (never the calibrator noise image).
