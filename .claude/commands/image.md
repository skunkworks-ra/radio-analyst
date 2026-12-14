---
description: Continuum or cube imaging of a calibrated CASA MS (seed pass, masked multiscale passes, Step 9 quality gates) with derived tclean parameters. Follows skill 11-imaging.md.
allowed-tools: mcp__plugin_radio-analyst_ms-inspect__ms_workflow_status,
               mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_observation_info,
               mcp__plugin_radio-analyst_ms-inspect__ms_antenna_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_baseline_lengths,
               mcp__plugin_radio-analyst_ms-inspect__ms_scan_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_radiometer_estimate,
               mcp__plugin_radio-analyst_ms-inspect__ms_spw_amp_severity,
               mcp__plugin_radio-analyst_ms-modify__ms_make_mask,
               mcp__plugin_radio-analyst_ms-modify__ms_tclean,
               mcp__plugin_radio-analyst_ms-modify__ms_casa_task,
               mcp__plugin_radio-analyst_ms-inspect__ms_image_stats,
               Bash,
               Read
---

Run target imaging on this calibrated MS: $ARGUMENTS
Done means the bundle Step 2 delivery rule. Phase A is never delivered. Deliver the last kept masked pass with every failing Step 9 gate listed. Cubes are not covered.
Prerequisite: CORRECTED_DATA populated on target (`/calibrate`, plus `/polcal` for IQUV).

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill. Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read `bundles/image.md` (plus `bundles/image_iquv.md` for `stokes='IQUV'`).

MCP tools take one arg `params`; writes log to `<workdir>/stage_log.jsonl`; every "-> run" uses `run-step.sh --wait 240` per bundle until `status=done` (`rc=0`); confirm `.image.pbcor` / `.image.tt0.pbcor` exists before `ms_image_stats`.
**Tool Authority & Provenance:** Never import or run `casatasks` or `casatools` directly in bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use only MCP tools and MCP-generated scripts via `run-step.sh`). Before every `ms_tclean`/`ms_make_mask` call, write a one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`) for `field`, `spw`, `phasecenter`, `cell`, `imsize`, `deconvolver`, and `threshold`/`nsigma`. If two constraints appear to conflict, pick the closest dedicated MCP tool, execute it, inspect the output, and proceed.

**Workflow (per `bundles/image.md` Steps 0-9, `bundles/image_iquv.md` for Step 8):**
1. `ms_workflow_status(ms_path, workdir)` -- STOP unless `corrected_populated_target` is True and `next_recommended_step` is past `applycal_target`.
2. **Step 0 -- overrides & routing:** Honor EVERY explicit arg (`stokes:`, `field:`, `spw:`, `cell:`, `imsize:`, `deconvolver:`, `pblimit:`, `pbmask:`, `nsigma:`, `cube_width:`, `imagename:`, `passes: 1`, `constraints:`). Forward every override into `ms_radiometer_estimate`, `ms_spw_amp_severity`, `ms_tclean`, `ms_make_mask` (`pb_level=(user pbmask or 0.1)`), and `ms_image_stats`.
   - `<name>` = `imagename:` else target name. `passes: 1`: Phase A only with `savemodel='none'` (preserves MODEL_DATA; radiometer estimate is for that field); a diagnostic image such as the noise-ladder calibrator check, never a delivered target image.
   - Stokes: `I` -> steps 3-7; `IQUV` -> 3, 4, 8; omitted -> 3-7 then 8 if polcal ran. Report both.
3. Placeholders & continuum target spectrum gate: `ms_field_list(ms_path)` (mosaics: `mosaic_groups[].bbox_center_j2000`, `extent_ra/dec_arcmin`, `central_field_id/name/offset_arcmin`); `ms_spw_amp_severity(ms_path, datacolumn='CORRECTED_DATA', field, spw=<spw or ''>, workdir=workdir)` (continuum SPWs only, exempt line/maser SPWs: verify `chan_diff_std_over_mad < 1.5`, `max_spw_chan_diff_std_over_mad < 1.8`, `chan_diff_gt10sigma_frac < 0.001`; STOP for `/postcal` if elevated); `ms_radiometer_estimate(ms_path, field, spw=<spw or ''>, stokes, weighting='briggs', robust=0.5)`; `ms_antenna_list(ms_path)` (smallest active `D_min`); `ms_baseline_lengths(ms_path)`; `ms_spectral_window_list(ms_path)` (step 8).
4. Derive tclean params per bundle Steps 1-7 (compute Steps 3-5 via `python -c`, no mental math):
   - `specmode='mfs'` (never `'mvc'` for wideband `mtmfs`); `fractional_span > 0.2` -> `mtmfs` `nterms=2`; report `scales` with beam & cell.
   - `phasecenter = bbox_center_j2000` MANDATORY on multi-pointing mosaics (never `''`; `psfphasecenter=central_field_id` if `central_field_offset_arcmin > 0.5 * pb_fwhm`).
   - `cell = 1 / (max_baseline_lambda * 4)` (`nu_cube_max` cube / `max_freq_hz` wideband / `center_freq_hz` narrowband) targeting `pixels_per_beam_minor >= 3.0` (floor `2.5`).
   - `imsize`: tapered `pb_fwhm = 1.15 * lambda_max / D_min` padded `extent + 4.0 * pb_fwhm` (`2.0 * pb_fwhm`/side, never `2x`/`3x` fallback; rectangular `[nx, ny]` if RA/Dec differ > 20%; even `2^a*3^b*5^c` bounded by `free -b`; grow `+1.0 * pb_fwhm`/side if `edge_pb_max >= 0.02` persists).
   - `gridder`: `'mosaic'` (check RAM + A-proj before `'awp2'` when `(B_max/lambda)*theta_fov^2 >= 1`); `'wproject'`/`'standard'` for single-pointing or no PB model.
   - Decouple `pblimit` (`-0.01` mosaic / `-0.1` single) from `pbmask=0.1` & `pb_level=0.1` (never `0.01` with `mtmfs`). Unmasked `nsigma`: `5.0` `mtmfs` mosaic, `3.5` `hogbom` mosaic, `3.0` single; never raise threshold to hide divergence; `auto-multithresh` forbidden.
5. **Passes (per bundle Step 2 & Step 8):**
   - **Phase A (seed, never delivered, `savemodel='none'`):** `ms_tclean` (`<name>_hogbom`, or `<name>_mtmfs_init` when `fractional_span > 0.2`, `phasecenter`, `usemask='pb'`, `pbmask=(user pbmask or 0.1)`, `savemodel='none'`) -> run, confirm `converged=True` (`stopcode in (2, 8)`), step 6. Stop if `passes: 1`. Otherwise Phase B always follows.
   - **Phase B (`N=1..4`, `savemodel='none'`):** `ms_make_mask` on flat-noise `<prev>.image[.tt0]` (never `.pbcor`, `pb_level=(user pbmask or 0.1)`, `prior_mask` for `N>1`) -> `ms_tclean` (`<name>_<deconvolver>_rN`, `deconvolver='multiscale'` or `'mtmfs'` with `scales`, `phasecenter`, `usemask='user'`, `nsigma=2.5`, `savemodel='none'`) -> run, confirm `converged=True`, step 6. Check Stokes I `.model` positivity every pass; follow bundle Step 2 growth/`atrous_do`/stop rules.
   - **Phase C (if inside-mask residuals stay high):** one `ms_tclean` (`<name>_<deconvolver>`, `phasecenter`, `usemask='user'`, `nsigma=1.5`, `savemodel=('modelcolumn' if selfcal_or_uvsub_needed else 'none')`) -> run, confirm `converged=True`, step 6. Set `savemodel='modelcolumn'` ONLY on the final converged Stokes I pass when selfcal (`DR >= 30`) or `uvsub` needs it.
   - **Outer-PB source & convergence discipline:** if `residual_outer_pb_peak_snr >= 20` AND science-PB RMS `> 1.3 * thermal_rms_jy`, cross-match phasecal or run Version-1 baby-peel probe (bundle Step 2). Never deliver `converged=False` (`stopcode=1,5,6`); on `stopcode=7` (zero mask, nothing to deconvolve) do not retry: stop and report it, never coarsen `cell < 2.5` ppb or shrink `imsize`, cap failed-convergence retries `<= 2`, quarantine rejected passes into `<workdir>/rejected/`. If `ms_make_mask` or a Phase B/C `ms_tclean` fails, follow the bundle Step 2 delivery rule (fix and retry, or stop and report; never hand back Phase A).
6. `ms_image_stats` on `.image.pbcor` (or `.image.tt0.pbcor`/`.image.pbcor.tt0` + `.psf.tt0`, `pb_level=(user pbmask or 0.1)`, `png_path=<imagename>.png`) -- rely on programmatic metrics (`edge_pb_max`, `pixels_per_beam_minor`, `.model` positivity, outer-PB peak, residual metrics); `Read(png_path)` only if vision is available.
7. Apply every bundle Step 9 gate to the final masked pass ONLY; done per the Step 2 delivery rule. Report the Phase A seed numbers (labelled seed) and mask-growth numbers alongside.
8. **IQUV cube (`bundles/image_iquv.md`):** one-pass `ms_tclean` (`<name>_iquv`, `phasecenter`, `stokes='IQUV'`, `specmode='cube'`, `savemodel='none'`, gap-aware channelization for non-contiguous `spw`, `cell` at `nu_cube_max` /4, `imsize` at `nu_cube_min` `extent + 4.0 * pb_fwhm`, plane-scaled threshold) -> run; `ms_image_stats` reporting `edge_pb_max`, `pixels_per_beam_minor`, and `planes` vs per-plane gates.

**Output:** exact delivered converged prefix, derived tclean params (`phasecenter`, `spw`, `thermal_rms_jy`), mask paths/growth, and all `ms_image_stats` metrics (`edge_pb_max`, `pixels_per_beam_minor`, `.model` positivity, out/in-mask & in-model residual metrics, outer-PB peak, `residual_rms_jy`, `rms_jy`, `peak_jy`, `flat_noise_min_jy`, `negative_to_peak_ratio`, `residual_dynamic_range`, `dynamic_range`, `detection`, restoring beam) vs Step 9 gates. Report numbers only -- do not recommend skipping re-imaging, calibration review, or downstream stages.
