---
description: One pass of phase-only self-calibration on the target of a calibrated, imaged MS, with before/after comparison and clean rollback on divergence, following skill 12-selfcal.md.
allowed-tools: mcp__plugin_radio-analyst_ms-inspect__ms_workflow_status,
               mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_refant,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_priorcals,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_model,
               mcp__plugin_radio-analyst_ms-inspect__ms_residual_stats,
               mcp__plugin_radio-analyst_ms-modify__ms_gaincal,
               mcp__plugin_radio-analyst_ms-inspect__ms_calsol_stats,
               mcp__plugin_radio-analyst_ms-inspect__ms_plot_caltable_library,
               mcp__plugin_radio-analyst_ms-modify__ms_applycal,
               mcp__plugin_radio-analyst_ms-modify__ms_tclean,
               mcp__plugin_radio-analyst_ms-modify__ms_casa_task,
               mcp__plugin_radio-analyst_ms-inspect__ms_image_stats,
               Bash,
               Read
---

Run single-pass phase-only self-calibration on this MS: $ARGUMENTS
Args: MS path, `workdir=<dir>`, `imagename=<prefix>` (its `tclean` entry is in `<workdir>/stage_log.jsonl`), optional `spw: <surviving_spws>`, optional `pol_tables: <kcross.K, dterms.D, polangle.X>`.

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill. Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read only `bundles/selfcal.md`.

Execute `S1`--`S7` in `bundles/selfcal.md` in order; one pass only (never iterate automatically).
MCP tools take one arg `params`; writes log to `<workdir>/stage_log.jsonl`; every `execute=False` "-> run" uses `run-step.sh --wait 240` per bundle until `status=done` (`rc=0`).
**Tool Authority & Provenance:** Never import or run `casatasks` or `casatools` directly in bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use only MCP tools and MCP-generated scripts via `run-step.sh`). Use `ms_casa_task` ONLY for `flagmanager(mode='list'|'restore')` (rollback / crashed-attempt recovery) and `gencal(caltype='amp', parameter=[1.0])` (solely for pre-calibrated split MS rollback). Before every `ms_gaincal`/`ms_applycal`/`ms_tclean` call, write a one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`) for `field`, `spw`, `refant`, `gaintable`, `gainfield`, `interp`, and `imagename`.

**Run order (`bundles/selfcal.md` `S1`--`S7`):**
1. `S1`: Normalize `{IMAGENAME}` inside `{WORKDIR}`, `ms_field_list`, Read `stage_log.jsonl` (exact `{TCLEAN_PARAMS}`, `{TCLEAN_SCRIPT}`, recover any crashed prior `pcal1.g` `applycal`, pre-selfcal `{BASE_GAINTABLE}`, `{BASE_SPWMAP}`, `{BASE_SPW}`), enforce `{SPW}` within `{BASE_SPW}`, resolve deduplicated `{POL_TABLES}` & `{PARANG}`, `ms_workflow_status`, `ms_verify_priorcals` (unless pre-calibrated split MS), `ms_verify_model(..., spw=({SPW} or {BASE_SPW}))` (build `{SOLVE_TARGET_FIELD}`, `T.prereq`).
2. `S2`: `ms_image_stats` (if not supplied), `T.warrant` gates (`DR >= 30`, bowl gate `abs(min(0, flat_noise_min_jy)) <= max(0.05 * flat_noise_peak_jy, 5.5 * sigma_res)`, `model_neg/pos < 0.25`), `ms_residual_stats` per target pointing (`p95/median <= 10` on in-scope SPWs, skip if `DATA`-only split MS), `ms_spectral_window_list` (`{GAINCAL_SPW} <= {BASE_SPW}`), `ms_refant(..., spw={GAINCAL_SPW})` (`{REFANT}`, `{PRIOR_DEAD_ANTS}`).
3. `S3`: `ms_gaincal(caltable=pcal1.g, field={SOLVE_TARGET_FIELD}, target_fields={TARGET_FIELD}, calmode='p', solint='inf', minsnr=3.0, ...)` -> run; `ms_calsol_stats(pcal1.g, workdir=workdir)` (`T.pcal`: retry once at `minsnr=2.0` if absent or `> 0.30`; clean stop if absent, `> 0.50`, more than `max(3, int(0.15 * n_antennas))` new lost ants, or near-zero phase `< 1 deg`); after `T.pcal` passes, `ms_plot_caltable_library` (prior solved tables + `pcal1.g`).
4. `S4`--`S6`: `ms_applycal` (`spw={GAINCAL_SPW}`, `{BASE_GAINTABLE} + [pcal1.g]`, `parang={PARANG}`, `flagbackup=True`) -> run (`T.apply`); `ms_tclean` (`imagename={IMAGENAME}_sc1`, `datacolumn='corrected'`, `savemodel='none'`, all other params identical to `{TCLEAN_SCRIPT}`) -> run (`T.converge`); `ms_image_stats` on `{IMAGENAME}_sc1` (`.tt0` for `mtmfs`) vs first-pass (`T.improve`); if non-converged or diverged (`<= 0%` or bowl/positivity violated), run `S6` Rollback (quarantine `_sc1.*`, restore pre-`S4` flagbackup, restore `CORRECTED_DATA` via `{BASE_GAINTABLE}` with `spw={BASE_SPW}` or `unity.g` with `spw={SPW}`).

**Output (`S7`):** outcome (`accepted`, `clean_stop`, or `rolled_back`), before/after table (`rms_jy`, `residual_out_mask_rms_jy` / `residual_rms_jy`, `dynamic_range`, `residual_dynamic_range`, `peak_jy`, `negative_to_peak_ratio`, `model_neg_to_pos_flux_ratio`), `pcal1.g` stats, plot/PNG paths, and `T.improve` classification.
