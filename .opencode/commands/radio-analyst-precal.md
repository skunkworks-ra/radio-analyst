---
description: Pre-calibration workflow for a CASA Measurement Set (preflag -> priorcals -> setjy -> refant -> initial bandpass -> residual rflag). Follows skill 10-precal-workflow.md.
allowed-tools: mcp__plugin_radio-analyst_ms-inspect__ms_workflow_status,
               mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_import,
               mcp__plugin_radio-analyst_ms-modify__ms_set_intents,
               mcp__plugin_radio-analyst_ms-modify__ms_apply_preflag,
               mcp__plugin_radio-analyst_ms-modify__ms_generate_priorcals,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_priorcals,
               mcp__plugin_radio-analyst_ms-modify__ms_setjy,
               mcp__plugin_radio-analyst_ms-inspect__ms_pol_cal_conditions,
               mcp__plugin_radio-analyst_ms-inspect__ms_correlator_config,
               mcp__plugin_radio-analyst_ms-modify__ms_setjy_polcal,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_model,
               mcp__plugin_radio-analyst_ms-inspect__ms_refant,
               mcp__plugin_radio-analyst_ms-modify__ms_initial_bandpass,
               mcp__plugin_radio-analyst_ms-modify__ms_apply_initial_rflag,
               mcp__plugin_radio-analyst_ms-inspect__ms_observation_info,
               Bash,
               Read
---

Run pre-calibration on this MS: $ARGUMENTS
Args: MS path, `workdir=<dir>`, `online_flags=<path>|none` (`none` = no ASDM flags, expected). STOP if `workdir` or `online_flags` is missing.

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill. Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read only `bundles/precal.md`.

Execute in order; STOP if a gate fails. Run each generated script as written; do not Read it first.
MCP tools take one arg `params`: `{"ms_path": ..., ...}`; writes log to `<workdir>/stage_log.jsonl`; every "-> run" uses `run-step.sh --wait 240` per bundle until `status=done`.
**Tool Authority & Provenance:** Never import or run `casatasks` or `casatools` directly in bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use only MCP tools and MCP-generated scripts via `run-step.sh`). Before every modifying call, write a one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`); call the matching inspection tool first if a parameter has no tool output yet. If two constraints appear to conflict, pick the closest dedicated MCP tool, execute it, inspect the output, and proceed.

**Mandatory completion:** Do **NOT** stop after `ms_setjy` (step 6). You **MUST** complete steps 7--10 (`ms_initial_bandpass`, `ms_verify_model` + `ms_apply_initial_rflag`, and `ms_workflow_status` confirming `missing_precal_steps == []` and `next_recommended_step == "delay_bandpass_gain"`).

**Workflow (per `bundles/precal.md` Steps 1-6):**
1. `ms_workflow_status(ms_path, workdir)` -- STOP if `ms_valid` is False or `next_recommended_step` is past pre-cal.
2. `online_flags=<path>`: `ms_verify_import(ms_path, online_flag_file)` (STOP if `ready_for_preflag` is False). `online_flags=none`: skip.
3. Missing intents: `ms_set_intents(ms_path, workdir, execute=True)` (one call, no preview); replace `cal_fields` with its `field_intent_map` `CALIBRATE_*` fields.
4. `ms_apply_preflag(ms_path, workdir, cal_fields=<comma-sep>, online_flag_file=<path or "">, execute=False)` -> run (bundle Step 2). If asked not to split `ms_path`, pass `do_split=False` (flagging in place, `cal_fields` optional) and use `ms_path` instead of `calibrators.ms` as `<cal_ms>` in steps 5--9.
5. `ms_generate_priorcals(<cal_ms>, workdir, execute=False)` -> run; `ms_verify_priorcals(<cal_ms>, workdir)` -> `priorcals_list` (bundle Step 3; `<cal_ms>` is `calibrators.ms` by default, or `ms_path` when `do_split=False`).
6. If `pol_scope: off` in args, run `ms_setjy(<cal_ms>, workdir, usescratch=True, execute=False)` -> run and check warnings. Else call `ms_pol_cal_conditions(<cal_ms>)` + `ms_correlator_config(<cal_ms>)` and follow bundle Step 4 (if pol in scope: exclude angle cal from `ms_setjy`, run `ms_setjy_polcal` + `ms_verify_model(polcal_fields=...)` before step 8; else `ms_setjy`). Record `pol_scope` (`on` + angle cal, or `off` + reason/tool value).
7. `ms_refant(<cal_ms>, field=bp_field)`, one call.
8. `ms_field_list(<cal_ms>)` -> pick `uvrange` (bundle Step 5), then `ms_initial_bandpass(<cal_ms>, bp_field, applycal_field=bp_field, ref_ant=ref_ant, workdir=workdir, priorcals=<priorcals_list>, uvrange=<uvrange>, execute=False)` -> run.
9. `ms_verify_model(<cal_ms>, field=bp_field)`. If its `note` says `pinned at MODEL=1 Jy default`: when `bp_field` is in `ms_setjy` `skipped_fields` (not a flux standard), call `ms_apply_initial_rflag(<cal_ms>, workdir, field=bp_field, skip_no_model=True)` (flags nothing, records the skip); otherwise STOP (setjy should have modelled a flux standard). Else `ms_apply_initial_rflag(<cal_ms>, workdir, field=bp_field, execute=False)` -> run.
10. Gate: `ms_workflow_status(ms_path, workdir)` -- confirm `missing_precal_steps == []` and `next_recommended_step == "delay_bandpass_gain"`; report go/no-go.

**Output:** per-step outcomes, warnings, `workdir` for `/calibrate`, ending with:
```
pol_scope: <on | off (reason)>
angle_cal: <field name | none>
```
