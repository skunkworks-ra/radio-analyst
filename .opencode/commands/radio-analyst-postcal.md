---
description: Post-calibration continuum target rflag on CORRECTED_DATA (<= 2 rounds, no clip) with per-SPW triage and surviving_spws verification, following skill 13-postcal-rfi-flagging.md.
allowed-tools: mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_flag_summary,
               mcp__plugin_radio-analyst_ms-inspect__ms_spw_amp_severity,
               mcp__plugin_radio-analyst_ms-modify__ms_apply_rflag,
               Bash,
               Read
---

Run post-calibration target RFI flagging on this MS: $ARGUMENTS
Args: MS path, `workdir=<dir>`, `field: <target fields>`, optional `spw: <continuum_spws>` (whole-SPW ID/range CASA syntax; `""` when all SPWs are continuum; required if spectral-line / maser SPWs exist), optional `force_rflag: true|false`, `max_rounds: 1|2`, and retry thresholds (`timedevscale`, `freqdevscale`).
STOP if `field:` is missing or includes calibrators (rflag targets calibrated science-target `CORRECTED_DATA` only).

If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file once before starting and do not load the skill. Otherwise load `radio-interferometry` (`radio-analyst:radio-interferometry`) and Read only `bundles/postcal.md`.

Execute `R1`--`R6` in `bundles/postcal.md` in order; STOP when any `T.*` gate requires a hard stop.
MCP tools take one arg `params`; writes log to `<workdir>/stage_log.jsonl`; every `execute=False` "-> run" uses `run-step.sh --wait 240` per bundle until `status=done` (`rc=0`).
**Tool Authority & Provenance:** Never import or run `casatasks` or `casatools` directly in bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use only MCP tools and MCP-generated scripts via `run-step.sh`). Before every `ms_apply_rflag` call, write a one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`) for `field`, `spw`, `datacolumn`, `timedevscale`, and `freqdevscale`.

**Run order (`bundles/postcal.md` `R1`--`R6`):**
1. `R1`--`R2`: `ms_field_list` (verify target names, no calibrators), `ms_flag_summary(field, spw={ORIG_INPUT_SPW})` (before), `ms_spw_amp_severity(..., datacolumn='CORRECTED_DATA', spw={ORIG_INPUT_SPW}, workdir=workdir)` (before; stop if all SPWs `< 5%` unflagged / `band_floor == null`; if `T.spectrum` already passes and `force_rflag` is false, skip `rflag`).
2. `R3`--`R4`: Round 1 `ms_apply_rflag(datacolumn='corrected', execute=False)` -> run -> `Read({VIS}.flagversions/FLAG_VERSION_LIST)` -> `ms_spw_amp_severity`; optional Round 2 (`4.0/4.0`, hard cap `<= {MAX_ROUNDS} <= 2` rounds total) ONLY if cleanable continuum SPWs still fail `T.spectrum` -> run -> `Read` flag version -> `ms_spw_amp_severity`. Never amplitude-clip, never run `freqdev` on line/maser SPWs, never destructively flag whole SPWs.
3. `R5`--`R6`: `ms_flag_summary(field, spw={ORIG_INPUT_SPW})` (after, check `T.flag_warn`); triage `per_spw[]` (`T.drop_spw`) into whole-SPW CASA `{SURVIVING_SPWS}` (`""` only if input `spw` was `""` and all SPWs survived; `"none"` only on hard stop when no clean surviving continuum SPWs remain; never `'all'`); run final `ms_spw_amp_severity(..., spw={SURVIVING_SPWS}, workdir=workdir)` if any SPW was dropped; verify `T.spectrum` (`T.done`).

**Output (`R6`):** before/after target flag fractions (overall, per-field, per-SPW), rounds + thresholds + flag backup versions, before/after full-continuum + `surviving_spws` spectrum metrics (`spw_noise_density_ratio` / `spw_rms_ratio` as secondary smoothness diagnostics), dropped SPW IDs/reasons, and explicit `surviving_spws: <whole-SPW CASA syntax, or "" only if input spw was "" and all survived, or "none" on hard stop when no clean surviving continuum SPWs remain -- NEVER all>`.
