---
description: Continuum or cube imaging of a calibrated CASA MS, following the imaging algorithm in skill 11-imaging.md (seed pass, masked multiscale passes, threshold table).
allowed-tools: mcp__plugin_radio-analyst_ms-inspect__ms_workflow_status,
               mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_observation_info,
               mcp__plugin_radio-analyst_ms-inspect__ms_antenna_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_baseline_lengths,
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
Follow the bundle "Imaging algorithm" (A1-A14) step by step; every number is in its "Thresholds" table. Phase A is never delivered.
Prerequisite: CORRECTED_DATA populated on target (`/calibrate`, plus `/polcal` for IQUV).

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill. Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read `bundles/image.md` (plus `bundles/image_cube.md` only for a cube).

MCP tools take one arg `params`; writes log to `<workdir>/stage_log.jsonl`; every "-> run" uses `run-step.sh --wait 240` per bundle until `status=done` (`rc=0`); confirm `.image.pbcor` / `.image.tt0.pbcor` exists before `ms_image_stats`.
**Tool Authority & Provenance:** Never import or run `casatasks` or `casatools` directly in bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use only MCP tools and MCP-generated scripts via `run-step.sh`). Before every `ms_tclean`/`ms_make_mask` call, write a one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`) for `field`, `spw`, `phasecenter`, `cell`, `imsize`, `deconvolver`, and `threshold`/`nsigma`. If two constraints appear to conflict, pick the closest dedicated MCP tool, execute it, inspect the output, and proceed.

**Workflow:**
1. `ms_workflow_status(ms_path, workdir, stokes=<stokes or 'I'>)` -- STOP unless (a) `corrected_populated_target` is True and `next_recommended_step` is past `applycal_target` (`applycal_pol_target` when `stokes='IQUV'`), OR (b) explicit partial `spw:` is given, `next_recommended_step` is past `delay_bandpass_gain` (and `polcal_solves_completed` holds `'Kcross'`, `'Df'`, `'Xf'` when `stokes='IQUV'`), and `corrected_populated_target` (plus `pol_applied_target` when `stokes='IQUV'`) is True or `PARTIAL` with non-empty all-`list[int]` `uncalibrated_*_target_spws` disjoint from `spw:` (stripped of any `:chan` suffix to whole-SPW IDs), OR (c) pre-calibrated split MS with no `CORRECTED_DATA` column (`datacolumn='data'` per bundle Step 0).
2. **Overrides & routing:** Honor EVERY explicit arg (`stokes:`, `field:`, `spw:`, `cell:`, `imsize:`, `deconvolver:`, `pblimit:`, `pbmask:`, `nsigma:`, `cube_width:`, `imagename:`, `passes: 1`, `model_pass: if_gate_fails`, `constraints:`). Forward every override into `ms_radiometer_estimate`, `ms_spw_amp_severity` (strip any `:chan` suffix from `spw:` to whole-SPW IDs only), `ms_tclean` (keep `:chan` intact), `ms_make_mask` (`pb_level=(user pbmask or 0.1)`), and `ms_image_stats`.
   - `<name>` = `imagename:` else target name. `passes: 1`: Phase A only with `savemodel='none'` (preserves MODEL_DATA); a diagnostic image such as the noise-ladder calibrator check, never a delivered target image.
   - Stokes: `I` or `IQUV` -> step 4 (continuum; IQUV per bundle Step 0). Omitted -> `I`, also when polcal ran. Step 5 only when a cube is asked for (`cube_width:` given).
3. Placeholders: `ms_field_list(ms_path, workdir=workdir)`, `ms_spw_amp_severity(ms_path, datacolumn=('DATA' if {DATACOLUMN} == 'data' else 'CORRECTED_DATA'), field, spw=<whole-SPW spw with any :chan stripped, or ''>, workdir=workdir)`, `ms_radiometer_estimate(ms_path, field, spw=<spw or ''>, stokes, weighting='briggs', robust=0.5)`, `ms_antenna_list(ms_path, workdir=workdir)`, `ms_baseline_lengths(ms_path)`, `ms_spectral_window_list(ms_path)` (step 5).
4. Continuum: run the bundle Imaging algorithm A3-A14. Derive parameters per bundle Steps 1-7 (compute Steps 3-5 via `python -c`, no mental math).
5. **IQUV cube, only when asked (`bundles/image_cube.md`):** one-pass `ms_tclean` (`<name>_iquv_cube`, `phasecenter`, `stokes='IQUV'`, `specmode='cube'`, `savemodel='none'`, gap-aware channelization for non-contiguous `spw`, `cell` at `nu_cube_max` /4, `imsize` at `nu_cube_min` `extent + 4.0 * pb_fwhm`, plane-scaled threshold) -> run; `ms_image_stats` reporting `edge_pb_max`, `pixels_per_beam_minor`, and `planes` vs per-plane gates.

**Output:** the delivered prefix (A14), derived tclean params (`phasecenter`, `spw`, `thermal_rms_jy`), mask paths and growth per round, the Phase A seed numbers labelled as seed, every failing `T.gates` row (metric, value, limit), and every `T.report` number. Report numbers only -- do not recommend skipping re-imaging, calibration review, or downstream stages.
