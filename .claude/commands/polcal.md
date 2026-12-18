---
description: Polarization calibration sequence on a calibrated MS (Kcross -> D-terms -> Xf -> applycal-with-parang). Follows skill 09-polcal-execution.md.
allowed-tools: mcp__plugin_radio-analyst_ms-inspect__ms_workflow_status,
               mcp__plugin_radio-analyst_ms-inspect__ms_pol_cal_conditions,
               mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_parallactic_angle_vs_time,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_model,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_priorcals,
               mcp__plugin_radio-analyst_ms-inspect__ms_refant,
               mcp__plugin_radio-analyst_ms-modify__ms_setjy_polcal,
               mcp__plugin_radio-analyst_ms-modify__ms_gaincal,
               mcp__plugin_radio-analyst_ms-modify__ms_polcal,
               mcp__plugin_radio-analyst_ms-modify__ms_flag_caltable,
               mcp__plugin_radio-analyst_ms-modify__ms_applycal,
               mcp__plugin_radio-analyst_ms-inspect__ms_calsol_stats,
               Bash,
               Read
---

Run polarization calibration on this MS: $ARGUMENTS
Args: full MS path, `workdir=<dir>`, optional `angle_cal:`. Solves run on `{CAL_MS}` (`{workdir}/calibrators.ms` if split, else full MS); ALL Step 5 applies (5a calibrators and 5b target) write to the full MS.
Prerequisite: `delay.K`, `bandpass.B`, `gain.G`, and `gain.fluxscaled` (or `gain.G` alone on a single-calibrator MS where `fluxscale` was skipped) exist and CORRECTED is on target.

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill. Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read only `bundles/polcal.md`.

MCP tools take one arg `params`; writes log to `<workdir>/stage_log.jsonl`; every "-> run" uses `run-step.sh --wait 240` per bundle until `status=done`.
**Tool Authority & Provenance:** Never import or run `casatasks` or `casatools` directly in bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use only MCP tools and MCP-generated scripts via `run-step.sh`). Before every `ms_polcal`/`ms_gaincal`/`ms_setjy_polcal`/`ms_applycal` call, write a one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`) quoting `ms_pol_cal_conditions` verbatim for `leakage_calibrator`, `pol_angle_calibrator`, and `recommended_df_poltype` -- never fill polcal fields from memory.

**Workflow (per `bundles/polcal.md` Reading the conditions & Steps 2-5):**
1. `ms_workflow_status(ms_path, workdir, stokes='IQUV')` -- STOP unless `next_recommended_step` is `polcal` or `applycal_pol_target` (exception: `postcal_target_rfi` or `first_image` with `retry:` in args to redo polcal).
2. `ms_pol_cal_conditions(calibrators.ms)` -- apply bundle "Reading the conditions" (Cat A -> Steps 4-7 incl. Xf; no angle std -> Steps 4, 5, 7 + report uncalibrated EVPA; note `variability_warning` and `< 30 deg` PA). Use `angle_cal:` if given. Placeholders: `ms_verify_priorcals(calibrators.ms, workdir)`, `ms_refant(calibrators.ms, field=<angle cal>)`, `ms_field_list` on `calibrators.ms` and full MS.
3. `ms_verify_model(calibrators.ms, field=<all cals>, polcal_fields=<angle cal>)` -- run `ms_setjy_polcal` only if precal skipped pol scope (then redo calibration).
4. Kcross (Step 2): `ms_gaincal` (`gaintype='KCROSS'`, `gainfield=[..., angle_cal]` on `gain.G` -- never blank -> `kcross.K`) -> run. Omit `smodel` when `angle_cal` has polarized `MODEL_DATA` from `ms_setjy_polcal` (only pass `smodel` on unmodeled source). `ms_calsol_stats(kcross.K)` -> report `delay_abs_max_ns` and per-SPW `delay_median_ns`; check cross-SPW coherence (`MAD_spw_ns * spw_bw_ghz << 0.1`) and flag any SPW jump `> 0.25` cycles AND `> 5 * MAD_spw_ns` via `ms_flag_caltable(workdir/kcross.K, workdir=workdir, mode='manual', spw='<bad_spw>', reason=..., execute=True)` before Step 5.
5. D-terms (Step 3): `ms_polcal` (`poltype='Df'|'Df+QU'`, `gainfield=[..., leakage_cal, '']` -> `dterms.D`) -> run; `ms_flag_caltable(dterms.D, workdir=workdir, sigma=5.0, execute=True)`; `ms_calsol_stats(dterms.D)` -> report `amp_median` and `outliers.amp_outliers_n_antennas`.
6. Xf (Step 4, only if angle std observed): `ms_polcal` (`poltype='Xf'`, `gainfield=[..., angle_cal, '', '']` -> `polangle.X`) -> run.
7. Applycal (Step 5): `ms_applycal` with mandatory `parang=True` using `gain.fluxscaled` (or `gain.G` only on a single-calibrator MS where `fluxscale` was skipped) + `kcross.K` + `dterms.D` (+ `polangle.X` if solved); every call goes to the full MS `ms_path`: `gainfield=<self>` on EVERY cal (5a; never transfer phasecal gain or leave `gainfield=''` on the gain table), `gainfield=phase_cal` (or `flux_cal` on a single-cal MS) on target (5b).

**Output:** per-step summary, `delay_abs_max_ns` (`kcross.K`), `amp_median` + outlier antennas (`dterms.D`), Xf status + reason, target pol-apply confirmation, and `/image` hand-off (`stokes='IQUV'`).
