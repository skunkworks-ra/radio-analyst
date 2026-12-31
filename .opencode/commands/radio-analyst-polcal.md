---
description: Polarization calibration sequence on a calibrated MS (Kcross -> D-terms -> Xf -> applycal-with-parang). Follows skill 09-polcal-execution.md.
allowed-tools: mcp__plugin_radio-analyst_ms-inspect__ms_workflow_status,
               mcp__plugin_radio-analyst_ms-inspect__ms_pol_cal_conditions,
               mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list,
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
Args: full MS path, `workdir=<dir>`, optional `angle_cal:`, `spw:`. Solves run on `{CAL_MS}` (`{workdir}/calibrators.ms` if split, else full MS); all Step 5 applies (`5a` calibrators and `5b` target) write to the full MS.

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill (except `../09b-polcal-reference.md` if debugging a manual `setjy` model). Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read only `bundles/polcal.md` (and `09b-polcal-reference.md` if debugging a manual `setjy` model).

Execute `L1`--`L8` in `bundles/polcal.md` in order; STOP when any `T.*` gate requires a hard stop.
MCP tools take one arg `params`; writes log to `<workdir>/stage_log.jsonl`; every `execute=False` "-> run" uses `run-step.sh --wait 240` per bundle until `status=done` (`rc=0`); `ms_flag_caltable(..., execute=True)` runs in-process.
**Tool Authority & Provenance:** Never import or run `casatasks` or `casatools` directly in bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use only MCP tools and MCP-generated scripts via `run-step.sh`). Before every `ms_polcal`/`ms_gaincal`/`ms_setjy_polcal`/`ms_applycal` call, write a one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`) quoting `ms_pol_cal_conditions` verbatim for `leakage_calibrator` (or chosen `leakage_cal_candidates` entry), `pol_angle_calibrator`, and `recommended_df_poltype` (noting any `L2c` override to `{DF_POLTYPE}` when not `leakage_zero_pol` or candidate swapped) -- never fill polcal fields from memory.

**Run order (`bundles/polcal.md` `L1`--`L8`):**
1. `L1`--`L3`: `ms_workflow_status(ms_path, workdir, stokes='IQUV')`, `ms_field_list` (`{CAL_MS}` and `{FULL_MS}`), `ms_spectral_window_list` (active 4-corr circular full-Stokes `{POL_SPW_WHOLE}`), `ms_pol_cal_conditions({CAL_MS}, spw={POL_SPW_WHOLE})` (verify full feasibility: Category A EVPA angle cal + zero-pol `Df` or `>= 3` scans / `>= 30 deg` `Df+QU` cal), `ms_verify_priorcals`, `ms_refant(..., spw={POL_SPW_WHOLE})`, `ms_verify_model(..., spw={POL_SPW_WHOLE})` (required on `{ANGLE_CAL_FIELD}`).
2. `L4` (`kcross.K`): `ms_gaincal(gaintype='KCROSS', field={ANGLE_CAL_FIELD}, spw={POL_SPW_WHOLE}, gainfield=[..., {ANGLE_CAL_FIELD}], ...)` -> run; `ms_calsol_stats` (`T.kcross` validity + cross-SPW phase-turn check; `ms_flag_caltable(mode='manual', execute=True)` on bad SPW).
3. `L5`--`L6` (`dterms.D` & `polangle.X`): `ms_polcal(spw={POL_SPW_WHOLE}, poltype={DF_POLTYPE})` -> run -> `ms_flag_caltable(sigma=5.0, execute=True)` -> `ms_calsol_stats` (`T.dterms`, flag any antenna `amp_mean > 0.20`, stop if scalar `amp_median > 0.10`); run `ms_polcal(spw={POL_SPW_WHOLE}, poltype='Xf')` on `{ANGLE_CAL_FIELD}` and check `T.xf`.
4. `L7`--`L8`: `ms_applycal` (`spw={POL_SPW_WHOLE}`, `parang=True`, `{FINAL_GAIN_TABLE}` + `{POLTABLES}`) onto `{FULL_MS}` for every calibrator (`5a`, `gainfield=<self>`) and targets (`5b`) -> `ms_workflow_status(..., stokes='IQUV')` (`T.done`).

**Output:** per-step summary, `delay_abs_max_ns` + per-SPW `delay_median_ns` (`kcross.K`), `amp_median` + outlier antennas (`dterms.D`), solved leakage cal name/`poltype`/`pa_spread_deg`, Xf status + caveats, target pol-apply confirmation, and hand-off for postcal / `/image` (`stokes='IQUV'`).
