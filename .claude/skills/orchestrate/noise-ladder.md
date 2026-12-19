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
`negative_to_peak_ratio > 0.05` (`11-imaging.md` `T.gates`), or
`Read(<prefix>.png)` shows severe stripes, rings, or negative bowls. "Products
exist", "stage status completed",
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
   (`gainfield=<self>`, `07-calibration-execution.md` `C12` / Step 7), so this tests the solutions on the
   calibrator, not their transfer to the target (time interpolation between
   scans, angular separation, ionosphere). Use `<cal>` = the phase calibrator
   (or the primary flux calibrator on a single-calibrator MS with no separate
   phase cal). Invoke
   the `radio-analyst:image-stage` subagent via the Agent/task tool (never call
   `ms_tclean` yourself -- the orchestrator does not execute scripts) with
   arguments `<ms_path> workdir=<workdir>`, `field: <cal>`, `stokes: I`,
   `spw: <surviving_spws or continuum_spws or user spw (if not split in Stage 0) or "">`,
   `passes: 1`, `imagename: <cal>_noise` (its own name, so the target
   images are not overwritten), plus its `SKILL EXCERPT FILE:` line
   (`{ri}/bundles/image.md`). Compare its `residual_rms_jy` (Phase A `passes: 1`
   is unmasked, so `residual_rms_jy` is the science-beam RMS per `11-imaging.md`
   `T.gates`) against `ms_radiometer_estimate({ms}, field=<cal>,
   spw=<surviving_spws or continuum_spws or user spw (if not split in Stage 0) or ''>, stokes='I',
   weighting='briggs', robust=0.5)` `thermal_rms_jy` (11 Step 9): within 2x
   rules out errors in the calibrator's own solutions. Over 2x: the calibration
   is suspect; stop and ask.
B. **Target amplitude against frequency.** `ms_spw_amp_severity({ms},
   datacolumn='CORRECTED_DATA', field=<targets>, spw=<surviving_spws or
   continuum_spws or user spw (if not split in Stage 0) or ''>, workdir=workdir)`. Evaluate
   `13-postcal-rfi-flagging.md` `T.spectrum` (`chan_diff_std_over_mad`,
   `max_spw_chan_diff_std_over_mad`, `chan_diff_gt10sigma_frac`) and `per_spw[]`
   (plus `spw_noise_density_ratio` / `spw_rms_ratio` as secondary smoothness
   diagnostics). Note any residual RFI on that reading, then run C.
C. **Target amplitude against time.** `ms_vis_amp_time_stats({ms},
   field=<targets>, spw=<surviving_spws or continuum_spws or user spw (if not split in Stage 0) or ''>,
   datacolumn='CORRECTED_DATA', top_k=5)`. Read `median_amp`, `median_npts`,
   and the `top_outliers` entries (`utc`, `amp_mean`, `ratio_to_median`, and
   `npts` against `median_npts` -- a mostly flagged integration's mean rests on
   few points). If B found residual RFI or integrations stand apart here
   (`npts >= 0.25 * median_npts` and `ratio_to_median >= 2.0`), go to D.
   Otherwise (B passed AND C found no outliers), skip D and go to the next
   section.
D. **Flag, then check again.** Postcal occupies at most one slot per reduction
   (either Stage 3c or Stage 4b, never both, bounded at `<= 2` cumulative
   `rflag` rounds including Section 4b's single-round `max_rounds: 1` retry
   when `< 2` rounds ran; `.rc != 0` retries count against the stage cap of 5).
   If Stage 3c already ran, stop and ask. Otherwise run stage 4b
   (`postcal-stage`, `field: <target fields>`, `spw: <continuum_spws or user
   spw (if not split in Stage 0) or "">`, `force_rflag: true`) and verify Section 4b (including its
   1-round retry if `< 2` rounds ran and `T.spectrum` still fails; if
   `status: stopped` or `surviving_spws: none`, stop and ask). Re-run B and C
   on `spw=<surviving_spws>`: if either still finds outliers, stop and ask (do
   not re-image). Otherwise re-run `image-stage` with
   `imagename: <target>_rflag` and `spw: <surviving_spws>` (within `stage="image"`'s
   `try <= 5` ceiling), then run Section 4 checks on `<target>_rflag`: if all
   `T.gates` and PNG checks now pass, record `decision="next"` and exit the
   ladder; otherwise continue below with `<target>_rflag` as "the image".

With A to C (and D, if triggered) clear, the calibrator's solutions and target
RFI are ruled out; remaining excess noise or residual structure is either
gain/phase transfer to the target or deconvolution limits. Run Steps 1--3 in
order; if target noise is still `> 2x thermal_rms_jy` and Step 3 (`Selfcal`)
cannot run (bowled PNG, `dynamic_range < 30`, or no A12 `MODEL_DATA`), stop
and ask, naming gain transfer (interpolation between phase-calibrator scans,
calibrator-target separation) as a candidate cause in `reason`:

1. **Cleaning and masking.** Recorded in Check 0. Do not rerun `image-stage`
   for it.
2. **Verify the image visually.** Confirm `Read(<prefix>.png)` from the primary
   check table (re-Read after any retry) and pass what you see in
   `ms_record_stage_decision(..., png_reviewed=...)`: is the source structure
   clean, or are there stripes, rings or negative bowls around it? Never run
   selfcal against a bowled model.
3. **Selfcal, if the model is good.** Apply `12-selfcal.md` `T.warrant`:
   `dynamic_range` from `ms_image_stats` (`< 30`: selfcal unlikely to help,
   stop and ask; `>= 30`: proceed), `negative_to_peak_ratio <= 0.05`,
   `model_neg_to_pos_flux_ratio < 0.25`, and (when `CORRECTED_DATA` exists)
   `ms_residual_stats` on each target pointing (check only `per_spw[]` entries
   whose `spw_id` is in `<surviving_spws or continuum_spws or user spw (if not split in Stage 0)>` with
   `median_amp > 0`, never unflagged dropped/line SPWs; any in-scope SpW with
   `p95_amp / median_amp > 10`: RFI-dominated, stop and ask). If the PNG shows
   a clean, bowl-free model and these pass, confirm first that the **delivered**
   target prefix is itself the A12 pass (`<name>_<deconvolver>`, NOT a Phase B
   `_rN` pass kept after a rejected Phase C pass left stale `MODEL_DATA`; stop
   and ask if Phase B was delivered), then call `ms_verify_model({ms},
   field=<target field names>)`. The image stage writes `MODEL_DATA` on the
   Stokes I A12 pass with `savemodel='modelcolumn'` (`11-imaging.md` A12).
   Stop and ask per `12-selfcal.md` `T.prereq` if `per_field` misses a
   target field, a `note` says `pinned at MODEL=1 Jy default` (`outside
   plausible band` alone is expected for a faint target), or `status ==
   'UNAVAILABLE'` on a single pointing (or on EVERY pointing of a
   multi-pointing mosaic). Otherwise run stage 5 (selfcal) with `imagename=`
   the delivered A12 target prefix (never the calibrator noise image or a
   quarantined prefix).
