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
               mcp__plugin_radio-analyst_ms-modify__ms_casa_task,
               Bash,
               Read
---

Run full calibration on this MS: $ARGUMENTS
Args: full MS path, `workdir=<dir>`, optional `spw:` (whole-SPW selection; any `:chan` suffix is stripped to `{ALL_SPW_WHOLE}` at `C2b`).

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill (except `../07b-gaincal-recovery.md` on `C8a`/`C13r` recovery, or `../08-pband-specifics.md` on VLA P-band). Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read only `bundles/calibrate.md` (and `07b-gaincal-recovery.md` on `C8a`/`C13r` recovery, or `08-pband-specifics.md` on VLA P-band).

Execute `C1`--`C14` in `bundles/calibrate.md` in order; STOP when any `T.*` gate requires a hard stop.
MCP tools take one arg `params`: `{"ms_path": ..., ...}`; writes log to `<workdir>/stage_log.jsonl`; every "-> run" uses `run-step.sh --wait 240` per bundle until `status=done` (`rc=0`).
All `allowed-tools` above (`ms_flag_summary` and `ms_casa_task` included) are granted here even if an earlier stage denied them. Use `ms_casa_task` **only** for `flagmanager(mode='list'|'restore')` in `C13r` on a `>= 15` pp applycal flag jump.
**Tool Authority & Provenance:** Never import or run `casatasks` or `casatools` directly in bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use only MCP tools and MCP-generated scripts via `run-step.sh`). Before every modifying call, write a one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`); call the matching inspection tool first if a parameter has no tool output yet.

**Run order (`bundles/calibrate.md` `C1`--`C14`):**
1. `C1`--`C2`: `ms_workflow_status` (`delay_bandpass_gain` or `applycal_target`), `ms_field_list` on `{CAL_MS}` and `{FULL_MS}`, `ms_spectral_window_list` (`{ALL_SPW_WHOLE}`), `ms_antenna_list`, `ms_verify_priorcals({CAL_MS}, workdir)`, `ms_refant(..., spw={ALL_SPW_WHOLE})` across `{CAL_FIELDS}`.
2. `C3`--`C6`: `G0` -> `K` (cross-SPW outlier check, no autoflag) -> `C5` dead-antenna check (`G0 & K`) -> `B` + `ms_flag_caltable(bandpass.B, execute=True)` + post-flag `ms_calsol_stats`.
3. `C7`--`C9`: single `gain.G` across `{CAL_FIELDS}` -> `C8` post-flight/outliers/`ms_flag_caltable(gain.G, execute=True)` + post-flag `ms_calsol_stats` -> `ms_fluxscale` (or skip on single-calibrator MS).
4. `C10`--`C14`: `T.gate` + `T.ant_intersection` (`delay.K`, `bandpass.B`, `{FINAL_GAIN_TABLE}`) -> `applycal` (`spw={ALL_SPW_WHOLE}`) `7a` (flux), `7b` (every transfer cal with `gainfield=<self>`), `7c` (targets) on `{FULL_MS}` with before/after `ms_flag_summary(..., spw={ALL_SPW_WHOLE})` (`C13r` flagmanager restore + manual flag if jump `>= 0.15`) -> `ms_workflow_status` (`T.done`).

**Output:** per-solve summary (caltable, stats, outliers), derived fluxes vs estimates (or single-cal skip), antenna-set intersection fraction, before/after flag fractions for `7a`/`7b`/`7c`, confirmation `CORRECTED_DATA` is populated on target fields, and hand-off for `/polcal` or `/image`.
