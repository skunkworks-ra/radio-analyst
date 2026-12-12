---
description: Post-calibration rflag on the target's CORRECTED data (rflag only, no clip), verifying target spectrum cleanliness before and after via ms_spw_amp_severity and ms_flag_summary.
allowed-tools: mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_flag_summary,
               mcp__plugin_radio-analyst_ms-inspect__ms_spw_amp_severity,
               mcp__plugin_radio-analyst_ms-modify__ms_apply_rflag,
               Bash,
               Read
---

Args: MS path, `workdir=<dir>`, `field: <target fields>`, optional `spw: <continuum_spws>` (`""` when all SPWs are continuum; required if line/maser SPWs exist). $ARGUMENTS
STOP if `field:` is missing (rflag must target calibrated CORRECTED data only).

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill. Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read only `bundles/postcal.md`.

MCP tools take one arg `params`; writes log to `<workdir>/stage_log.jsonl`; "-> run" uses `run-step.sh --wait 240` per `bundles/postcal.md`.

**Workflow (per `bundles/postcal.md`):**
1. **Scope strictly to continuum SPWs (`specmode='mfs'`) & measure before:** exempt spectral-line / maser SPWs and rest-frequency line windows (narrow lines trigger `chan_diff_*`). Run `ms_flag_summary(ms_path, field=<field>)` and `ms_spw_amp_severity(ms_path, datacolumn='CORRECTED_DATA', field=<field>, spw=<continuum_spws or ''>, workdir=workdir)`.
2. **Bounded `rflag` (`<= 2` rounds max on continuum SPWs; NO destructive whole-SPW flagging):**
   - Round 1: `ms_apply_rflag(ms_path, workdir, field=<field>, spw=<continuum_spws>, datacolumn='corrected', execute=False)` (`5.0/5.0` or retry thresholds -> saves `before_rflag`, `extendflags=True`) -> run, then re-run `ms_spw_amp_severity(..., workdir=workdir)`.
   - Round 2 (optional, ONLY if cleanable RFI remains): at most ONE stricter pass (`timedevscale=4.0, freqdevscale=4.0`, auto-versions `before_rflag_2`) -> run. **HARD CAP `<= 2` rounds; never spin on RFI-saturated/atmospheric SPWs, never run `freqdev` on line/maser SPWs, never destructively flag whole SPWs.**
3. **Per-SPW triage & `surviving_spws` verification (continuum only):**
   - `ms_flag_summary(ms_path, field=<field>)` (after).
   - Drop persistently RFI-saturated, atmospheric-absorption-dominated, or >95%-flagged continuum SPWs (never auto-drop line/maser SPWs) to build `<surviving_spws>` in valid CASA SPW syntax (e.g. `2,3,4,5`, `0~15`, or `""` -- **NEVER** the word `all`).
   - Verify via `ms_spw_amp_severity(..., spw=<surviving_spws>, workdir=workdir)`: `chan_diff_std_over_mad < 1.5`, `max_spw_chan_diff_std_over_mad < 1.8`, `chan_diff_gt10sigma_frac < 0.001` (`spw_noise_density_ratio` / `spw_rms_ratio` secondary smoothness diagnostic only).

**Output:** before/after flag fractions, full-band + `surviving_spws` spectrum metrics, thresholds + rounds (`<= 2`), flag version, and explicit `surviving_spws: <valid CASA SPW syntax -- NEVER the word all>` for downstream `image`, `selfcal`, `image_iquv`.
