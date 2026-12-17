# 10 -- Pre-Calibration Workflow

## Purpose

Take an imported Measurement Set through pre-calibration to a flagged
calibrator MS with prior calibration tables, flux/polarization models, initial
bandpass, and initial residual RFI flagging ready for the full calibration
solve (skill 07). "Precal algorithm" decides every step. "Thresholds" holds
every rule and number once. The Step sections after them are recipes: how to
set parameters and call the tools.

---

## Precal algorithm

Threshold names (`T.x`) are rows of "Thresholds" below.

```
P1.  ms_workflow_status(ms_path, workdir).
     Stop if ms_valid == False, next_recommended_step starts with
     "probe_failed_", or missing_precal_steps == [].
     If INSPECT HANDOFF lines are absent from args: call
     ms_field_list(ms_path) for {CAL_FIELDS}, {BP_FIELD},
     {BP_CENTRE_GHZ} and ms_elevation_vs_time(ms_path, workdir=workdir)
     for {BP_MIN_EL}.
P2.  Online flags (Step 1):
     - online_flags=<path> -> ms_verify_import(ms_path, online_flag_file).
       Check T.import -> fail: hard stop.
     - online_flags=none -> skip verify; pass online_flag_file="".
     - online_flags omitted -> stop and ask.
P3.  Intents:
     - "set_intents" not in stages_completed AND
       (intents_populated == False or intents_present == no) ->
       ms_set_intents(ms_path, workdir, execute=True) once (no preview);
       replace {CAL_FIELDS} with CALIBRATE_* fields from field_intent_map.
     - "set_intents" in stages_completed (retry) -> do not call
       ms_set_intents again; refresh {CAL_FIELDS} from ms_field_list(ms_path).
P4.  Preflag and split (Step 2): ms_apply_preflag(ms_path, workdir,
     cal_fields={CAL_FIELDS} (or "" if do_split=False),
     online_flag_file={ONLINE_FLAG_FILE},
     spw={USER_SPW_WHOLE} (or "" if do_split=False),
     do_split={DO_SPLIT}, execute=False) -> run.
     Set {CAL_MS} = {WORKDIR}/calibrators.ms if do_split=True, else {VIS}.
P5.  Priorcals (Step 3): ms_generate_priorcals({CAL_MS}, workdir,
     execute=False) -> run; ms_verify_priorcals({CAL_MS}, workdir).
     Check T.priorcals -> fail: hard stop.
     Record {PRIORCALS} = priorcals_list.
P6.  Polarization scope (Step 4):
     - pol_scope: off in args -> pol_scope = off, {ANGLE_CAL} = none.
     - Otherwise -> ms_pol_cal_conditions({CAL_MS}) and
       ms_correlator_config({CAL_MS}); apply T.pol_scope to set
       pol_scope and {ANGLE_CAL}.
P7.  Flux and polarization models (Step 4):
     - pol_scope == off OR {ANGLE_CAL} == none ->
       ms_setjy({CAL_MS}, workdir, usescratch=True,
       manual_flux={MANUAL_FLUX} (if given), execute=False).
       If flux_fields == [] -> hard stop (report skipped_no_standard /
       skipped_fields). Else -> run.
     - pol_scope == on AND {ANGLE_CAL} != none ->
       ms_setjy({CAL_MS}, workdir, usescratch=True,
       exclude_fields={ANGLE_CAL}, manual_flux={MANUAL_FLUX} (if given),
       execute=False) -> run if flux_fields is non-empty (else skip
       empty script);
       ms_setjy_polcal({CAL_MS}, field={ANGLE_CAL}, workdir=workdir,
       spw={USER_SPW}, execute=False) -> run;
       ms_verify_model({CAL_MS}, field={CAL_FIELDS},
       polcal_fields={ANGLE_CAL}) -> check T.model cross-hands on
       {ANGLE_CAL} (for do_split=False with {USER_SPW}, evaluate only
       SPWs inside {USER_SPW}): fail -> hard stop.
     Check ms_setjy warnings, skipped_fields, and skipped_no_standard.
P8.  UV limits and refant (Step 5):
     - ms_field_list({CAL_MS}) -> check {BP_FIELD} resolved_source and
       warnings against T.uvlimit (call ms_observation_info({CAL_MS})
       only if config is unknown). Unusable {BP_FIELD} -> switch to
       another bandpass cal (and refresh {BP_CENTRE_GHZ} and {BP_MIN_EL}
       via ms_elevation_vs_time) or stop.
     - ms_refant({CAL_MS}, field={BP_FIELD}) -> apply T.refant (exclude
       antennas named in T.uvlimit warnings). Record top 3 candidates.
P9.  Initial bandpass (Step 6): ms_initial_bandpass({CAL_MS},
     bp_field={BP_FIELD}, applycal_field={BP_FIELD}, ref_ant={REFANT},
     workdir=workdir, priorcals={PRIORCALS}, all_spw={USER_SPW},
     uvrange={UVRANGE}, target_fields={IBP_TARGET_FIELDS},
     execute=False) -> run.
     Verify with ms_verify_caltables({CAL_MS},
     init_gain_table={WORKDIR}/init_gain.g, bp_table={WORKDIR}/BP0.b).
     Non-zero rc OR caltables_valid == False -> check {BP_FIELD} and
     {PRIORCALS}, regenerate and retry ONCE with rank-2 refant (explicit
     exception to the non-zero rc stop rule); still failing -> hard stop.
P10. Model check and initial residual rflag (Step 7):
     ms_verify_model({CAL_MS}, field={BP_FIELD}). Check T.model:
     - Real model -> ms_apply_initial_rflag({CAL_MS}, workdir,
       field={BP_FIELD}, timedevscale/freqdevscale from T.rflag,
       execute=False) -> run.
     - 1 Jy default AND {BP_FIELD} in ms_setjy skipped_fields ->
       ms_apply_initial_rflag({CAL_MS}, workdir, field={BP_FIELD},
       skip_no_model=True).
     - 1 Jy default AND {BP_FIELD} NOT in skipped_fields -> hard stop.
P11. Completion gate: ms_workflow_status(ms_path, workdir).
     Check T.done -> fail: hard stop.
     Done: report per-step outcomes, warnings, workdir, pol_scope,
     angle_cal.
```

Side rules:
- Pre-calibration is NOT complete after `ms_setjy` (P7). P8--P11 are mandatory.
- Never run `ms_initial_bandpass` or `ms_apply_initial_rflag` on a distinct
  `angle_cal`, on a phase calibrator, or on target fields (`applycal_field`
  and `field` are strictly `{BP_FIELD}`).
- Never iterate `ms_initial_bandpass` once `init_gain.g` and `BP0.b` are valid.
  To reset a corrupted FLAG state, restore the flag backup or re-split `{CAL_MS}`.
- Never import or run `casatasks` or `casatools` directly in bash. Run every
  generated script as written via `run-step.sh --wait 240` until `status=done`
  (`rc=0`); do not Read the script first.
- Before every modifying call, record a one-line Pre-Call Provenance Gate check
  (`parameter | tool_name -> exact_returned_value | value_to_pass`).

---

## Thresholds

| Name | Rule |
|---|---|
| `T.import` | `ms_verify_import`: `ready_for_preflag == True` (`ms_valid == True` AND `flag_file_exists == True` AND `flag_file_n_commands > 0`); any False -> hard stop |
| `T.priorcals` | `ms_verify_priorcals` `tables[]`: `gain_curves.gc` `valid == True` (all bands, hard stop); `opacities.opac` `valid == True` when `{BP_CENTRE_GHZ} >= 18` (hard stop; note and continue below 18 GHz); `requantizer.rq` pass whenever `valid == True` (skipped when `SYSPOWER` has no rows); `antpos.ap` optional |
| `T.pol_scope` | `{ANGLE_CAL} = pol_angle_calibrator.field_name` iff `pol_angle_calibrator.available == True` AND `pol_angle_calibrator.pol_angle_deg` is not `null` (not flagged `UNAVAILABLE` in `field_flags`), else `none`. `pol_scope = on` iff `ms_correlator_config.full_stokes == True` AND at least one D-term path holds in `ms_pol_cal_conditions`: (a) `leakage_calibrator.available == True` AND `leakage_calibrator.effective_role_at_band == 'leakage_zero_pol'` (`n_calibrator_scans >= 1`), OR (b) any `leakage_cal_candidates[]` entry with `name in {CAL_FIELDS}` and `effective_role_at_band in ('angle_known_pol', 'known_pol')` has `n_scans >= 2` (and if `is_identified_angle_cal`, `{ANGLE_CAL} != none`), OR (c) any `leakage_cal_candidates[]` entry with `name in {CAL_FIELDS}` has `n_scans >= 3` and `pa_spread_deg >= 10.0` (note marginal coverage when `< 30.0`). Else `pol_scope = off` with the failing tool value as reason |
| `T.uvlimit` | From `ms_field_list({CAL_MS})` on `{BP_FIELD}`: warning `pass uvrange='...'` -> pass that `uvrange` (and do not pick any antenna named with `< 4` baselines as refant); warning `do not use this field as a calibrator` (grade X or `< 70%` antennas with 4 baselines) -> switch bandpass cal or stop; warning `configuration of this MS is unknown` -> check `ms_observation_info` `array_config` / proposal / SDM config and apply grade-X rule; `resolved_source == True` (`COMPLETE`) or `ms_setjy` warning `"is resolved on long baselines"` -> use CASA's built-in standard model (never pass a caller `model=` path), and if extended without a valid `uvrange` switch to an unresolved bandpass cal if available or note/stop if baselines exceed the safe UV limit in `ms_field_list`; `UNAVAILABLE` -> do not invent a `uvrange` (ask user, or hands-off pick another BP cal or stop) |
| `T.refant` | `n_antennas >= 3` (else escalate); disqualify any candidate with `flag_score` near 0 on `{BP_FIELD}` or named in `T.uvlimit` `< 4`-baseline list; note if top pick has `flag_score >> geo_score` (peripheral) or completeness `INFERRED` |
| `T.model` | `ms_verify_model({CAL_MS}, field={BP_FIELD})`: `note` says `pinned at MODEL=1 Jy default` AND `{BP_FIELD}` in `ms_setjy.skipped_fields` -> `skip_no_model=True`; `pinned at MODEL=1 Jy default` AND `{BP_FIELD}` NOT in `skipped_fields` -> hard stop. With `pol_scope == on` and `{ANGLE_CAL} != none`: `{ANGLE_CAL}` cross-hands present and non-zero (hard stop if zero/missing; under `do_split=False` + `{USER_SPW}`, ignore `unpolarized_spws` outside `{USER_SPW}`) |
| `T.rflag` | `{BP_MIN_EL} < 30` -> `timedevscale=7.0, freqdevscale=7.0`; otherwise `timedevscale=5.0, freqdevscale=5.0`; `timecutoff=4.0, freqcutoff=4.0` |
| `T.done` | `ms_workflow_status(ms_path, workdir)`: `missing_precal_steps == []` AND `next_recommended_step == 'delay_bandpass_gain'` |

---

## Placeholder reference

| Placeholder | Source tool / arg | What to extract |
|---|---|---|
| `{VIS}` | provided | full MS path |
| `{WORKDIR}` | provided | output directory |
| `{ONLINE_FLAG_FILE}` | arg `online_flags` | `.flagonline.txt` path, or `""` when `online_flags=none` |
| `{DO_SPLIT}` | arg (default `True`) | `False` only when asked not to split `{VIS}` |
| `{CAL_MS}` | P4 | `{WORKDIR}/calibrators.ms` if `do_split=True`, else `{VIS}` |
| `{CAL_FIELDS}` | inspect / `ms_set_intents` / `ms_field_list` | comma-separated calibrator field names |
| `{BP_FIELD}` | inspect / `ms_field_list` | bandpass calibrator field name |
| `{BP_MIN_EL}` | inspect / `ms_elevation_vs_time` | `fields_summary[].el_min_deg` for `{BP_FIELD}` |
| `{BP_CENTRE_GHZ}` | inspect / `ms_field_list` | `fields[].observing_frequency.centre_ghz` for `{BP_FIELD}` |
| `{USER_SPW}` | arg `spw` (default `""`) | explicit user SPW selection if given |
| `{USER_SPW_WHOLE}` | P4 | `{USER_SPW}` stripped to whole-SPW IDs/ranges only (no `:chan` suffix; `ms_apply_preflag` rejects channel slices) |
| `{PRIORCALS}` | `ms_verify_priorcals` | `priorcals_list` (list of valid priorcal table paths) |
| `{MANUAL_FLUX}` | arg `manual_flux` (optional) | explicit per-field flux dict for sources CASA cannot model, if provided |
| `{ANGLE_CAL}` | `ms_pol_cal_conditions` | `pol_angle_calibrator.field_name` (or `none`) |
| `{UVRANGE}` | `ms_field_list({CAL_MS})` | `uvrange` string from `{BP_FIELD}` warning, else `""` |
| `{REFANT}` | `ms_refant` | top valid candidate from `ms_refant({CAL_MS}, field={BP_FIELD})` |
| `{IBP_TARGET_FIELDS}` | P9 | `""` when `{CAL_MS}` has a separate `CALIBRATE_PHASE` field; otherwise `{BP_FIELD}` (or remaining `{CAL_FIELDS}`) so `check_spw_coverage` does not raise on single-calibrator `calibrators.ms` |

---

## Step 0 -- ASDM triage and ingestion

### 0a -- Read the ASDM before converting it

Run `ms_sdm_summary(sdm_path)` first when starting from raw ASDM data. It reads
the ASDM XML directly -- no casatools, no conversion -- and tells you what the
dataset is before you spend the import on it: telescope and array configuration,
band, per-SPW continuum-vs-line classification, HI-21cm coverage, correlation
products (whether cross-hands are present at all, which decides whether polcal
is even on the table), sources with their intents, scan balance between
calibrators and target, and maximum target elevation.

Use it to answer, before importing:
- Is this the dataset you think it is (right target, right band, right config)?
- Are the cross-hand products there? Without RL/LR there is no polarisation path.
- Is there a flux/bandpass calibrator in the scan list at all?
- Does the target ever rise high enough to be worth calibrating?

A wrong answer here costs one command; the same wrong answer after import costs
the import plus everything built on it.

### 0b -- Convert

Run `ms_import_asdm` next if starting from raw ASDM data.

**Always generate the script first (`execute=False`).** The script is short --
review it to confirm the output paths are correct before running.

Fixed parameters (not configurable):
- `ocorr_mode='co'` -- cross-correlations only; auto-correlations are dropped
- `savecmds=True` -- online flags written to `<ms_name>.flagonline.txt`
- `applyflags=False` -- flags are NOT applied during import; `ms_apply_preflag` owns flagging

After running `import_asdm.py`, call `ms_verify_import` to confirm:

| Check | Pass | Fail |
|-------|------|------|
| `ms_valid` | True | MS directory exists but no `table.info` -- import failed mid-run |
| `flag_file_exists` | True | `.flagonline.txt` absent -- re-run with `savecmds=True` |
| `flag_file_n_commands` | > 0 | Empty file -- no online flags recorded |
| `ready_for_preflag` | True | All three above must pass before proceeding |

Pass `online_flag_file` from the `ms_import_asdm` response directly to
`ms_apply_preflag` as its `online_flag_file` parameter.

**Mixed-SPW / setup-SPW continuum split (before precal):** After `ms_verify_import`,
inspect `ms_spectral_window_list(ms_path)`. If the observation contains VLA setup/pointing
SPWs (different band or 2-correlation `RR/LL` alongside 4-correlation science SPWs) or
narrow spectral-line windows mixed with continuum windows and the requested science is
continuum:
1. Split only the desired continuum SPWs into `<workdir>/continuum.ms` using
   `ms_casa_task(task='split', params={'vis': raw_ms, 'outputvis': '<workdir>/continuum.ms', 'spw': '<continuum_spw_list>', 'datacolumn': 'data'}, workdir=workdir, execute=False)` -> run.
2. **Online flags after SPW renumbering:** CASA `split` renumbers the surviving SPWs
   starting from `0`. Before passing the original `.flagonline.txt` to `ms_apply_preflag`
   on `continuum.ms`, check whether `.flagonline.txt` contains any `spw=` tokens: if none
   (typical VLA online flags select by `antenna` / `timerange`), reuse the file directly;
   if `spw=` tokens exist, remap or drop out-of-range SPW tokens before applying.

An MS that did not come from an ASDM (a tutorial or archive MS) has no
`.flagonline.txt`. Continue without online flags only when the user states
`online_flags=none`: pass `online_flag_file=""` to `ms_apply_preflag`. A
missing flag file without that statement is a failed import: STOP.

---

## Step 1 -- Online flags (P2)

`ms_apply_preflag` applies online flags as-is; never edit `.flagonline.txt`.
When `online_flags=<path>` is given, call `ms_verify_import(ms_path, online_flag_file)`
and check `T.import` (`ready_for_preflag == True` requires `ms_valid`,
`flag_file_exists`, and `flag_file_n_commands > 0`). Only skip verification
when `online_flags=none` was explicitly stated.

---

## Step 2 -- Pre-calibration flagging and calibrator split (P4)

`ms_apply_preflag` runs online, quack (`quack_interval_s=5.0`), shadow,
zero-clip, `tfcrop`, and polarization extension in one `flagdata(mode='list')`
pass (`preflag_cmds.txt` is the audit record). When `do_split=True` (default),
it splits `{CAL_FIELDS}` to `{WORKDIR}/calibrators.ms` (using `mstransform`
with `reindex=False` when `{USER_SPW_WHOLE}` is set, preserving original SPW
IDs; channel slices `:` are rejected). When `do_split=False`, pass
`cal_fields=""` and `spw=""` to flag `{VIS}` in place and run Steps 3--7 on
`{VIS}`.

---

## Step 3 -- Prior calibration tables (P5)

Run `ms_generate_priorcals({CAL_MS}, workdir, execute=False)` -> run, then
`ms_verify_priorcals({CAL_MS}, workdir)`. Evaluate `T.priorcals` on `tables[]`
and record `priorcals_list` as `{PRIORCALS}`:
- `gain_curves.gc`: required on all bands.
- `opacities.opac`: required at `{BP_CENTRE_GHZ} >= 18`; expected absent below.
- `requantizer.rq`: pass whenever valid; skipped when `SYSPOWER` has no rows (record the reported reason; do not infer data era or skip by date).
- `antpos.ap`: optional; note if written with rows.

---

## Step 4 -- Flux density and polarization models (P6--P7)

1. Decide `pol_scope` and `{ANGLE_CAL}` (`T.pol_scope`) BEFORE any `ms_setjy` call.
2. Call `ms_setjy({CAL_MS}, workdir, usescratch=True, exclude_fields=..., manual_flux={MANUAL_FLUX} (if given), execute=False)`
   without passing `standard` (resolved per field from observing frequency).
   - If `pol_scope == off` or `{ANGLE_CAL} == none`: if `flux_fields == []`, hard stop and report `skipped_no_standard` / `skipped_fields`.
   - If `pol_scope == on` and `{ANGLE_CAL} != none`: exclude `{ANGLE_CAL}` from `ms_setjy`. Run `setjy.py` only if `flux_fields` is non-empty (otherwise skip the empty script and let `ms_setjy_polcal` write `MODEL_DATA`).
3. Check `ms_setjy` response:
   - `"is resolved on long baselines"`: follow `T.uvlimit`.
   - 3C138 at K/Ka/Q (early 2025 flare) or 3C48 below 4 GHz (unstable PA, Stokes I only): note in summary.
   - `skipped_fields`: name not in flux catalogue (check spelling; if `{BP_FIELD}` is a non-flux quasar, P10 uses `skip_no_model=True`).
   - `skipped_no_standard`: source found, outside model frequency validity -- re-running will not fix it; another flux calibrator is needed.
   - `n_range_checked`: solar-system bodies have no coded frequency range (note lower confidence if flux scale looks unusual).
4. When `pol_scope == on` and `{ANGLE_CAL} != none`: call
   `ms_setjy_polcal({CAL_MS}, field={ANGLE_CAL}, workdir=workdir, spw={USER_SPW}, execute=False)`
   -> run, then `ms_verify_model({CAL_MS}, field={CAL_FIELDS}, polcal_fields={ANGLE_CAL})`
   before Step 6 (skill 09 Step 1 is then done; do not re-run it). A zero-pol
   leakage calibrator (3C84, 3C147 at low frequency) needs no model of its own.

---

## Step 5 -- Bandpass UV limits and reference antenna (P8)

1. Read `{BP_FIELD}`'s `resolved_source` and warnings from `ms_field_list({CAL_MS})`
   and apply `T.uvlimit` (call `ms_observation_info({CAL_MS})` only if the
   warning says configuration is unknown). If `{BP_FIELD}` is switched to
   another bandpass calibrator, refresh `{BP_CENTRE_GHZ}` and `{BP_MIN_EL}` via
   `ms_elevation_vs_time({CAL_MS}, workdir=workdir)`.
2. Call `ms_refant({CAL_MS}, field={BP_FIELD})` once and apply `T.refant`.
   Record the top 3 candidates. (Calibrate re-scores `ms_refant` across all
   calibrator fields before the full solve.)

---

## Step 6 -- Initial bandpass (P9)

Call `ms_initial_bandpass({CAL_MS}, bp_field={BP_FIELD}, applycal_field={BP_FIELD}, ref_ant={REFANT}, workdir=workdir, priorcals={PRIORCALS}, all_spw={USER_SPW}, uvrange={UVRANGE}, target_fields={IBP_TARGET_FIELDS}, execute=False)` -> run.
Always set `applycal_field={BP_FIELD}`. If `{CAL_MS}` has no separate
`CALIBRATE_PHASE` field (single-calibrator `calibrators.ms`), pass
`target_fields={BP_FIELD}` (or remaining `{CAL_FIELDS}`) so `check_spw_coverage`
succeeds.

After running, call `ms_verify_caltables({CAL_MS}, init_gain_table={WORKDIR}/init_gain.g, bp_table={WORKDIR}/BP0.b)`.
If `initial_bandpass.py` exited non-zero OR `caltables_valid == False`: verify
`{BP_FIELD}` against `ms_field_list` intents and verify `{PRIORCALS}`, then
regenerate and re-run `initial_bandpass.py` ONCE with the rank-2 refant
(explicit exception to the general non-zero `rc` stop rule). If it still fails,
hard stop.

---

## Step 7 -- Model check and initial residual rflag (P10)

1. Call `ms_verify_model({CAL_MS}, field={BP_FIELD})` and check `T.model`.
2. Real model -> call `ms_apply_initial_rflag({CAL_MS}, workdir, field={BP_FIELD}, timedevscale=..., freqdevscale=..., execute=False)` using `T.rflag` (`7.0/7.0` if `{BP_MIN_EL} < 30`, else `5.0/5.0`) -> run.
3. `note` says `pinned at MODEL=1 Jy default` AND `{BP_FIELD}` is in `ms_setjy.skipped_fields` -> call `ms_apply_initial_rflag({CAL_MS}, workdir, field={BP_FIELD}, skip_no_model=True)` (flags nothing; records `mode: skipped_no_model`).
4. `note` says `pinned at MODEL=1 Jy default` AND `{BP_FIELD}` is NOT in `skipped_fields` -> hard stop.
5. Never run residual rflag on a distinct `angle_cal`, phase calibrator, or target field here.

---

## Next stage

Only after `ms_workflow_status(ms_path, workdir)` confirms `T.done`
(`missing_precal_steps == []` and `next_recommended_step == 'delay_bandpass_gain'`),
Read `07-calibration-execution.md` before running any final delay, bandpass, or
gain solves.

---

## Why (background, no rules)

- **Why `usescratch=True`:** `ms_verify_model` reads the physical `MODEL_DATA`
  column, and `usescratch` cannot be mixed within one MS with `ms_setjy_polcal`
  (which always uses `True`).
- **Why set the polarization model in precal:** `angle_cal` is often also the
  flux and bandpass calibrator. Setting its full Stokes model up front avoids
  carrying a 1 Jy default through initial bandpass, residual rflag, gain solve,
  and fluxscale.
- **Why strict `applycal_field={BP_FIELD}` and `field={BP_FIELD}`:** only
  `{BP_FIELD}` has calibrated `CORRECTED_DATA` in precal. Applying
  `calflagstrict` to other fields flags them for lacking a solution; running
  residual rflag on uncalibrated fields (`angle_cal`, phase cal, target) flags
  most of their data because `CORRECTED - MODEL` is gain/bandpass error or the
  1 Jy default rather than RFI.
- **Why low-elevation `7.0/7.0` thresholds:** higher system temperature below
  30 deg inflates residual scatter and causes false-positive flags at `5.0/5.0`.
- **Why `quack_interval_s=5.0`:** the first integrations of a VLA scan read
  4 to 17 % low.
- **Why calibrate re-scores refant:** an antenna clean on `{BP_FIELD}` can be
  heavily flagged on the phase calibrator; precal only solves on `{BP_FIELD}`.
