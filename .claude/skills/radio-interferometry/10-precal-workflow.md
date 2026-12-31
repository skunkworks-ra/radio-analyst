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
     Set {USER_SPW_WHOLE} = explicit spw: arg stripped of any :chan suffix
     (whole-SPW IDs/ranges only, or "" if omitted; never cleared on
     do_split=False).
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
          spw={USER_SPW_WHOLE},
          do_split={DO_SPLIT}, execute=False) -> run.
          Set {CAL_MS} = {WORKDIR}/calibrators.ms if do_split=True, else {VIS}.
     P4b. Call ms_field_list({CAL_MS}) (reused in P8a) to read per-cal
          resolved_source and uvrange warnings, then call
          ms_antenna_amp_stats({CAL_MS}, field=<cal>, spw={USER_SPW_WHOLE},
          datacolumn='DATA') once per distinct calibrator <cal> in
          {CAL_FIELDS} (do NOT pool calibrators of different flux densities).
          Collect dead = antennas matching T.dead_ant (never flag antennas
          named in a resolved calibrator's uvrange warning via P4b):
          1. On <best_cal> -- the highest-array_median_amp calibrator where
             the antenna has n_unflagged_samples > 0, preferring unresolved
             calibrators (resolved_source != True and no uvrange warning)
             and falling back to all calibrators only if all are resolved --
             ratio_to_array_median != null AND ratio_to_array_median <= 0.05
             AND near_zero_fraction != null AND near_zero_fraction >= 0.95;
             AND
          2. No other calibrator where the antenna has n_unflagged_samples
             > 0 shows it healthy (ratio_to_array_median >= 0.50 AND
             near_zero_fraction < 0.50).
          - len(dead) > max(3, int(0.15 * n_antennas)) -> hard stop and
            report (do not flag).
          - 1 <= len(dead) <= max(3, int(0.15 * n_antennas)) -> for each
            antenna in dead, call
            ms_flag_data(ms_path=<each>, workdir={WORKDIR}, antenna=<name>,
            spw={USER_SPW_WHOLE}, reason="<name> dead unflagged antenna
            (T.dead_ant in precal P4b)", execute=True) on {VIS} and {CAL_MS}
            (one call if {CAL_MS} == {VIS}).

P5.  Priorcals (Step 3):
     ms_generate_priorcals({CAL_MS}, workdir, execute=False) -> run;
     ms_verify_priorcals({CAL_MS}, workdir).
     Check T.priorcals -> fail: hard stop.
     Record {PRIORCALS} = priorcals_list.

P6.  Polarization feasibility gate:
     P6a. Explicit Stokes I override (pol_scope: off or stokes=I in args) ->
          pol_scope = off ("user requested Stokes I only"), {ANGLE_CAL} = none.
          Go to P7.
     P6b. ms_correlator_config({CAL_MS}), ms_spectral_window_list({CAL_MS}),
          and ms_pol_cal_conditions({CAL_MS}, spw={USER_SPW_WHOLE}).
          - full_stokes == False OR no active (has_data != False) in-scope
            ({USER_SPW_WHOLE} if given, else all science SPWs) 4-correlation
            SPW in ms_spectral_window_list -> pol_scope = off ("no in-scope
            full_stokes SPWs"), {ANGLE_CAL} = none. Go to P7.
          - polarization_basis != 'circular' -> pol_scope = off
            ("non-circular feeds; linear-feed polcal not yet supported"),
            {ANGLE_CAL} = none. Go to P7.
     P6c. EVPA angle + KCROSS calibrator (REQUIRED for feasibility):
          Require pol_angle_calibrator.available == True AND
          pol_angle_calibrator.category == 'A' AND
          pol_angle_calibrator.pol_angle_deg != null (not UNAVAILABLE in
          field_flags) AND pol_angle_calibrator.field_name in {CAL_FIELDS}.
          - Fails -> pol_scope = off ("no valid Category A EVPA angle
            calibrator at observing band"), {ANGLE_CAL} = none. Go to P7.
          - Passes -> {ANGLE_CAL} = pol_angle_calibrator.field_name; continue
            to P6d.
     P6d. Leakage D-term calibrator (REQUIRED for feasibility; check
          leakage_cal_candidates with name in {CAL_FIELDS}, T.pol_scope;
          pa_spread_deg is spin-2 mod-180 deg = 0.5 * circular_span(2 * PA)
          in [0, 180) deg, max 90 deg for 2 scans; equatorial mounts return
          0.0 deg or UNAVAILABLE and fail Df+QU; surface any mount warnings
          or PARTIAL/INFERRED field_flags['leakage_calibrator.pa_spread_deg']
          as caveats):
          1. Zero-pol leakage cal: candidate with effective_role_at_band ==
             'leakage_zero_pol' AND n_scans >= 1 -> pol_scope = on (Df).
          2. Polarized / unknown-pol Df+QU cal (circular feeds): candidate
             with n_scans >= 3 AND pa_spread_deg >= 30.0 -> pol_scope = on
             (Df+QU; note percent-level caveat if pa_spread_deg < 60.0).
          3. None matched -> pol_scope = off (quote best candidate
             pa_spread_deg / n_scans, any equatorial-mount warning, and
             absence of a zero-pol leakage cal), {ANGLE_CAL} = none.

P7.  Flux and polarization models (Step 4):
     Ordering is NON-COMMUTATIVE: MODEL_DATA is last-writer-wins per
     (field, spw) -- NEVER run ms_setjy and ms_setjy_polcal in parallel,
     and NEVER run plain ms_setjy after ms_setjy_polcal on {ANGLE_CAL}
     (it silently wipes the polarized model).
     - pol_scope == off ->
       ms_setjy({CAL_MS}, workdir, spw={USER_SPW_WHOLE}, usescratch=True,
       manual_flux={MANUAL_FLUX} (if given), execute=False).
       flux_fields == [] -> hard stop (report skipped_no_standard /
       skipped_fields). Else -> run.
     - pol_scope == on (implies {ANGLE_CAL} != none) ->
       Check P6b ms_spectral_window_list({CAL_MS}) active in-scope SPWs: set
       exclude_fields={ANGLE_CAL} if ALL active in-scope SPWs are 4-corr, else
       exclude_fields="" (mixed 2-corr + 4-corr: do NOT exclude {ANGLE_CAL} so
       2-corr SPWs receive Stokes-I MODEL_DATA first).
       ms_setjy({CAL_MS}, workdir, spw={USER_SPW_WHOLE}, usescratch=True,
       exclude_fields=<above>, manual_flux={MANUAL_FLUX} (if given),
       execute=False):
       * Mixed 2-corr + 4-corr (exclude_fields="") and flux_fields == [] ->
         hard stop (report skipped_no_standard / skipped_fields; 2-corr SPWs
         would lack a Stokes-I model).
       * Else run ONLY if flux_fields is non-empty (skip on flux_fields == []
         only when exclude_fields={ANGLE_CAL} on all-4-corr SPWs).
       THEN sequentially ms_setjy_polcal({CAL_MS}, field={ANGLE_CAL},
       workdir=workdir, spw={USER_SPW_WHOLE}, execute=False) -> run
       (overwrites ONLY 4-corr SPWs with the polarized model; never in
       parallel, never plain ms_setjy after ms_setjy_polcal);
       ms_verify_model({CAL_MS}, field={CAL_FIELDS}, spw={USER_SPW_WHOLE},
       polcal_fields={ANGLE_CAL}) -> cross-hands missing/zero on
       {ANGLE_CAL}: hard stop.
     Report ms_setjy diagnostics:
     - skipped_fields = not a catalogued flux cal (check spelling);
       skipped_no_standard = catalogued flux cal observed outside its model
       validity range (re-running will not fix it; pick another flux cal or
       pass manual_flux).
     - n_range_checked == 0 on constant-brightness-temperature solar-system
       bodies is expected (CASA codes no frequency bounds; flux scale is
       unverified at the band).
     - Note source advisories (3C138 K/Ka/Q flare; 3C48 < 4 GHz variability
       advisory, with EVPA UNAVAILABLE below 2.565 GHz in pol_calibrators.py).

P8.  UV limits and refant (Step 5):
     P8a. Default {UVRANGE} = "", {UV_EXCLUDED_ANTS} = [].
          Initialize tried_bp_fields = {{BP_FIELD}}.
          Reuse ms_field_list({CAL_MS}) from P4b (call it here only if P4b
          was skipped on resume) -> inspect {BP_FIELD} resolved_source and
          warnings (ordered):
          1. warning "configuration of this MS is unknown" -> check
             ms_observation_info({CAL_MS}) array_config (or proposal/SDM
             config); if grade X in that config -> apply P8a.2; else
             continue to P8a.2--P8a.5.
          2. warning "do not use this field as a calibrator" -> pick an
             untried candidate from {CAL_FIELDS} - tried_bp_fields
             (preferring another bandpass/flux cal); if none remains ->
             hard stop and report. Else set {BP_FIELD} to that candidate,
             add it to tried_bp_fields, refresh {BP_CENTRE_GHZ} and
             {BP_MIN_EL} via ms_elevation_vs_time({CAL_MS},
             workdir=workdir), and re-run P8a on the new {BP_FIELD}.
          3. resolved_source == null (UNAVAILABLE in field_flags) -> do
             not invent a uvrange; if mode == 'interactive' (explicit
             mode: interactive or interactive session): ask user; else
             (mode: batch or unattended/orchestrated default): apply P8a.2.
          4. warning "pass uvrange='...'" -> set {UVRANGE} to that
             string; record any antennas named with < 4 baselines as
             {UV_EXCLUDED_ANTS}.
          5. resolved_source == True (COMPLETE) or ms_setjy warning
             "is resolved on long baselines" with no valid uvrange ->
             ms_setjy writes a point-source flux model only (no component
             model); switch {BP_FIELD} to an untried unresolved cal via
             P8a.2 if one exists; else if max baseline exceeds the source's
             safe UV limit (05-calibrator-science.md) -> hard stop and
             report (needs component model or explicit uvrange); else note
             and proceed.
     P8b. ms_refant({CAL_MS}, field={BP_FIELD}, spw={USER_SPW_WHOLE}) -> check T.refant
          (exclude flag_score ~ 0 and {UV_EXCLUDED_ANTS}; flag_score null =
          not measured, never dead: rank on geo_score and note the tool
          warning); record top 3.

P9.  Initial bandpass (Step 6):
     ms_initial_bandpass({CAL_MS}, bp_field={BP_FIELD},
     applycal_field={BP_FIELD}, ref_ant={REFANT}, workdir=workdir,
     priorcals={PRIORCALS}, all_spw={USER_SPW_WHOLE}, uvrange={UVRANGE},
     target_fields={IBP_TARGET_FIELDS}, execute=False) -> run.
     Verify with ms_verify_caltables({CAL_MS},
     init_gain_table={WORKDIR}/init_gain.g, bp_table={WORKDIR}/BP0.b).
     Non-zero rc OR caltables_valid == False -> verify {BP_FIELD} and
     {PRIORCALS}, regenerate and retry ONCE with rank-2 refant (explicit
     exception to the non-zero rc stop rule); still failing -> hard stop.

P10. Model check and initial residual rflag (Step 7):
     ms_verify_model({CAL_MS}, field={BP_FIELD}, spw={USER_SPW_WHOLE}). Check T.model:
     - Real model -> ms_apply_initial_rflag({CAL_MS}, workdir,
       field={BP_FIELD}, spw={USER_SPW_WHOLE}, timedevscale/freqdevscale
       per T.rflag, execute=False) -> run.
     - 1 Jy default AND {BP_FIELD} in ms_setjy skipped_fields ->
       ms_apply_initial_rflag({CAL_MS}, workdir, field={BP_FIELD},
       spw={USER_SPW_WHOLE}, skip_no_model=True).
     - 1 Jy default AND {BP_FIELD} NOT in skipped_fields -> hard stop.

P11. Completion gate: ms_workflow_status(ms_path, workdir).
     Check T.done -> fail: hard stop.
     Done: report per-step outcomes, warnings, workdir, pol_scope,
     angle_cal.
```

Side rules:
- Pre-calibration is NOT complete after `ms_setjy` (P7). P8--P11 are mandatory.
- Never run `ms_initial_bandpass` or `ms_apply_initial_rflag` on a distinct
  `angle_cal` (`angle_cal != bp_field`), on a phase calibrator, or on target
  fields (`applycal_field` and `field` are strictly `{BP_FIELD}`): `angle_cal`
  has uncalibrated `CORRECTED_DATA` in precal, so `ms_apply_initial_rflag`
  would flag `~90%` of it on gain/BP error rather than RFI, and an independent
  per-channel `ms_initial_bandpass(bp_field=angle_cal)` risks wiping out faint
  or high-frequency pol cals.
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
| `T.dead_ant` | Per-calibrator `ms_antenna_amp_stats({CAL_MS}, field=<cal>, spw={USER_SPW_WHOLE}, datacolumn='DATA')` (after `ms_field_list({CAL_MS})`): dead when on `<best_cal>` (highest-`array_median_amp` cal with `n_unflagged_samples > 0`, preferring unresolved cals without `resolved_source == True` or `uvrange` warning) `ratio_to_array_median <= 0.05` and `near_zero_fraction >= 0.95`, and no other cal with `n_unflagged_samples > 0` has `ratio_to_array_median >= 0.50` and `near_zero_fraction < 0.50` (never flag `uvrange`-excluded antennas via `P4b`; `1..max(3, int(0.15 * n_antennas))` flag across all fields with `spw={USER_SPW_WHOLE}` on `{VIS}` and `{CAL_MS}`, one call if equal; more -> hard stop) |
| `T.priorcals` | `tables[]`: `gain_curves.gc` `valid == True` when `telescope == 'VLA'` (all bands; `skipped` allowed on MeerKAT / uGMRT where `priorcals_list == []` is valid; on ALMA, `ms_generate_priorcals` omits `gencal(caltype='tsys')` / WVR tables, so `priorcals_list == []` is valid only if `Tsys`/WVR calibration was already applied or `SYSCAL` is absent -- otherwise escalate); `opacities.opac` `valid == True` when `telescope == 'VLA'` and `{BP_CENTRE_GHZ} >= 18` (optional below 18 GHz); `requantizer.rq` pass when valid (skipped if no `SYSPOWER`); `antpos.ap` optional |
| `T.pol_scope` | Feasible (`pol_scope = on`) iff ALL hold (unless overridden by `pol_scope: off` / `stokes=I`): `full_stokes == True` and `>= 1` active (`has_data != False`) in-scope (`{USER_SPW_WHOLE}` if given) 4-correlation circular SPW in `ms_spectral_window_list`; `polarization_basis == 'circular'`; Category A EVPA angle calibrator in `{CAL_FIELDS}` (`pol_angle_calibrator.available == True`, `category == 'A'`, `pol_angle_deg != null`, not `UNAVAILABLE` in `field_flags`); AND a D-term leakage calibrator in `{CAL_FIELDS}`: `leakage_zero_pol` `>= 1` scan (`Df`), OR any calibrator with `n_scans >= 3` and spin-2 mod-180° `pa_spread_deg = 0.5 * circular_span(2 * PA) >= 30.0` (`[0, 180) deg`, max `90 deg` for 2 scans; `Df+QU`; `30..60` usable with caveat, `>= 60` clean; equatorial mounts return `0.0 deg` / `UNAVAILABLE` -> fail `Df+QU`; surface `PARTIAL`/`INFERRED` mount flags & warnings as caveats). Missing any prerequisite -> `pol_scope = off` (Stokes I only) |
| `T.refant` | `n_antennas >= 3` (else escalate); exclude `flag_score` near 0 (`null` = not measured, keep) and `{UV_EXCLUDED_ANTS}`; note `flag_score >> geo_score` (peripheral) or `INFERRED` |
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
| `{USER_SPW_WHOLE}` | P1 (arg `spw:`, default `""`) | explicit user SPW selection stripped to whole-SPW IDs/ranges only (no `:chan` suffix; never cleared on `do_split=False`) |
| `mode` | arg `mode:` (default `batch` in orchestrated runs) | `'interactive'` (may prompt at `P8a.3`) or `'batch'` (apply `P8a.2` without prompting) |
| `{PRIORCALS}` | `ms_verify_priorcals` | `priorcals_list` |
| `{MANUAL_FLUX}` | arg `manual_flux` (optional) | per-field flux dict for sources CASA cannot model |
| `{ANGLE_CAL}` | P6c (`ms_pol_cal_conditions`) | `pol_angle_calibrator.field_name` (or `none`) |
| `{UVRANGE}` | P8a.4 (`ms_field_list`) | `uvrange` string from `{BP_FIELD}` warning, else `""` |
| `{UV_EXCLUDED_ANTS}` | P8a.4 (`ms_field_list`) | antennas named with `< 4` baselines inside `{UVRANGE}` |
| `{REFANT}` | P8b (`ms_refant`) | top valid candidate on `{BP_FIELD}` |
| `{IBP_TARGET_FIELDS}` | P9 | `""` when `{CAL_MS}` has a separate `CALIBRATE_PHASE` field; else `{BP_FIELD}` (or remaining `{CAL_FIELDS}`) |

---

## Step 1 -- Online flags (P2)

Raw ASDM/SDM ingestion is handled upstream in `00b-import.md`. Never edit
`.flagonline.txt`. Pass `online_flag_file` straight to `ms_apply_preflag` (or
`""` only when the user explicitly states `online_flags=none`; a missing flag
file without that statement is a hard stop in `P2`).

---

## Step 2 -- Preflag, calibrator split, and dead-antenna flagging (P4)

```
ms_apply_preflag(
    ms_path          = {VIS},
    workdir          = {WORKDIR},
    cal_fields       = {CAL_FIELDS},        # "" when do_split=False
    online_flag_file = {ONLINE_FLAG_FILE},
    spw              = {USER_SPW_WHOLE},    # whole SPW IDs only (never cleared on do_split=False)
    quack_interval_s = 5.0,
    do_split         = {DO_SPLIT},
    execute          = False,
)  # -> run
# Read resolved_source / uvrange warnings first (reused in P8a), then one amp_stats call per distinct <cal>:
ms_field_list(ms_path={CAL_MS})
ms_antenna_amp_stats(
    ms_path    = {CAL_MS},
    field      = <cal>,
    spw        = {USER_SPW_WHOLE},
    datacolumn = 'DATA',
)
# If 1..max(3, int(0.15 * n_antennas)) antennas match T.dead_ant, flag each on {VIS} and {CAL_MS} (all fields, scoped to {USER_SPW_WHOLE}; one call if {CAL_MS} == {VIS}):
ms_flag_data(
    ms_path = <{VIS} and {CAL_MS}>,
    workdir = {WORKDIR},
    antenna = <dead antenna name>,
    spw     = {USER_SPW_WHOLE},
    reason  = '<name> dead unflagged antenna (T.dead_ant in precal P4b)',
    execute = True,
)
```
Applies online, quack, shadow, zero-clip, `tfcrop`, and polarization extension
in one `flagdata(mode='list')` pass (`preflag_cmds.txt` is the audit record),
then flags unflagged dead noise-floor antennas that `clipzeros=True` misses.
Non-empty `{USER_SPW_WHOLE}` (whole SPW IDs only; `:` rejected) scopes `tfcrop`
under both `do_split=True` and `do_split=False`, and with `do_split=True` uses
`mstransform(reindex=False)` to keep original SPW IDs.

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
    spw            = {USER_SPW_WHOLE},
    usescratch     = True,
    exclude_fields = {ANGLE_CAL},   # "" when pol_scope == off or mixed 2-corr+4-corr SPWs (P7); {ANGLE_CAL} only when pol_scope == on and all active in-scope SPWs are 4-corr
    manual_flux    = {MANUAL_FLUX}, # omit unless given in args
    execute        = False,
)
```
Never pass `standard` (resolved per field from observing frequency). **Ordering is non-commutative:** run `ms_setjy` strictly *before* `ms_setjy_polcal` (never in parallel, and never plain `ms_setjy` after `ms_setjy_polcal` on `{ANGLE_CAL}`, which silently wipes its polarized `MODEL_DATA`). When `pol_scope == on`, also run:
```
ms_setjy_polcal(ms_path={CAL_MS}, field={ANGLE_CAL}, workdir={WORKDIR}, spw={USER_SPW_WHOLE}, execute=False)  # -> run
ms_verify_model(ms_path={CAL_MS}, field={CAL_FIELDS}, spw={USER_SPW_WHOLE}, polcal_fields={ANGLE_CAL})
```
`09-polcal-execution.md` `L3` is then done; do not re-run `ms_setjy_polcal`. Zero-pol leakage calibrators
(3C84, 3C147 at low frequency) need no model of their own.

---

## Step 5 -- UV limits and reference antenna (P8)

```
# Reuse ms_field_list({CAL_MS}) from P4b (call only if P4b was skipped on resume)
ms_refant(ms_path={CAL_MS}, field={BP_FIELD}, spw={USER_SPW_WHOLE})
```
Apply P8a--P8b. Call `ms_observation_info({CAL_MS})` only if P8a.1 triggers.
Calibrate (skill 07) re-scores `ms_refant` across all calibrator fields later.

---

## Step 6 -- Initial bandpass (P9)

```
ms_initial_bandpass(
    ms_path        = {CAL_MS},
    bp_field       = {BP_FIELD},
    applycal_field = {BP_FIELD},          # required; strictly {BP_FIELD} (never distinct angle_cal)
    ref_ant        = {REFANT},
    workdir        = {WORKDIR},
    priorcals      = {PRIORCALS},
    all_spw        = {USER_SPW_WHOLE},
    uvrange        = {UVRANGE},
    target_fields  = {IBP_TARGET_FIELDS}, # "" unless no separate CALIBRATE_PHASE field
    execute        = False,
)  # -> run
ms_verify_caltables(ms_path={CAL_MS}, init_gain_table='{WORKDIR}/init_gain.g', bp_table='{WORKDIR}/BP0.b')
```

---

## Step 7 -- Model check and initial residual rflag (P10)

```
ms_verify_model(ms_path={CAL_MS}, field={BP_FIELD}, spw={USER_SPW_WHOLE})
ms_apply_initial_rflag(
    ms_path       = {CAL_MS},
    workdir       = {WORKDIR},
    field         = {BP_FIELD},
    spw           = {USER_SPW_WHOLE},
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
- **Why `spw={USER_SPW_WHOLE}` on `do_split=False`:** when `{CAL_MS} == {VIS}`
  retains out-of-scope SPWs, passing `spw={USER_SPW_WHOLE}` prevents residual
  flagging of uncalibrated SPWs and skewed band/model checks.
- **Why calibrate re-scores refant:** an antenna clean on `{BP_FIELD}` can be
  heavily flagged on the phase calibrator; precal only solves on `{BP_FIELD}`.
