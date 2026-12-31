# 00 -- Playbook (state -> next stage)

## E2E dispatch algorithm

Unknown state? Call `ms_workflow_status(ms_path, workdir, stokes='IQUV' if
pol_scope == 'on' else 'I')` (`stokes` defaults to `'I'`, so pass `stokes='IQUV'`
whenever `precal` `P6` passed the polarization feasibility gate `pol_scope == 'on'`)
and dispatch on `next_recommended_step` (never skip a stage; read each stage file
before its write tools).

Fail-safe partial-SPW acceptance predicates (never false-pass partial-field or
unreadable state):
- `cal_ok`: `next_recommended_step` is past `'delay_bandpass_gain'` (not
  `'probe_failed_*'`), AND (`corrected_populated_target == True`, OR explicit
  partial `{ALL_SPW_WHOLE}` with `field_flags['corrected_populated_target']['flag']
  == 'PARTIAL'` and non-empty all-`list[int]` `uncalibrated_target_spws`
  disjoint from `{ALL_SPW_WHOLE}`).
- `pol_ok` (when `pol_scope == 'on'`): `polcal_solves_completed` holds
  `'Kcross'`, `'Df'`, `'Xf'`, AND (`pol_applied_target == True`, OR partial
  `{POL_SPW_WHOLE}` with `field_flags['pol_applied_target']['flag'] == 'PARTIAL'`
  and non-empty all-`list[int]` `uncalibrated_pol_target_spws` disjoint from
  `{POL_SPW_WHOLE}`).

```
1. Raw ASDM/SDM dir            -> Read 00b-import.md (M1--M6) -> MS + .flagonline.txt.
2. Fresh MS (not yet inspected)-> Read 01-workflow.md (I1--I6) + 01b-workflow-phase2.md
                                  (I7--I12) BEFORE writing intents (so INFERRED roles can
                                  be cross-checked against scan time shares). The /inspect
                                  handoff does not replace I1--I12.
3. Inspection go / precal incomplete (missing_precal_steps != [] or next in
   {'set_intents', 'apply_preflag', 'generate_priorcals', 'setjy',
    'initial_bandpass', 'apply_initial_rflag_then_applycal'})
                               -> Read 10-precal-workflow.md (P1--P11; P3 runs
                                  ms_set_intents(ms_path, workdir, execute=True) if
                                  intents are missing) until missing_precal_steps == [].
4. next == 'delay_bandpass_gain' OR (next == 'applycal_target' and NOT cal_ok)
                               -> Read 07-calibration-execution.md (C1--C14) until
                                  cal_ok, then check T.coherence (SKILL.md E4)
                                  before any imaging.
5. pol_scope == on AND cal_ok AND NOT pol_ok (next in {'polcal',
   'applycal_pol_target'} or 'applycal_target' on partial SPW)
                               -> Read 09-polcal-execution.md (L1--L8) until
                                  pol_ok.
6. next == 'postcal_target_rfi' OR (cal_ok AND (pol_scope == off or pol_ok)
   AND 'tclean' not in stages_completed AND no post-applycal in-scope
   continuum spw_amp_severity yet)
                               -> Run ms_spw_amp_severity (whole-SPW) and
                                  ms_vis_amp_time_stats on continuum target
                                  CORRECTED_DATA; if T.spectrum or T.time_outlier
                                  fails, Read 13-postcal-rfi-flagging.md (R1--R6).
7. next == 'first_image' OR (cal_ok AND (pol_scope == off or pol_ok) AND
   'tclean' not in stages_completed AND post-applycal T.coherence, T.spectrum,
   T.time_outlier passed on {SURVIVING_SPWS})
                               -> Read 11-imaging.md (A1--A14) -> Stokes I image.
8. next == 'selfcal_or_done' OR (cal_ok AND (pol_scope == off or pol_ok) AND
   'tclean' in stages_completed)
                               -> Optional: Read 12-selfcal.md (S1--S7, one pass +
                                  rollback on divergence).
                                  If pol_scope == on (polcal ran): run 11-imaging.md
                                  (A1--A14, stokes='IQUV',
                                  spw=intersect({SURVIVING_SPWS}, {POL_SPW_WHOLE})
                                  [hard-stop if empty], savemodel='none').
                                  End: render replay & build report (ledger.md / report).
9. next starts with 'probe_failed_'
                               -> STOP and report unreadable MS / missing calibration
                                  column before running further write steps.
```

## Stage transitions

| Current state | Next action |
|---|---|
| Starting from ASDM | Run `/import` or read `00b-import.md` (`M1`--`M6`; split continuum SPWs if mixed line+continuum or setup SPWs exist) |
| MS imported, not yet inspected | Read `01-workflow.md` + `01b-workflow-phase2.md` and run `I1`--`I12` (before writing intents). `/inspect` only makes the five-line precal handoff; it skips the `T.meta` / `T.ant` stop checks |
| Phase 1 + 2 inspection done, go decision (including missing intents) | Run `/precal` or read `10-precal-workflow.md` (`P1`--`P11`; `P3` calls `ms_set_intents(ms_path, workdir, execute=True)` when intents are absent) |
| Pre-cal complete (`next_recommended_step == 'delay_bandpass_gain'`, or `'applycal_target'` with NOT `cal_ok`; `missing_precal_steps == []`) | Run `/calibrate` or read `07-calibration-execution.md` (`C1`--`C14`) until `cal_ok` |
| Calibration solve done (`cal_ok` holds -- full `next_recommended_step in ('postcal_target_rfi', 'polcal', 'applycal_pol_target')`, or verified `PARTIAL` with `'applycal_target'` -- and `'tclean' not in stages_completed`) | **MUST check `T.coherence` (`ms_corrected_stats`, `SKILL.md` `E4`) first**; when `pol_scope == on` and NOT `pol_ok`: `/polcal` or read `09-polcal-execution.md` (`L1`--`L8`) until `pol_ok`. Then **run `ms_spw_amp_severity` (whole-SPW) and `ms_vis_amp_time_stats`** on continuum target `CORRECTED_DATA`; if `T.spectrum` fails (`chan_diff_std_over_mad >= 1.5`, `max_spw_chan_diff_std_over_mad >= 1.8`, or `chan_diff_gt10sigma_frac >= 0.001`) or `T.time_outlier` fails (`npts >= 0.25 * median_npts` with `ratio_to_median >= 2.0`), read `13-postcal-rfi-flagging.md` (`R1`--`R6`, `<= 2` `rflag` rounds, `{SURVIVING_SPWS}` triage) until `next_recommended_step == 'first_image'` (or `T.spectrum` and `T.time_outlier` pass on `{SURVIVING_SPWS}` under verified `PARTIAL` `cal_ok`/`pol_ok`) |
| Target spectrum measured on every target field (`next_recommended_step == 'first_image'`, or verified `PARTIAL` `cal_ok`/`pol_ok` with post-applycal `T.coherence`, `T.spectrum`, and `T.time_outlier` passed on `{SURVIVING_SPWS}` and `'tclean' not in stages_completed`) | **MUST Read `11-imaging.md` before calling `ms_tclean`**, then run `/image` (`stokes='I'`, then optional `/selfcal`, then `stokes='IQUV'` continuum on `spw=intersect({SURVIVING_SPWS}, {POL_SPW_WHOLE})` [hard-stop if empty] if polcal ran) |
| First-pass Stokes I image done (`next_recommended_step == 'selfcal_or_done'`, or verified `PARTIAL` `cal_ok`/`pol_ok` with `'tclean' in stages_completed`) | Optional: read `12-selfcal.md` (`S1`--`S7`, one-pass phase selfcal with rollback on divergence); if `pol_scope == on`, run `11-imaging.md` (`stokes='IQUV'`, `spw=intersect({SURVIVING_SPWS}, {POL_SPW_WHOLE})` [hard-stop if empty], `savemodel='none'`) |
| Final applycal done, RFI on calibrators/target | Read `13-postcal-rfi-flagging.md` (`R1`--`R6` continuum target `rflag`; interactive residual clip on primaries only) |

## Load skill files on demand

Read each file with `Read` only when you reach that stage (see `ledger.md` for
automatic `stage_log.jsonl` replay tracking):
- `00b-import.md` -- raw ASDM/SDM triage, import, and continuum SPW split (`M1`--`M6`)
- `01-workflow.md` / `01b-workflow-phase2.md` -- Phase 1 orientation (`I1`--`I6`) + Phase 2 instrument sanity (`I7`--`I12`)
- `02-orientation.md` -- band tables, intents, mosaics
- `03-instrument-sanity.md` -- array configs, elevation/PA/flag reference
- `04-diagnostic-reasoning.md` -- report template, go/no-go
- `05-calibrator-science.md` -- flux standards, resolved sources
- `06-failure-modes.md` -- recovery paths
- `07-calibration-execution.md` -- calibration algorithm (`C1`--`C14`)
- `07b-gaincal-recovery.md` -- gaincal recovery trees (only when a `07` `C8a` or `C13r` check fails)
- `08-pband-specifics.md` -- VLA P-band
- `09-polcal-execution.md` -- polarization calibration algorithm (`L1`--`L8`)
- `09b-polcal-reference.md` -- polarization reference tables (on demand from `09`)
- `10-precal-workflow.md` -- pre-calibration algorithm (`P1`--`P11`)
- `11-imaging.md` -- target imaging algorithm (`A1`--`A14`, threshold table)
- `12-selfcal.md` -- single-pass phase selfcal algorithm (`S1`--`S7`, rollback on divergence)
- `13-postcal-rfi-flagging.md` -- postcal target RFI flagging algorithm (`R1`--`R6`) + interactive reference
