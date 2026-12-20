---
description: Pre-calibration workflow for a CASA Measurement Set (preflag -> priorcals -> setjy -> refant -> initial bandpass -> residual rflag), following the precal algorithm in skill 10-precal-workflow.md.
allowed-tools: mcp__plugin_radio-analyst_ms-inspect__ms_workflow_status,
               mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_elevation_vs_time,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_import,
               mcp__plugin_radio-analyst_ms-modify__ms_set_intents,
               mcp__plugin_radio-analyst_ms-modify__ms_apply_preflag,
               mcp__plugin_radio-analyst_ms-inspect__ms_antenna_amp_stats,
               mcp__plugin_radio-analyst_ms-modify__ms_flag_data,
               mcp__plugin_radio-analyst_ms-modify__ms_generate_priorcals,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_priorcals,
               mcp__plugin_radio-analyst_ms-modify__ms_setjy,
               mcp__plugin_radio-analyst_ms-inspect__ms_pol_cal_conditions,
               mcp__plugin_radio-analyst_ms-inspect__ms_correlator_config,
               mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list,
               mcp__plugin_radio-analyst_ms-modify__ms_setjy_polcal,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_model,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_caltables,
               mcp__plugin_radio-analyst_ms-inspect__ms_refant,
               mcp__plugin_radio-analyst_ms-modify__ms_initial_bandpass,
               mcp__plugin_radio-analyst_ms-modify__ms_apply_initial_rflag,
               mcp__plugin_radio-analyst_ms-inspect__ms_observation_info,
               Bash,
               Read
---

Run pre-calibration on this MS: $ARGUMENTS
Follow the bundle "Precal algorithm" (P1--P11) step by step; every rule and number is in its "Thresholds" table.
Args: MS path, `workdir=<dir>`, `online_flags=<path>|none` (`none` = no ASDM flags, expected), optional `pol_scope: off` / `stokes=I` (explicit Stokes I only; omit to run `P6` polarization feasibility gate), `spw:`, `do_split: false`, `manual_flux:`, plus INSPECT HANDOFF lines (`intents_present`, `cal_fields`, `bp_field`, `bp_cal_min_elevation_deg`, `bp_field_centre_ghz`). STOP if `workdir` or `online_flags` is missing.

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill. Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read only `bundles/precal.md`.

MCP tools take one arg `params`: `{"ms_path": ..., ...}`; writes log to `<workdir>/stage_log.jsonl`; every "-> run" uses `run-step.sh --wait 240` per bundle until `status=done` (`rc=0`); run each generated script as written without Reading it first.
**Tool Authority & Provenance:** Never import or run `casatasks` or `casatools` directly in bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use only MCP tools and MCP-generated scripts via `run-step.sh`). Before every modifying call, write a one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`); call the matching inspection tool first if a parameter has no tool output yet. If two constraints appear to conflict, pick the closest dedicated MCP tool, execute it, inspect the output, and proceed.

**Workflow:**
1. Run the bundle Precal algorithm P1--P11 in order; STOP if any gate fails.
2. Do **NOT** stop after `ms_setjy` (P7): P8--P11 (`ms_initial_bandpass` with `applycal_field=bp_field`, `ms_verify_caltables`, `ms_verify_model` + `ms_apply_initial_rflag`, and final `ms_workflow_status` confirming `T.done`) are mandatory.

**Output:** per-step outcomes, warnings, `workdir` for `/calibrate`, ending with:
```
pol_scope: <on | off (reason)>
angle_cal: <field name | none>
```
