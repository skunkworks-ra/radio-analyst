---
description: Import a raw ASDM/SDM directory into a verified CASA MS (and split continuum SPWs when mixed spectral-line + continuum or setup SPWs exist), following skill 00b-import.md.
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

Execute `M1`--`M6` in `bundles/import.md` in order.
MCP tools take one arg `params`; writes log to `<workdir>/stage_log.jsonl`; every `execute=False` "-> run" uses `run-step.sh --wait 240` per bundle until `status=done` (`rc=0`).
**Tool Authority & Provenance:** Never import or run `casatasks` or `casatools` directly in bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use only MCP tools and MCP-generated scripts via `run-step.sh`). Use `ms_casa_task` ONLY for `split` in `M5`. Never edit `.flagonline.txt`. Before every `ms_import_asdm` or `ms_casa_task(task='split')` call, write a one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`) for `asdm_path`, `vis`, `outputvis`, and `spw`.

**Run order (`bundles/import.md` `M1`--`M6`):**
1. `M1`--`M2`: Validate `sdm_path`/`workdir`; `ms_sdm_summary(sdm_path)` (`T.triage`: `sdm_dir` -> `{RESOLVED_SDM}`, `telescope`, `array_config`, `band_inferred`, cross-hand `full_stokes`, per-SPW `spectral_mode_inferred`, fields/intents, scan balance).
2. `M3`--`M4`: Skip `M3` on retry if `stage_log.jsonl` `import_asdm` products already pass `ms_verify_import`; else `ms_import_asdm(asdm_path={RESOLVED_SDM}, workdir=workdir, ms_name=<if given>, execute=False)` -> run (10--30 min for large SDMs); read exact `{RAW_MS}` and `{ONLINE_FLAGS}` from `run-step.sh` stdout or `stage_log.jsonl` (not `execute=False`'s `null` fields); `ms_verify_import({RAW_MS}, {ONLINE_FLAGS})` (`T.import`: STOP unless `ms_valid`, `flag_file_exists`, and `ready_for_preflag` are all True).
3. `M5`: `ms_spectral_window_list({RAW_MS})` -- if `spw:` is given or `spw_mode=continuum` with mixed line/setup SPWs, verify `grep -v '^[[:space:]]*#' <online_flags> | grep -ciE '\bspw[[:space:]]*=' || true` is `0` (`T.split`; STOP if `> 0`), archive any incomplete `continuum.ms`, split `{KEEP_SPWS}` to `<workdir>/continuum.ms` via `ms_casa_task(task='split', ...)` -> run, and verify `ms_spectral_window_list('<workdir>/continuum.ms')` (`n_spw`). Emit `continuum_spws:` strictly in downstream `ms_path` SPW numbering (`""` if all SPWs in downstream `ms_path` are continuum, explicit whole-SPW IDs if mixed, `"none"` only on hard stop -- never `'all'` or pre-split IDs).

**Output (`M6`):** SDM summary (`telescope`, `array_config`, `band_inferred`, `full_stokes`, SPW counts), raw imported MS path, `online_flags` (`flag_file_n_commands`), split status (pre-split kept/dropped SPWs), and exact downstream `ms_path`, `online_flags`, and `continuum_spws`.
