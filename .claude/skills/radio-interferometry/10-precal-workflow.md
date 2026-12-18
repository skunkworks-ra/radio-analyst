# 10 -- Pre-Calibration Workflow

## Purpose

Take an imported Measurement Set through pre-calibration to a flagged
calibrator MS with prior calibration tables, flux/polarization models, initial
bandpass, and initial residual RFI flagging ready for full calibration
(skill 07). "Precal algorithm" decides every branch in flat order.
"Thresholds" holds every numeric limit once. Steps 1--7 are short tool recipes.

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
     - online_flags=none -> skip verify; {ONLINE_FLAG_FILE} = "".
     - online_flags omitted -> stop and ask.

P3.  Intents:
     - "set_intents" not in stages_completed AND
       (intents_populated == False or intents_present == no) ->
       ms_set_intents(ms_path, workdir, execute=True) once (no preview);
       replace {CAL_FIELDS} with CALIBRATE_* fields from field_intent_map.
     - "set_intents" in stages_completed (retry) -> skip ms_set_intents;
       refresh {CAL_FIELDS} from ms_field_list(ms_path).

P4.  Preflag, split, and dead-antenna check (Step 2):
     P4a. ms_apply_preflag(ms_path, workdir,
          cal_fields={CAL_FIELDS} (or "" if do_split=False),
          online_flag_file={ONLINE_FLAG_FILE},
          spw={USER_SPW_WHOLE} (or "" if do_split=False),
          do_split={DO_SPLIT}, execute=False) -> run.
          Set {CAL_MS} = {WORKDIR}/calibrators.ms if do_split=True, else {VIS}.
     P4b. Call ms_antenna_amp_stats({CAL_MS}, field=<cal>,
          spw={USER_SPW_WHOLE}, datacolumn='DATA') once per distinct
          calibrator <cal> in {CAL_FIELDS} (do NOT pool calibrators of
          different flux densities).
          Collect dead = antennas matching T.dead_ant:
          1. On <best_cal> (the highest-array_median_amp calibrator where
             the antenna has n_unflagged_samples > 0), ratio_to_array_median
             != null AND ratio_to_array_median <= 0.05 AND near_zero_fraction
             != null AND near_zero_fraction >= 0.95; AND
          2. No other calibrator where the antenna has n_unflagged_samples > 0
             shows it healthy (ratio_to_array_median >= 0.50 AND
             amp_median > 2 * amp_median(<best_cal>)).
          - len(dead) > 3 -> hard stop and report (do not flag).
          - 1 <= len(dead) <= 3 -> for each antenna in dead, call
            ms_flag_data(ms_path=<each>, workdir={WORKDIR}, antenna=<name>,
            reason="<name> dead unflagged antenna (T.dead_ant in precal P4b)",
            execute=True) on {VIS} and {CAL_MS} (one call if {CAL_MS} == {VIS}).

P5.  Priorcals (Step 3):
     ms_generate_priorcals({CAL_MS}, workdir, execute=False) -> run;
     ms_verify_priorcals({CAL_MS}, workdir).
     Check T.priorcals -> fail: hard stop.
     Record {PRIORCALS} = priorcals_list.

P6.  Polarization scope:
     P6a. pol_scope: off in args -> pol_scope = off, {ANGLE_CAL} = none.
          Go to P7.
     P6b. ms_correlator_config({CAL_MS}) and ms_pol_cal_conditions({CAL_MS}).
          full_stokes == False -> pol_scope = off ("not full_stokes"),
          {ANGLE_CAL} = none. Go to P7.
     P6c. Set {ANGLE_CAL} (then continue to P6d):
          polarization_basis == 'circular' AND pol_angle_calibrator.available
          == True AND pol_angle_calibrator.pol_angle_deg != null (not
          UNAVAILABLE in field_flags) -> {ANGLE_CAL} =
          pol_angle_calibrator.field_name; else {ANGLE_CAL} = none (on linear
          feeds, CASA Xf is circular-basis only; linear EVPA requires
          Xfparang+QU / PosAng).
     P6d. Check D-term and Kcross viability on calibrators (name in
          {CAL_FIELDS}, T.pol_scope limits; requires at least one calibrator
          with effective_role_at_band != 'leakage_zero_pol' so KCROSS has a
          polarized source; first D-term match sets pol_scope = on):
          1. Zero-pol leakage cal (circular or linear): candidate with
             effective_role_at_band == 'leakage_zero_pol' AND n_scans >= 1 ->
             pol_scope = on.
          2. Polarized / unknown-pol Df+QU cal (circular feeds only --
             polarization_basis == 'circular'; CASA Df+QU is circular-basis
             only): candidate with n_scans >= 3 AND pa_spread_deg >= 10.0 ->
             pol_scope = on (note marginal coverage if pa_spread_deg < 30.0).
          3. None matched (or no non-zero-pol calibrator for KCROSS) ->
             pol_scope = off (quote failing tool values; on linear feeds
             without a zero-pol leakage cal note Xfparang+QU / PosAng is
             required), {ANGLE_CAL} = none.

P7.  Flux and polarization models (Step 4):
     - pol_scope == off OR {ANGLE_CAL} == none ->
       ms_setjy({CAL_MS}, workdir, usescratch=True,
       manual_flux={MANUAL_FLUX} (if given), execute=False).
       flux_fields == [] -> hard stop (report skipped_no_standard /
       skipped_fields). Else -> run.
     - pol_scope == on AND {ANGLE_CAL} != none ->
       ms_setjy({CAL_MS}, workdir, usescratch=True,
       exclude_fields={ANGLE_CAL}, manual_flux={MANUAL_FLUX} (if given),
       execute=False) -> run ONLY if flux_fields is non-empty;
       ms_setjy_polcal({CAL_MS}, field={ANGLE_CAL}, workdir=workdir,
       spw={USER_SPW}, execute=False) -> run;
       ms_verify_model({CAL_MS}, field={CAL_FIELDS},
       polcal_fields={ANGLE_CAL}) -> cross-hands missing/zero on
       {ANGLE_CAL} (for do_split=False + {USER_SPW}, check SPWs inside
       {USER_SPW} only): hard stop.
     Note ms_setjy warnings (3C138 K/Ka/Q flare, 3C48 < 4 GHz,
     n_range_checked == 0 solar-system models, skipped_no_standard).

P8.  UV limits and refant (Step 5):
     P8a. Default {UVRANGE} = "", {UV_EXCLUDED_ANTS} = [].
          ms_field_list({CAL_MS}) -> inspect {BP_FIELD} resolved_source
          and warnings (ordered):
          1. warning "configuration of this MS is unknown" -> check
             ms_observation_info({CAL_MS}) array_config (or proposal/SDM
             config); if grade X in that config -> apply P8a.2; else
             continue to P8a.2--P8a.5.
          2. warning "do not use this field as a calibrator" -> switch
             {BP_FIELD} to another bandpass cal, refresh {BP_CENTRE_GHZ}
             and {BP_MIN_EL} via ms_elevation_vs_time({CAL_MS},
             workdir=workdir), and re-run P8a on the new {BP_FIELD}; or
             stop if none available.
          3. resolved_source == null (UNAVAILABLE in field_flags) -> do
             not invent a uvrange; interactive: ask user; hands-off:
             apply P8a.2.
          4. warning "pass uvrange='...'" -> set {UVRANGE} to that
             string; record any antennas named with < 4 baselines as
             {UV_EXCLUDED_ANTS}.
          5. resolved_source == True (COMPLETE) or ms_setjy warning
             "is resolved on long baselines" with no valid uvrange ->
             use CASA's built-in standard model (never pass model=);
             switch {BP_FIELD} (and refresh/re-run P8a as in P8a.2) if
             an unresolved cal exists, else note or stop if baselines
             exceed safe UV limit.
     P8b. ms_refant({CAL_MS}, field={BP_FIELD}) -> check T.refant
          (exclude flag_score ~ 0 and {UV_EXCLUDED_ANTS}); record top 3.

P9.  Initial bandpass (Step 6):
     ms_initial_bandpass({CAL_MS}, bp_field={BP_FIELD},
     applycal_field={BP_FIELD}, ref_ant={REFANT}, workdir=workdir,
     priorcals={PRIORCALS}, all_spw={USER_SPW}, uvrange={UVRANGE},
     target_fields={IBP_TARGET_FIELDS}, execute=False) -> run.
     Verify with ms_verify_caltables({CAL_MS},
     init_gain_table={WORKDIR}/init_gain.g, bp_table={WORKDIR}/BP0.b).
     Non-zero rc OR caltables_valid == False -> verify {BP_FIELD} and
     {PRIORCALS}, regenerate and retry ONCE with rank-2 refant (explicit
     exception to the non-zero rc stop rule); still failing -> hard stop.

P10. Model check and initial residual rflag (Step 7):
     ms_verify_model({CAL_MS}, field={BP_FIELD}). Check T.model:
     - Real model -> ms_apply_initial_rflag({CAL_MS}, workdir,
       field={BP_FIELD}, timedevscale/freqdevscale per T.rflag,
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

| Name | Limit |
|---|---|
| `T.import` | `ms_verify_import`: `ready_for_preflag == True` (`ms_valid`, `flag_file_exists`, `flag_file_n_commands > 0`) |
| `T.dead_ant` | Per-calibrator `ms_antenna_amp_stats({CAL_MS}, field=<cal>, spw={USER_SPW_WHOLE}, datacolumn='DATA')`: dead when on `<best_cal>` (highest-`array_median_amp` cal with `n_unflagged_samples > 0`) `ratio_to_array_median <= 0.05` and `near_zero_fraction >= 0.95`, and no other cal with `n_unflagged_samples > 0` has `ratio_to_array_median >= 0.50` and `amp_median > 2 * amp_median(<best_cal>)` (`1..3` flag across all fields on `{VIS}` and `{CAL_MS}`, one call if equal; `> 3` hard stop) |
| `T.priorcals` | `tables[]`: `gain_curves.gc` `valid == True` (all bands); `opacities.opac` `valid == True` when `{BP_CENTRE_GHZ} >= 18` (optional below 18 GHz); `requantizer.rq` pass when valid (skipped if no `SYSPOWER`); `antpos.ap` optional |
| `T.pol_scope` | `full_stokes == True`; `>= 1` calibrator in `{CAL_FIELDS}` with `effective_role_at_band != 'leakage_zero_pol'` (for `KCROSS`); plus D-term calibrator in `{CAL_FIELDS}`: `leakage_zero_pol` `>= 1` scan (`Df`, circular or linear), OR (`polarization_basis == 'circular'` AND any calibrator `>= 3` scans and `pa_spread_deg >= 10.0`, `Df+QU`, marginal caveat `< 30.0`); `Xf` (`{ANGLE_CAL} != none`) requires `polarization_basis == 'circular'` |
| `T.refant` | `n_antennas >= 3` (else escalate); exclude `flag_score` near 0 and `{UV_EXCLUDED_ANTS}`; note `flag_score >> geo_score` (peripheral) or `INFERRED` |
| `T.model` | `{BP_FIELD}`: `pinned at MODEL=1 Jy default` allowed only if in `ms_setjy.skipped_fields` (`skip_no_model=True`); `{ANGLE_CAL}` (`pol_scope == on`): cross-hands non-zero |
| `T.rflag` | `{BP_MIN_EL} < 30` -> `timedevscale=7.0, freqdevscale=7.0`; else `5.0, 5.0`; `timecutoff=4.0, freqcutoff=4.0` |
| `T.done` | `missing_precal_steps == []` AND `next_recommended_step == 'delay_bandpass_gain'` |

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
| `{USER_SPW_WHOLE}` | P4 | `{USER_SPW}` stripped to whole-SPW IDs/ranges only (no `:chan` suffix) |
| `{PRIORCALS}` | `ms_verify_priorcals` | `priorcals_list` |
| `{MANUAL_FLUX}` | arg `manual_flux` (optional) | per-field flux dict for sources CASA cannot model |
| `{ANGLE_CAL}` | P6c (`ms_pol_cal_conditions`) | `pol_angle_calibrator.field_name` (or `none`) |
| `{UVRANGE}` | P8a.4 (`ms_field_list`) | `uvrange` string from `{BP_FIELD}` warning, else `""` |
| `{UV_EXCLUDED_ANTS}` | P8a.4 (`ms_field_list`) | antennas named with `< 4` baselines inside `{UVRANGE}` |
| `{REFANT}` | P8b (`ms_refant`) | top valid candidate on `{BP_FIELD}` |
| `{IBP_TARGET_FIELDS}` | P9 | `""` when `{CAL_MS}` has a separate `CALIBRATE_PHASE` field; else `{BP_FIELD}` (or remaining `{CAL_FIELDS}`) |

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

Never edit `.flagonline.txt`. Pass `online_flag_file` straight to
`ms_apply_preflag` (or `""` when `online_flags=none`).

---

## Step 2 -- Preflag, calibrator split, and dead-antenna flagging (P4)

```
ms_apply_preflag(
    ms_path          = {VIS},
    workdir          = {WORKDIR},
    cal_fields       = {CAL_FIELDS},        # "" when do_split=False
    online_flag_file = {ONLINE_FLAG_FILE},
    spw              = {USER_SPW_WHOLE},    # "" when do_split=False; whole SPW IDs only
    quack_interval_s = 5.0,
    do_split         = {DO_SPLIT},
    execute          = False,
)  # -> run
# One call per distinct calibrator <cal> in {CAL_FIELDS} (never pool fields):
ms_antenna_amp_stats(
    ms_path    = {CAL_MS},
    field      = <cal>,
    spw        = {USER_SPW_WHOLE},
    datacolumn = 'DATA',
)
# If 1..3 antennas match T.dead_ant, flag each on {VIS} and {CAL_MS} (all fields; one call if {CAL_MS} == {VIS}):
ms_flag_data(
    ms_path = <{VIS} and {CAL_MS}>,
    workdir = {WORKDIR},
    antenna = <dead antenna name>,
    reason  = '<name> dead unflagged antenna (T.dead_ant in precal P4b)',
    execute = True,
)
```
Applies online, quack, shadow, zero-clip, `tfcrop`, and polarization extension
in one `flagdata(mode='list')` pass (`preflag_cmds.txt` is the audit record),
then flags unflagged dead noise-floor antennas that `clipzeros=True` misses.
With `do_split=True` and non-empty `{USER_SPW_WHOLE}`, `mstransform(reindex=False)`
preserves original SPW IDs (channel slices `:` are rejected).

---

## Step 3 -- Prior calibration tables (P5)

```
ms_generate_priorcals(ms_path={CAL_MS}, workdir={WORKDIR}, execute=False)  # -> run
ms_verify_priorcals(ms_path={CAL_MS}, workdir={WORKDIR})
```
Record `priorcals_list` as `{PRIORCALS}`. Do not infer data era or skip
`requantizer.rq` by date; record the tool's skip reason if `SYSPOWER` is absent.

---

## Step 4 -- Flux and polarization models (P6--P7)

```
ms_setjy(
    ms_path        = {CAL_MS},
    workdir        = {WORKDIR},
    usescratch     = True,
    exclude_fields = {ANGLE_CAL},   # "" unless pol_scope == on and {ANGLE_CAL} != none
    manual_flux    = {MANUAL_FLUX}, # omit unless given in args
    execute        = False,
)
```
Never pass `standard` (resolved per field from observing frequency). When
`pol_scope == on` and `{ANGLE_CAL} != none`, also run:
```
ms_setjy_polcal(ms_path={CAL_MS}, field={ANGLE_CAL}, workdir={WORKDIR}, spw={USER_SPW}, execute=False)  # -> run
ms_verify_model(ms_path={CAL_MS}, field={CAL_FIELDS}, polcal_fields={ANGLE_CAL})
```
Skill 09 Step 1 is then done; do not re-run it. Zero-pol leakage calibrators
(3C84, 3C147 at low frequency) need no model of their own.

---

## Step 5 -- UV limits and reference antenna (P8)

```
ms_field_list(ms_path={CAL_MS})
ms_refant(ms_path={CAL_MS}, field={BP_FIELD})
```
Apply P8a--P8b. Call `ms_observation_info({CAL_MS})` only if P8a.1 triggers.
Calibrate (skill 07) re-scores `ms_refant` across all calibrator fields later.

---

## Step 6 -- Initial bandpass (P9)

```
ms_initial_bandpass(
    ms_path        = {CAL_MS},
    bp_field       = {BP_FIELD},
    applycal_field = {BP_FIELD},          # required; strictly {BP_FIELD}
    ref_ant        = {REFANT},
    workdir        = {WORKDIR},
    priorcals      = {PRIORCALS},
    all_spw        = {USER_SPW},
    uvrange        = {UVRANGE},
    target_fields  = {IBP_TARGET_FIELDS}, # "" unless no separate CALIBRATE_PHASE field
    execute        = False,
)  # -> run
ms_verify_caltables(ms_path={CAL_MS}, init_gain_table='{WORKDIR}/init_gain.g', bp_table='{WORKDIR}/BP0.b')
```

---

## Step 7 -- Model check and initial residual rflag (P10)

```
ms_verify_model(ms_path={CAL_MS}, field={BP_FIELD})
ms_apply_initial_rflag(
    ms_path       = {CAL_MS},
    workdir       = {WORKDIR},
    field         = {BP_FIELD},
    timedevscale  = 7.0 if {BP_MIN_EL} < 30 else 5.0,
    freqdevscale  = 7.0 if {BP_MIN_EL} < 30 else 5.0,
    skip_no_model = False,   # True (writes no script; skip run-step.sh) when P10 non-flux branch holds
    execute       = False,
)  # -> run (skip run when skip_no_model=True)
```
Finish with P11 (`ms_workflow_status(ms_path, workdir)`).

---

## Next stage

Only after P11 confirms `T.done`, Read `07-calibration-execution.md`.

---

## Why (background, no rules)

- **Why `usescratch=True`:** `ms_verify_model` reads physical `MODEL_DATA`, and
  `usescratch` cannot be mixed within one MS with `ms_setjy_polcal` (always `True`).
- **Why set the polarization model in precal:** `angle_cal` is often also the
  flux and bandpass calibrator; setting its full Stokes model up front avoids
  carrying a 1 Jy default through initial bandpass, residual rflag, gain solve,
  and fluxscale.
- **Why strict `applycal_field={BP_FIELD}` and `field={BP_FIELD}`:** only
  `{BP_FIELD}` has calibrated `CORRECTED_DATA` in precal. Applying
  `calflagstrict` to other fields flags them; running residual rflag on
  uncalibrated fields flags most of their data because `CORRECTED - MODEL` is
  gain/bandpass error or the 1 Jy default rather than RFI.
- **Why low-elevation `7.0/7.0` thresholds:** higher system temperature below
  30 deg inflates residual scatter and causes false positives at `5.0/5.0`.
- **Why `quack_interval_s=5.0`:** the first integrations of a VLA scan read
  4 to 17 % low.
- **Why calibrate re-scores refant:** an antenna clean on `{BP_FIELD}` can be
  heavily flagged on the phase calibrator; precal only solves on `{BP_FIELD}`.
