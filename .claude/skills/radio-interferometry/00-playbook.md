# 00 — Playbook (stage → next action)

## Mandatory 5-Stage E2E Contract (read each stage's file before its write tools)

1. **Inspect** -> Read `01-workflow.md` + `01b-workflow-phase2.md`
2. **Precal** -> Read `10-precal-workflow.md` (`missing_precal_steps == []`)
3. **Calibrate** (+ Polcal if IQUV) -> Read `07-calibration-execution.md` (+ `09-polcal-execution.md`)
4. **Postcal target spectrum gate (`next_recommended_step == 'postcal_target_rfi'`)** -> Read `13-postcal-rfi-flagging.md` and run `ms_spw_amp_severity(ms_path, datacolumn='CORRECTED_DATA', field=<targets>, spw=<continuum_spws or ''>, workdir=workdir)`; if `T.spectrum` fails (`chan_diff_std_over_mad >= 1.5`, `max_spw_chan_diff_std_over_mad >= 1.8`, or `chan_diff_gt10sigma_frac >= 0.001`; `spw_rms_ratio` / `spw_noise_density_ratio` are secondary smoothness diagnostics), run `R1`--`R6` (`<= 2` `ms_apply_rflag` rounds on continuum SPWs, never clip targets, never destructively flag whole SPWs, select clean `{SURVIVING_SPWS}`)
5. **Image (`next_recommended_step == 'first_image'`)** -> **MUST Read `11-imaging.md` before calling `ms_tclean`** (never ship an unmasked quick-look or a non-converged/rejected image)

Find your current state in the left column. Run the right-column tool
(or read the named skill file for decision tables).

## Stage transitions

| Current state | Next action |
|---------------|-------------|
| Starting from ASDM | Run `/import` or read `00b-import.md` (`ms_sdm_summary` -> `ms_import_asdm(..., execute=False)` -> run -> `ms_verify_import`; split continuum SPWs if mixed line+continuum or setup SPWs exist) |
| MS imported, no intents | `ms_set_intents(ms_path)` → proceed |
| MS imported, intents present | Run `/inspect` or read `01-workflow.md` |
| Phase 1 + 2 inspection done, go decision | Run `/precal` or read `10-precal-workflow.md` |
| Pre-cal complete (`ms_workflow_status.next_recommended_step == 'delay_bandpass_gain'`, `missing_precal_steps == []`) | Run `/calibrate` or read `07-calibration-execution.md` |
| Calibration solve done (`next_recommended_step == 'postcal_target_rfi'`, or `'polcal'` for IQUV) | For pol: `/polcal` or read `09-polcal-execution.md`. Then **MUST run `ms_spw_amp_severity(ms_path, datacolumn='CORRECTED_DATA', field=<targets>, spw=<continuum_spws or ''>, workdir=workdir)`** (read `13-postcal-rfi-flagging.md` if `T.spectrum` fails: run `/postcal` bounded `<= 2` `rflag` rounds on continuum SPWs + `{SURVIVING_SPWS}` triage) until `next_recommended_step == 'first_image'` |
| Target spectrum measured on every target field (`next_recommended_step == 'first_image'`; this does not mean clean: read the `ms_spw_amp_severity` values against the thresholds in step 4 above) | **MUST Read `11-imaging.md` before calling `ms_tclean`**, then run `/image` (`stokes='I'`, then optional `/selfcal`, then `stokes='IQUV'` continuum if polcal ran) |
| First-pass Stokes I image done | Read `12-selfcal.md` -- one-pass phase selfcal (`S1`--`S7`) with before/after comparison and clean rollback on divergence |
| Final applycal done, RFI on target/phase cal | Read `13-postcal-rfi-flagging.md` -- bounded continuum target `rflag` (`R1`--`R6`), plus interactive residual clip on primaries only |

## Unknown state? Use ms_workflow_status(ms_path, workdir) — it returns a next_recommended_step label.

## Record every step that worked

See `ledger.md`.

## Load skill files on demand
- 00b-import.md -- raw ASDM/SDM triage, import, and continuum SPW split (`M1`--`M6`)
- 01-workflow.md / 01b-workflow-phase2.md -- orientation + instrument sanity
- 02-orientation.md -- band tables, intents, mosaics
- 03-instrument-sanity.md -- array configs, elevation/PA/flag thresholds
- 04-diagnostic-reasoning.md -- report template, go/no-go
- 05-calibrator-science.md -- flux standards, resolved sources
- 06-failure-modes.md -- recovery paths
- 07-calibration-execution.md -- calibration algorithm (`C1`--`C14`; read only when you reach calibration)
- 07b-gaincal-recovery.md -- gaincal recovery trees + escalation (read only when a `07` `C8a` or `C13r` check fails)
- 08-pband-specifics.md -- VLA P-band
- 09-polcal-execution.md -- polarization calibration algorithm (`L1`--`L8`)
- 09b-polcal-reference.md -- polarization reference tables (on demand from `09`)
- 10-precal-workflow.md -- pre-calibration algorithm (`P1`--`P11`)
- 11-imaging.md -- target imaging algorithm (`A1`--`A14`, threshold table)
- 12-selfcal.md -- single-pass phase selfcal algorithm (`S1`--`S7`) with rollback on divergence
- 13-postcal-rfi-flagging.md -- postcal target RFI flagging algorithm (`R1`--`R6`) + interactive reference

Read each file with the Read tool when you reach that stage — do not load everything up front.
