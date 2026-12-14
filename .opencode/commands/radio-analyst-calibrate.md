---
description: Full calibration solve for a pre-cal-complete CASA MS (initial phase -> delay -> bandpass -> gain -> fluxscale -> applycal). Follows skill 07-calibration-execution.md.
allowed-tools: mcp__plugin_radio-analyst_ms-inspect__ms_workflow_status,
               mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_antenna_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_priorcals,
               mcp__plugin_radio-analyst_ms-inspect__ms_refant,
               mcp__plugin_radio-analyst_ms-modify__ms_gaincal,
               mcp__plugin_radio-analyst_ms-modify__ms_bandpass,
               mcp__plugin_radio-analyst_ms-modify__ms_fluxscale,
               mcp__plugin_radio-analyst_ms-modify__ms_applycal,
               mcp__plugin_radio-analyst_ms-inspect__ms_calsol_stats,
               mcp__plugin_radio-analyst_ms-inspect__ms_calsol_stats_detail,
               mcp__plugin_radio-analyst_ms-inspect__ms_flag_summary,
               mcp__plugin_radio-analyst_ms-inspect__ms_phase_cal_lookup,
               mcp__plugin_radio-analyst_ms-modify__ms_flag_caltable,
               mcp__plugin_radio-analyst_ms-modify__ms_flag_data,
               Bash,
               Read
---

Run full calibration on this MS: $ARGUMENTS

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill (except `07b-gaincal-recovery.md` if Step 4b triggers recovery). Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read only `bundles/calibrate.md` (and `07b-gaincal-recovery.md` only on Step 4b failure).

Execute in order; STOP if an `ms_calsol_stats` outlier gate fails.
MCP tools take one arg `params`: `{"ms_path": ..., ...}`; writes log to `<workdir>/stage_log.jsonl`; every "-> run" uses `run-step.sh --wait 240` per bundle until `status=done`.
All `allowed-tools` above (`ms_flag_summary` included) are granted here even if an earlier stage denied them: call them.
**Tool Authority & Provenance:** Never import or run `casatasks` or `casatools` directly in bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use only MCP tools and MCP-generated scripts via `run-step.sh`). Before every modifying call, write a one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`); call the matching inspection tool first if a parameter has no tool output yet. If two constraints appear to conflict, pick the closest dedicated MCP tool, execute it, inspect the output, and proceed.

**Workflow (per `bundles/calibrate.md` Steps 1-7):**
1. `ms_workflow_status(ms_path, workdir)` -- STOP if `next_recommended_step != "delay_bandpass_gain"`.
2. Placeholders from tools (no hand-derivation): `ms_field_list(calibrators.ms)` -> `flux_field`, `bp_field`, `phase_fields`, plus any distinct `pol_angle_field` / `leakage_field` (`all_cal_fields` = ALL distinct cals; `transfer_cals` = `phase_fields` + distinct pol/leakage cals); `ms_field_list(ms_path)` -> `target_fields` (mosaic: comma-separated `mosaic_groups[].field_names`, never `group_name`); `ms_spectral_window_list(calibrators.ms)` (`center_channels_string`, `wide_channels_string`, `all_spw_string`); `ms_antenna_list(calibrators.ms)` (`recommended_minblperant`); `ms_verify_priorcals(calibrators.ms, workdir)`; `ms_refant(calibrators.ms, field=<each cal>)`.
3. G0 (Step 1): `ms_gaincal` (`gaintype='G'`, `calmode='p'`, `solint='int'`, `spw=center_channels_string` -> `initial_phase.G0`) -> run; `ms_calsol_stats(initial_phase.G0)`.
4. K (Step 2): `ms_gaincal` (`gaintype='K'`, `combine='scan'` -> `delay.K`) -> run; `ms_calsol_stats(delay.K)` -- check BOTH per-SPW `delay_median_ns` and `delay_rms_ns` in phase turns: flag an SPW outlier when `max(|delay_median_ns - med|, |delay_rms_ns - med|) * spw_bw_ghz > 0.25` cycles AND `> 5 * MAD_spw_ns` via `ms_flag_caltable(delay.K, mode='manual', spw='<bad_spw>', ...)` or flag RFI and re-solve.
5. B (Step 3): `ms_bandpass` (`interp=[...,'nearest,nearestflag' for K]` -> `bandpass.B`) -> run; `ms_calsol_stats(bandpass.B)`; `ms_flag_caltable(bandpass.B, sigma=5.0)` before downstream use.
6. G (Step 4): single `ms_gaincal` on `<all_cal_fields>` (`calmode='ap'`, `solnorm=False`, `target_fields='<transfer_cals>'` -> `gain.G`) -> run (every distinct cal gets its own rows; `calibrators.ms` has no targets).
7. `ms_calsol_stats(gain.G)` -- outlier & Step 4b gates (`ms_gaincal` has no append: a second call archives the first). Bad solution: flag data via `ms_flag_data` and re-solve, not the caltable.
8. `ms_fluxscale` (`gain.G` -> `gain.fluxscaled`, `reference=flux_field`, `transfer=<transfer_cals>`, Step 6) -> run. Pre-modeled cals (`setjy`/`setjy_polcal`) report dimensionless `S_obs / S_model ~ 1.0` (do NOT trigger `~10x low` `usescratch` HARD STOP on pre-modeled cals, only on 1-Jy-default transfer cals).
9. `ms_applycal` (Step 7: 7a flux, 7b EVERY non-reference cal in its own call with `gainfield=<self>`, never transferring phasecal gain onto pol/leakage cal or leaving `gainfield=''` on `gain.fluxscaled`, 7c target; `calwt=False`, `applymode='calflag'`, `interp='nearest'` cals / `'linear'` target, Antenna-set consistency). Every call (cals and target) goes to the full MS `ms_path`, never `calibrators.ms`; call `ms_flag_summary(ms_path)` before and after each call; >= 15 pp jump -> diagnose, flag, re-solve, re-apply.

**Output:** per-solve summary (caltable, stats, outliers), flag fraction before/after each applycal, confirmation CORRECTED_DATA is populated on target fields, and hand-off for `/image`.
