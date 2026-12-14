---
description: One pass of phase-only self-calibration on the target of a calibrated, imaged MS, with a before/after image comparison. Follows skill 12-selfcal.md.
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
               mcp__plugin_radio-analyst_ms-inspect__ms_image_stats,
               Bash,
               Read
---

Args: MS path, `workdir=<dir>`, `imagename=<prefix>` (its tclean script is in `<workdir>/` and `stage_log.jsonl`). $ARGUMENTS

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill. Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read only `bundles/selfcal.md`.

MCP tools take one arg `params`; writes log to `<workdir>/stage_log.jsonl`; every "-> run" uses `run-step.sh --wait 240` per bundle. One pass only (`bundles/selfcal.md` Step 5).

**Workflow (per `bundles/selfcal.md` Steps 0-4):**
1. `ms_workflow_status(ms_path, workdir)` -- confirm Prerequisites. Then `ms_verify_model(ms_path, field=<target field names, comma-separated>)` (names, not IDs: it matches by name). STOP if `per_field` does not list every target field by name, or if any target field's `status` is `UNAVAILABLE` (no MODEL samples) or its `note` says `pinned at MODEL=1 Jy default` (no image pass wrote `savemodel='modelcolumn'`; solving against it pulls the phases toward a point at the phase centre). A `SUSPECT` that only says `par_amp ... outside plausible band` is expected for a faint target model and is not a stop.
2. Step 0: `ms_residual_stats(ms_path, field_id, workdir=workdir)` per target pointing (`ms_field_list(ms_path)`); report `p95_amp / median_amp` per SpW.
3. Step 1: phase-only `ms_gaincal` (`pcal1.g`) -> run; `ms_calsol_stats(pcal1.g, workdir=workdir)` + `ms_plot_caltable_library([pcal1.g], workdir)`. Stop if `abs(phase_mean_deg) < 1` and `phase_rms_deg < 1` on all antennas.
4. Step 2: `ms_applycal` on target with full stack + `pcal1.g` -> run. If `pol_tables:` is given (`stokes=IQUV`), append them before `pcal1.g` in steps 3--4 (`gainfield=''`, `interp='nearest'`).
5. Step 3: Read `workdir/tclean_<prefix basename, '.' as '_'>.py` and call `ms_tclean` with all its params, `imagename=<prefix>_sc1` -> run.
6. Step 4: `ms_image_stats` on `<prefix>_sc1.image.pbcor` (`psf_path`, `pb_level`, `png_path=<prefix>_sc1.png`), plus first image if not supplied.

**Output:** before/after table (`rms_jy`, `residual_rms_jy`, `dynamic_range`, `peak_jy`), `pcal1.g` stats, PNG paths.
