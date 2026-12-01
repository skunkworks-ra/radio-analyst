---
description: Import a raw ASDM/SDM directory into a verified CASA MS (and split continuum SPWs when mixed spectral-line + continuum or setup SPWs exist). Follows skill 10-precal-workflow.md Step 0.
allowed-tools: mcp__plugin_radio-analyst_ms-create__ms_sdm_summary,
               mcp__plugin_radio-analyst_ms-create__ms_import_asdm,
               mcp__plugin_radio-analyst_ms-inspect__ms_verify_import,
               mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list,
               mcp__plugin_radio-analyst_ms-modify__ms_casa_task,
               Bash,
               Read
---

Import this raw ASDM/SDM directory into a CASA MS: $ARGUMENTS
Args: `sdm_path=<dir>`, `workdir=<dir>`, optional `ms_name=<name>.ms`, `spw=<sel>`, `spw_mode=continuum|all` (default `continuum`). STOP if `sdm_path` or `workdir` is missing.

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill. Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read only `bundles/import.md`.

MCP tools take one arg `params`; writes log to `<workdir>/stage_log.jsonl`; every "-> run" uses `run-step.sh --wait 240` per bundle until `status=done` (`rc=0`).

**Workflow (per `bundles/import.md` Steps 1-4):**
1. `ms_sdm_summary(sdm_path)` -- inspect and report telescope, config, band, SPW continuum/line classes, full-Stokes status, sources/intents, scan balance.
2. `ms_import_asdm(asdm_path=sdm_path, workdir=workdir, ms_name=<if given>, execute=False)` -> run (10--30 min for large SDMs).
3. `ms_verify_import(ms_path, online_flag_file)` -- STOP if `ms_valid`, `flag_file_exists`, or `ready_for_preflag` is False.
4. `ms_spectral_window_list(ms_path)` -- if `spw:` is given, or `spw_mode=continuum` with mixed line/setup SPWs:
   a. Read only the first ~20 lines of `online_flag_file` to check for `spw=` tokens.
   b. Split continuum SPWs to `<workdir>/continuum.ms` via `ms_casa_task(task='split', ...)` -> run (bundle Step 4).
   c. If no `spw=` tokens, pass `<workdir>/continuum.ms` + `online_flag_file` downstream; if `spw=` tokens exist, warn before renumbering.
   Otherwise (homogeneous continuum SPWs or `spw_mode: all`): keep the imported MS as `ms_path`.

**Output:** SDM summary (telescope, config, band, full-Stokes, SPW counts), imported MS path, `online_flags` (`n_commands`), split status (kept/dropped SPWs), and exact downstream `ms_path` + `online_flags`.
