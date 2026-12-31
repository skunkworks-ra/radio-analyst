# 07 -- Calibration Execution

## Purpose

Run the full calibration solve sequence after pre-calibration (skill 10):
initial phase (`G0`) -> delay (`K`) -> bandpass (`B`) -> gain (`G`, one call
for all calibrators) -> `fluxscale` (when transfer calibrators exist) ->
pre-applycal gate and antenna-set intersection -> `applycal` per field category
onto `{FULL_MS}`. "Calibrate algorithm" decides every branch in flat order.
"Thresholds" holds every numeric limit once. Steps 1--7 are short tool recipes.

---

## Calibrate algorithm

Threshold names (`T.x`) are rows of "Thresholds" below.

```
C1.  ms_workflow_status({FULL_MS}, workdir).
     Stop if next_recommended_step not in ("delay_bandpass_gain",
     "applycal_target") unless "retry:" is in args to redo calibration.
     Set {CAL_MS} = {WORKDIR}/calibrators.ms if calibrators_ms_present
     == True, else {FULL_MS}.
     If next_recommended_step == "applycal_target" (resuming before
     applycal, not a retry): populate placeholders (C2), verify C10,
     then jump to C11.

C2.  Placeholders:
     C2a. ms_field_list({CAL_MS}) and ms_field_list({FULL_MS}) ->
          extract {FLUX_FIELD}, {BP_FIELD} (honor any "do not use this
          field as a calibrator" warning, or read the bp_field from
          initial_bandpass in {WORKDIR}/stage_log.jsonl), {PHASE_FIELD},
          distinct {POL_ANGLE_FIELD} / {LEAKAGE_FIELD}, and
          {TARGET_FIELD}.
          - {TRANSFER_CALS} = Python list[str] of EVERY distinct
            calibrator other than {FLUX_FIELD} (distinct {BP_FIELD} if
            != {FLUX_FIELD}, {PHASE_FIELD}, distinct {POL_ANGLE_FIELD} /
            {LEAKAGE_FIELD}). Empty [] on a single-calibrator MS.
          - {CAL_FIELDS} = comma-separated {FLUX_FIELD} + {TRANSFER_CALS}.
          - {SOLVE_CHECK_FIELDS} = {TARGET_FIELD} if {CAL_MS} == {FULL_MS},
            else (",".join({TRANSFER_CALS}) if {TRANSFER_CALS} else
            {FLUX_FIELD}).
          - {FINAL_GAIN_TABLE} = '{WORKDIR}/gain.fluxscaled' if
            {TRANSFER_CALS} else '{WORKDIR}/gain.G'.
          - Assign each target's gain calibrator from nearest_phase_cal
            if non-null, else {FLUX_FIELD} on a single-calibrator MS
            (never assign a pol_calibrator field as a target's phase cal).
          - Record any antennas named with < 4 baselines in ms_field_list
            uvrange warnings as {UV_EXCLUDED_ANTS}.
          - {BP_UVRANGE} = the uvrange='...' string in {BP_FIELD}'s
            ms_field_list warning, else ''. Pass it to G0, K and B.
          - {G_UVRANGE_BY_FIELD} = {<cal>: '<its own uvrange string>'} for
            each field in {CAL_FIELDS} whose own warning gives a uvrange;
            {} when there is none. A field with no uvrange warning (a point
            source) is never listed: it is solved on all baselines. Pass it
            to G.
     C2b. ms_spectral_window_list({CAL_MS}) -> filter active
          (has_data != False) SPWs (suggested.science_spw_string if
          present, else suggested.all_spw_string) with non-null
          correlations, intersected with explicit user spw: (if given,
          stripped of any :chan suffix) -> set strictly whole-SPW
          {ALL_SPW_WHOLE} (hard stop if empty; never pass "" fallback),
          and filter {CENTER_CHANNELS}, {WIDE_CHANNELS} to
          {ALL_SPW_WHOLE}; record per-SPW spw_name and total_bw_hz.
          If band_name starts with 'P' (VLA P-band): Read
          08-pband-specifics.md (or ../08-pband-specifics.md from
          bundles/calibrate.md) for solint/minsnr overrides.
     C2c. ms_antenna_list({CAL_MS}) -> {N_ANT} = n_antennas_in_main_table,
          {MINBLPERANT} = recommended_minblperant,
          {MAX_NEW_LOST_ANTS} = max(3, int(0.15 * {N_ANT})).
          Record {PRIOR_DEAD_ANTS} = pre-calibrate 100%-flagged antennas
          (from precal P4b flag_data entries in stage_log.jsonl recorded
          BEFORE initial_bandpass, or online-flagged antennas with
          flag_score == 0.0 in C2e -- explicitly excluding any flag_data
          entries added during calibrate/C5) plus the antennas named in
          {BP_FIELD}'s own uvrange warning (its limit is in G0, K and B).
          Never add an antenna excluded only by another calibrator's limit:
          it must still solve on {BP_FIELD}. Keep {PRIOR_DEAD_ANTS}
          strictly immutable across C5, C13r retries, and applycal_target
          resumes.
          Set {PRIOR_DEAD_ANTS_BY_FIELD} = {<f>: {PRIOR_DEAD_ANTS} |
          <antennas named in <f>'s own uvrange warning, if any>} for each
          <f> in {CAL_FIELDS}.
          {UV_JUMP}, one value per applied field = (python -c)
          (1 - before) * (1 - (A-M)*(A-M-1) / (A*(A-1))), with
          A = {N_ANT} minus all antennas 100%-flagged on that field before
          applycal (including online/P4b and C5-flagged antennas),
          M = number of distinct antennas named in the uvrange warnings of
          {BP_FIELD} (its limit is in K and B) and of the field whose gains
          are applied (a calibrator: itself; a target: its gain calibrator)
          that are NOT already in that 100%-flagged set, and before = the
          applied field's flag fraction before applycal: the flags applycal
          must add for antennas with no solution. A <= 1 or M == 0 -> 0.
     C2d. ms_verify_priorcals({CAL_MS}, workdir) -> {PRIORCALS}
          (priorcals_list).
     C2e. ms_refant({CAL_MS}, field=<cal>, spw={ALL_SPW_WHOLE}) for each distinct calibrator
          in {CAL_FIELDS} -> disqualify any antenna with flag_score near
          0 on any calibrator or in {UV_EXCLUDED_ANTS} (flag_score null =
          not measured, never dead: do not disqualify, do not stop, rank on
          geo_score and note the tool warning); pick
          highest-ranked healthy antenna across all calibrators as
          {REFANT}; record top 3.

C3.  Initial phase G0 (Step 1):
     ms_gaincal(G0) -> run; ms_calsol_stats('{WORKDIR}/initial_phase.G0',
     workdir={WORKDIR}). Check T.G0:
     - {REFANT} in G0.antennas_lost -> switch {REFANT} to next C2e
       candidate and re-run C3 (at most 2 switches, else hard stop).
     - phase_rms_deg > 60 on > 50% of active antennas -> suspect model
       or data column, hard stop.
     - active_flagged_frac == null OR active_flagged_frac >= 0.15 -> retry
       once with next {REFANT} candidate if not yet switched; if still
       null or >= 0.50 -> hard stop, else note and continue.
     - outliers.low_snr non-empty -> note (warning only).

C4.  Delay K (Step 2):
     ms_gaincal(K) -> run; ms_calsol_stats('{WORKDIR}/delay.K',
     workdir={WORKDIR}). Check T.K (ordered):
     C4a. {REFANT} in K.antennas_lost -> switch {REFANT} to next C2e
          candidate and restart from C3 (at most 2 switches, else stop).
     C4b. delay_abs_max_ns > 200 -> hard stop (possible feed swap).
          delay_abs_max_ns > 50 on one antenna -> note hardware/cabling.
     C4c. Cross-SPW delay outlier check (compute via python -c over
          spw_ids[si] skipping None entries for fully flagged SPWs,
          pooling SPWs by baseband token in spw_name e.g. A0C0 vs B0D1,
          else all SPWs; m_i = delay_median_ns[si][0],
          r_i = delay_rms_ns[si][0], bw_ghz = total_bw_hz * 1e-9):
          Flag SPW spw_ids[si] when
          (|m_i - med_m| * bw_ghz > 0.25 AND |m_i - med_m| > 5 * mad_m)
          OR (|r_i - med_r| * bw_ghz > 0.25 AND |r_i - med_r| > 5 * mad_r)
          via ms_flag_caltable('{WORKDIR}/delay.K', workdir={WORKDIR},
          mode='manual', spw='<bad_spw>', reason=..., execute=True)
          (or flag RFI visibilities via ms_flag_data(..., execute=True)
          and re-solve C4 once).
     C4d. active_flagged_frac == null OR active_flagged_frac >= 0.10 ->
          if null or >= 0.50 hard stop, else note and check {WIDE_CHANNELS}.
     Do NOT autoflag delay.K.

C5.  Dead antenna check (between K and B):
     dead = (set(G0.antennas_lost) & set(K.antennas_lost)) - {PRIOR_DEAD_ANTS}.
     Check T.dead_ant:
     - len(dead) > {MAX_NEW_LOST_ANTS} -> hard stop and report (do not flag).
     - 1 <= len(dead) <= {MAX_NEW_LOST_ANTS} -> skip any antenna already
       flagged MS-wide in precal P4b or an earlier C5 pass (recorded in
       stage_log.jsonl flag_data after the latest preflag); for any
       remaining antenna in dead (it lacks K/B solutions and cannot be
       calibrated on any field), flag MS-wide across ALL fields (omit
       field=) via ms_flag_data(ms_path=<each>, workdir={WORKDIR},
       antenna=<name>, spw={ALL_SPW_WHOLE}, reason="<name> dead in G0 and
       K (C5)", execute=True) on {CAL_MS} and {FULL_MS} (one call if
       {CAL_MS} == {FULL_MS}). Do not re-solve G0 or K.
     Keep {PRIOR_DEAD_ANTS} immutable (do NOT add dead to {PRIOR_DEAD_ANTS}).

C6.  Bandpass B (Step 3):
     ms_bandpass(B) -> run; ms_calsol_stats('{WORKDIR}/bandpass.B',
     workdir={WORKDIR}). Check T.B (ordered):
     C6a. median(non-null phase_rms_deg) > 30 -> delay failed: inspect
          delay.K / switch to next {REFANT} (or flag offending data) and
          re-run C4 -> C5 -> C6 at most ONCE; still > 30 -> hard stop.
     C6b. active_flagged_frac == null OR active_flagged_frac >= 0.20 OR
          len(set(B.antennas_lost) - {PRIOR_DEAD_ANTS}) > {MAX_NEW_LOST_ANTS}
          -> hard stop.
     C6c. outliers.low_snr or outliers.amp_outliers non-empty -> inspect
          with ms_calsol_stats_detail(npz_path=...) (mandatory if
          low_snr_truncated or amp_outliers_truncated is True). Confirm
          both parallel polarizations agree in amplitude shape within ~10%
          and check phase_rms_deg_per_corr for single-hand phase blowup.
     C6d. Run ms_flag_caltable('{WORKDIR}/bandpass.B', workdir={WORKDIR},
          sigma=5.0, execute=True) (auto tfcrop), then re-run
          ms_calsol_stats('{WORKDIR}/bandpass.B', workdir={WORKDIR}).
          Check T.calflag: post-flag active_flagged_frac == null or >= 0.20
          or len(set(B.antennas_lost) - {PRIOR_DEAD_ANTS}) >
          {MAX_NEW_LOST_ANTS} -> hard stop (upstream RFI excision needed;
          do not loosen sigma first).

C7.  Gain G, all calibrators in ONE call (Step 4):
     ms_gaincal(G) -> run; ms_calsol_stats('{WORKDIR}/gain.G',
     workdir={WORKDIR}).

C8.  Gain post-flight, outlier handling, and caltable flag (Step 4b):
     C8a. Check T.G_postflight (first match routes to recovery):
          1. gain.G missing/empty OR n_antennas_lost >= {N_ANT} OR
             active_flagged_frac is null or == 1.0 OR any <f> in
             {CAL_FIELDS} is missing from active_flagged_frac_by_field or
             has active_flagged_frac_by_field[<f>] null or == 1.0 -> Tree 1.
          2. ({G_UVRANGE_BY_FIELD} is empty AND active_flagged_frac >= 0.50)
             OR any <f> in {CAL_FIELDS} has
             active_flagged_frac_by_field[<f>] >= 0.50 OR
             len(antennas_lost_by_field[<f>]) >= 0.50 * {N_ANT} -> Tree 4.
          3. median(non-null snr_mean) < 3.0 OR
             outliers.low_snr_n_antennas > 0.20 * {N_ANT} -> Tree 2.
          4. {REFANT} in outliers.amp_outliers_by_antenna (count >= 2)
             -> Tree 1.
          Any match -> call ms_calsol_stats_detail(npz_path=...) first
          (mandatory whenever low_snr_truncated or amp_outliers_truncated
          is True), Read 07b-gaincal-recovery.md (or
          ../07b-gaincal-recovery.md from bundles/calibrate.md), and run
          the named Recovery Tree.
     C8b. Check T.G:
          - ({G_UVRANGE_BY_FIELD} is empty AND active_flagged_frac >= 0.15)
            OR any <f> in {CAL_FIELDS} has
            active_flagged_frac_by_field[<f>] >= 0.15 OR
            len(set(antennas_lost_by_field[<f>]) -
            {PRIOR_DEAD_ANTS_BY_FIELD}[<f>]) > {MAX_NEW_LOST_ANTS}
            -> hard stop.
          - Inspect outliers.amp_reference[].spw_offset_n_sigma_field for
            whole-SPW amplitude shifts (wideband RFI is invisible to
            per-(field, spw) amp_outliers, which requires n_sigma >
            amp_sigma and frac_dev > 0.30; field_median separates
            pre-fluxscale phase-cal levels).
          - Check amp_std/amp_mean (< 5% clean; > 15% inspect antenna/RFI
            via ms_calsol_stats_detail; single-ant jump -> that antenna,
            array-wide jump -> model or time-slice data; solnorm=False
            level need not be 1.0) and phase_rms_deg (< 20 deg clean;
            > 45 deg inspect).
          - Localized per-antenna / single-scan outlier confirmed in
            outliers.amp_outliers or ms_calsol_stats_detail (especially
            on {FLUX_FIELD}) -> flag ONLY that narrowed visibility
            selection via ms_flag_data(..., execute=True) and re-solve
            C7 (at most 2 re-solves, else stop). Never flag smooth
            array-wide multi-hour phase drift (> 45 deg) or static
            RR/LL gain offsets.
     C8c. Attempt ms_flag_caltable('{WORKDIR}/gain.G', workdir={WORKDIR},
          sigma=5.0, execute=True) (auto rflag):
          - Succeeds -> re-run ms_calsol_stats('{WORKDIR}/gain.G',
            workdir={WORKDIR}); check T.calflag (same per-field
            active_flagged_frac_by_field[<f>] >= 0.15 /
            antennas_lost_by_field[<f>] gate as C8b, plus table-wide
            active_flagged_frac >= 0.15 when {G_UVRANGE_BY_FIELD} is
            empty -> stop).
          - Raises ComputationError (< 10 median solution intervals) ->
            do NOT force mode='rflag'; rely on C8b.

C9.  Fluxscale (Step 5):
     C9a. If {TRANSFER_CALS} is empty (single-calibrator MS): skip
          ms_fluxscale, set {FINAL_GAIN_TABLE} = '{WORKDIR}/gain.G',
          and note "single-calibrator MS: fluxscale skipped". Go to C10.
     C9b. Otherwise: ms_fluxscale -> run; Read '{WORKDIR}/fluxscale.py.log'
          to extract per-SPW fluxd[0] for each field in {TRANSFER_CALS}.
          Set {FINAL_GAIN_TABLE} = '{WORKDIR}/gain.fluxscaled'.
     C9c. Check T.fluxscale per transfer field:
          - Pre-modeled calibrator (flux_standard != null in
            ms_field_list, OR field recorded in setjy / setjy_polcal in
            stage_log.jsonl, e.g. pol angle cal): derived value ~ 1.0
            (dimensionless S_obs / S_model) is expected -- never trigger
            the ~10x check.
          - 1-Jy-default transfer calibrator (phase cal, or zero-pol
            leakage cal like 3C84): compare against
            vla_cal_flux_estimate.flux_jy (ms_field_list) or
            ms_phase_cal_lookup(ra_deg, dec_deg, freq_ghz)
            flux_estimate.flux_jy (ignore if UNAVAILABLE or
            position_match == False):
            * ~10x (order of magnitude) low -> hard stop (mixed
              usescratch MODEL_DATA collision; fix in precal).
            * > 20% off -> verify priorcals and flux model, note, proceed.
          - If precal setjy reported skipped_no_standard (catalogued flux
            cal outside its model's validity range, distinct from
            skipped_fields) or ms_field_list / precal setjy reported
            flux_standard_range_checked == False / n_range_checked == 0
            (constant-brightness-temperature solar-system body with no
            coded frequency bounds), note in summary that the absolute
            flux scale is unverified at the observing band.

C10. Pre-applycal gate and antenna-set intersection (Step 6):
     If {FINAL_GAIN_TABLE} != '{WORKDIR}/gain.G': call
     ms_calsol_stats({FINAL_GAIN_TABLE}, workdir={WORKDIR}).
     C10a. Check T.gate across G0, K, B, G, and {FINAL_GAIN_TABLE} ->
           any fail: hard stop.
     C10b. For each of delay.K, bandpass.B, and {FINAL_GAIN_TABLE} ONLY
           (never call ms_calsol_stats on priorcal tables: they are
           FPARAM-only and raise error), guard empty tables explicitly:
           - surviving_K = set() if delay.K active_flagged_frac is None,
             else set(K.ant_names) - set(K.antennas_lost).
           - surviving_B = set() if bandpass.B active_flagged_frac is None,
             else set(B.ant_names) - set(B.antennas_lost).
           - For each applied gainfield <f> in {CAL_FIELDS}:
             surviving_G(<f>) = set() if {FINAL_GAIN_TABLE}
             active_flagged_frac_by_field.get(<f>) is None, else
             set(G.ant_names) - set(G.antennas_lost_by_field.get(<f>,
             G.ant_names)).
             common(<f>) = surviving_K & surviving_B & surviving_G(<f>).
             fraction(<f>) = len(common(<f>)) / {N_ANT}.
           Check T.ant_intersection: any fraction(<f>) < 0.50 -> hard stop
           and report per-table / per-field dropped antennas (do not
           applycal blindly).

C11. Applycal 7a -- flux calibrator on {FULL_MS} (Step 7):
     ms_flag_summary({FULL_MS}, field={FLUX_FIELD}, spw={ALL_SPW_WHOLE})
     before -> ms_applycal(7a) -> run ->
     ms_flag_summary({FULL_MS}, field={FLUX_FIELD}, spw={ALL_SPW_WHOLE})
     after.
     Check T.flag_jump (after - before - {UV_JUMP}; if >= 0.15, run C13r recovery).

C12. Applycal 7b -- EVERY calibrator in {TRANSFER_CALS} individually on
     {FULL_MS} (Step 7; skip if {TRANSFER_CALS} is empty):
     For each <cal> in {TRANSFER_CALS} (one call each, gainfield=<cal>,
     flagbackup=False):
     ms_flag_summary({FULL_MS}, field=<cal>, spw={ALL_SPW_WHOLE}) before ->
     ms_applycal(7b, <cal>) -> run ->
     ms_flag_summary({FULL_MS}, field=<cal>, spw={ALL_SPW_WHOLE}) after.
     Check T.flag_jump (after - before - {UV_JUMP}; if >= 0.15, run C13r recovery).

C13. Applycal 7c -- science target(s) on {FULL_MS} (Step 7):
     For each target (or mosaic group sharing one gain calibrator:
     nearest_phase_cal if non-null else {FLUX_FIELD}; interp='linear';
     flagbackup=True on the FIRST 7c call and flagbackup=False on any
     additional target calls in this batch):
     ms_flag_summary({FULL_MS}, field=<target>, spw={ALL_SPW_WHOLE}) before ->
     ms_applycal(7c, <target>) -> run ->
     ms_flag_summary({FULL_MS}, field=<target>, spw={ALL_SPW_WHOLE}) after.
     Check T.flag_jump (after - before - {UV_JUMP}; if >= 0.15, run C13r recovery).

     C13r. Flag-jump recovery (when delta >= 0.15, at most ONCE per
           applycal step; NEVER leave calflag flags behind on retry):
           1. List flag versions via ms_casa_task(task='flagmanager',
              params={'vis': {FULL_MS}, 'mode': 'list'}, workdir={WORKDIR},
              execute=True) -> Read result_path and identify the pre-7a
              applycal_* version (saved by 7a flagbackup=True before the
              whole applycal batch) and the pre-7c applycal_* version (if
              7c already started).
           2. Restore the pre-7a applycal_* version via
              ms_casa_task(task='flagmanager', params={'vis': {FULL_MS},
              'mode': 'restore', 'versionname': <pre_7a_ver>,
              'merge': 'replace'}, workdir={WORKDIR}, execute=True)
              whenever any caltable in C3--C10 will be re-solved (or
              restore <pre_7c_ver> only if stopping without re-solving).
           3. Diagnose culprit solutions with ms_calsol_stats +
              ms_calsol_stats_detail (Read 07b-gaincal-recovery.md or
              ../07b-gaincal-recovery.md from bundles/calibrate.md Tree 3;
              optionally run ms_applycal(..., spw={ALL_SPW_WHOLE},
              applymode='calonly', flagbackup=False) on the affected field to inspect
              CORRECTED_DATA without writing flags).
           4. Flag the bad visibilities by hand via ms_flag_data(...,
              execute=True) (on {CAL_MS} and {FULL_MS} for a calibrator,
              or {FULL_MS} for a target; skip antennas already flagged
              under C5), re-solve affected + downstream tables (C3--C10),
              and re-apply the FULL 7a -> 7b -> 7c batch cleanly with
              applymode='calflag' so no field retains stale caltables.
           5. If delta >= 0.15 persists after recovery -> restore
              <pre_7a_ver> (or <pre_7c_ver>) again and hard stop.

C14. Completion check: ms_workflow_status({FULL_MS}, workdir).
     Check T.done -> fail: hard stop.
     Done: report per-table stats/outliers, derived fluxes vs estimates
     (or single-calibrator skip), antenna-set intersection fraction,
     before/after flag fractions for 7a/7b/7c, and target CORRECTED_DATA
     confirmation.
```

Side rules:
- Pass field **names**, never numeric IDs, to every `field`, `reference`,
  `transfer`, and `gainfield` argument.
- Never pass `parang=False` (all solve and apply tools default to `True`).
- All `applycal` calls (C11--C13) write to `{FULL_MS}`, never `calibrators.ms`.
- Never transfer one calibrator's gains onto another calibrator, and never
  leave `gainfield=''` for `{FINAL_GAIN_TABLE}` (every cal uses `<self>`).
- Use `ms_casa_task` **only** for `flagmanager(mode='list'|'restore')` in
  `C13r`; never bypass dedicated calibration tools.
- Flagging bad solutions: pass `execute=True` to `ms_flag_data` on `{CAL_MS}`
  (and `{FULL_MS}` if target scans are affected; verify
  `selection_flagged_after > 0`) and re-solve affected + downstream tables.
  Pass `execute=True` to `ms_flag_caltable`; reserve `mode='manual'` for last
  resort or single-SPW `delay.K` RFI outliers (`C4c`). `ms_flag_caltable(mode='manual')`
  cannot select a single polarization (`correlation` is unsupported on caltables
  by CASA `flagdata`), so a single-hand fault either flags both hands in the
  caltable or requires flagging the visibility data via
  `ms_flag_data(correlation=..., execute=True)` and re-solving.
- Capped outlier lists (`ms_calsol_stats_detail`): `ms_calsol_stats` caps
  `outliers.low_snr` and `outliers.amp_outliers` at 15 rows. Whenever
  `low_snr_truncated` or `amp_outliers_truncated` is `True` (or when separating
  localized vs array-wide faults before recovery or flagging), slice the NPZ
  sidecar via `ms_calsol_stats_detail(npz_path=..., kind='low_snr'|'amp_outliers'|'antenna',
  antenna=..., spw=..., field=...)` (hard-capped at 300 rows; narrow filters if
  still truncated).
- Keep all calibrators in ONE `gain.G` call (C7): a second call to the same
  `caltable` archives the first. `uvrange_by_field` gives each resolved
  calibrator its own limit inside that call.
- Never pass a `uvrange` for a field that has no uvrange warning.
- Never import or run `casatasks` or `casatools` directly in bash. Run every
  generated script via `run-step.sh --wait 240` until `status=done` (`rc=0`).
- Before every modifying call, record a one-line Pre-Call Provenance Gate check
  (`parameter | tool_name -> exact_returned_value | value_to_pass`).

---

## Thresholds

| Name | Limit |
|---|---|
| `T.refant` | `flag_score` healthy (`> 0`, or `null` = not measured) on every cal in `{CAL_FIELDS}`, excluding `{UV_EXCLUDED_ANTS}`; record top 3 |
| `T.G0` | `phase_rms_deg < 60` on `>= 50%` of active antennas; `active_flagged_frac < 0.15` (hard stop `null` or `>= 0.50`) |
| `T.K` | `delay_abs_max_ns`: `< 30` normal, `> 50` note, `> 200` hard stop; `active_flagged_frac < 0.10` (hard stop `null` or `>= 0.50`); per-baseband SPW outlier: `(|m_i - med_m| * bw_ghz > 0.25 AND |m_i - med_m| > 5 * mad_m)` OR `(|r_i - med_r| * bw_ghz > 0.25 AND |r_i - med_r| > 5 * mad_r)` |
| `T.dead_ant` | `len((set(G0.antennas_lost) & set(K.antennas_lost)) - {PRIOR_DEAD_ANTS})`: `1..{MAX_NEW_LOST_ANTS}` flag MS-wide (all fields, `spw={ALL_SPW_WHOLE}`) on `{CAL_MS}` and `{FULL_MS}` (no re-solve; `{PRIOR_DEAD_ANTS}` stays immutable); `> {MAX_NEW_LOST_ANTS}` hard stop (`{MAX_NEW_LOST_ANTS} = max(3, int(0.15 * {N_ANT}))`) |
| `T.B` | `active_flagged_frac` (surviving non-lost antennas): `< 0.10` clean, `0.10..<0.20` note, `null` or `>= 0.20` hard stop; newly lost antennas `len(set(antennas_lost) - {PRIOR_DEAD_ANTS}) <= {MAX_NEW_LOST_ANTS}` (more -> hard stop); `median(non-null phase_rms_deg)`: `< 10` clean, `10..30` warn, `> 30` retry delay once (`C6a`); parallel-hand amplitude shape agrees within `~10%` |
| `T.calflag` | Post-`ms_flag_caltable(..., sigma=5.0, execute=True)`: `bandpass.B` post-flag `active_flagged_frac < 0.20` (not `null`); `gain.G` post-flag per-field `active_flagged_frac_by_field[<f>] < 0.15` (and table-wide `active_flagged_frac < 0.15` when `{G_UVRANGE_BY_FIELD}` empty; auto-route requires `>= 10` median intervals); higher or newly lost `> {MAX_NEW_LOST_ANTS}` -> hard stop (upstream RFI excision needed) |
| `T.G_postflight` | Missing/empty or `n_antennas_lost >= {N_ANT}` or `active_flagged_frac` `null`/`1.0` or any `<f>` in `{CAL_FIELDS}` missing/`null`/`1.0` in `active_flagged_frac_by_field` (Tree 1); (`{G_UVRANGE_BY_FIELD}` empty and `active_flagged_frac >= 0.50`) or any `<f>` has `active_flagged_frac_by_field[<f>] >= 0.50` or `len(antennas_lost_by_field[<f>]) >= 0.50 * {N_ANT}` (Tree 4); `median(non-null snr_mean) < 3.0` or `outliers.low_snr_n_antennas > 0.20 * {N_ANT}` (Tree 2); `{REFANT}` in `outliers.amp_outliers_by_antenna` with `count >= 2` (Tree 1) |
| `T.G` | Per field `<f>` in `{CAL_FIELDS}`: `active_flagged_frac_by_field[<f>]` (and table-wide `active_flagged_frac` when `{G_UVRANGE_BY_FIELD}` empty): `< 0.08` clean, `0.08..<0.15` note, `>= 0.15` hard stop; newly lost `len(set(antennas_lost_by_field[<f>]) - {PRIOR_DEAD_ANTS_BY_FIELD}[<f>]) <= {MAX_NEW_LOST_ANTS}` (more -> hard stop); `amp_std/amp_mean` (`< 5%` clean, `> 15%` inspect), `phase_rms_deg` (`< 20 deg` clean, `> 45 deg` inspect), `outliers.amp_reference[].spw_offset_n_sigma_field` (whole-SPW RFI shifts); localized `outliers.amp_outliers` on `{FLUX_FIELD}` -> flag data & re-solve (`<= 2` retries) |
| `T.fluxscale` | 1-Jy transfer cals only: `> 20%` diff -> verify priorcals/flux model & note; `~10x` low -> hard stop (`usescratch` collision). Pre-modeled cals: ratio `~1.0` expected. Note precal `skipped_no_standard` or `flux_standard_range_checked == False` / `n_range_checked == 0` (solar-system constant-Tb model) |
| `T.gate` | `bandpass.B` `active_flagged_frac < 0.20` (not `null`); `gain.G` and `{FINAL_GAIN_TABLE}` per-field `active_flagged_frac_by_field[<f>] < 0.15` (and table-wide `active_flagged_frac < 0.15` when `{G_UVRANGE_BY_FIELD}` empty); newly lost antennas `<= {MAX_NEW_LOST_ANTS}` on `G0`/`K`/`B` (vs immutable `{PRIOR_DEAD_ANTS}`) and per field `<f>` on `G`/`{FINAL_GAIN_TABLE}` (vs `{PRIOR_DEAD_ANTS_BY_FIELD}[<f>]`); `C5` dead ants flagged MS-wide on `{CAL_MS}` and `{FULL_MS}`; `{FINAL_GAIN_TABLE}` exists |
| `T.ant_intersection` | For every applied gainfield `<f>` in `{CAL_FIELDS}`: `len(common(<f>)) / {N_ANT} >= 0.50` across `delay.K`, `bandpass.B`, `{FINAL_GAIN_TABLE}` (`surviving = set()` if `active_flagged_frac` / `active_flagged_frac_by_field[<f>]` is `None`, else `set(ant_names) - set(antennas_lost)` for `K`/`B` and `set(ant_names) - set(antennas_lost_by_field[<f>])` for `{FINAL_GAIN_TABLE}`; never priorcals) |
| `T.flag_jump` | Per-field `flag_fraction` delta (`after - before - {UV_JUMP}`) on `{FULL_MS}`: `< 0.15` (`15` pp) proceed; `>= 0.15` -> run `C13r` (restore pre-applycal flag version first, optional `calonly` inspection, flag by hand, re-solve, re-apply; cap `<= 1`, else restore and hard stop) |
| `T.done` | `ms_workflow_status({FULL_MS}, workdir)`: `next_recommended_step != "delay_bandpass_gain"` (`"fluxscale"` in `final_solves_completed` if `fluxscale_required == True`), AND either full coverage (`corrected_populated_target == True`, `target_applied_all_fields == True`, `next_recommended_step != "applycal_target"`) OR explicit partial `{ALL_SPW_WHOLE}` with `field_flags['corrected_populated_target']['flag'] == 'PARTIAL'` and non-empty `uncalibrated_target_spws` where every entry is a `list[int]` containing zero `{ALL_SPW_WHOLE}` SPWs |

---

## Placeholder reference

| Placeholder | Source tool / arg | What to extract |
|---|---|---|
| `{FULL_MS}` | provided | full MS path (all calibrators and targets) |
| `{CAL_MS}` | C1 (`ms_workflow_status`) | `{WORKDIR}/calibrators.ms` if `calibrators_ms_present == True`, else `{FULL_MS}` |
| `{WORKDIR}` | provided | output directory for caltables and scripts |
| `{FLUX_FIELD}` | `ms_field_list({CAL_MS})` | primary flux calibrator field name |
| `{BP_FIELD}` | `ms_field_list({CAL_MS})` / `stage_log.jsonl` | bandpass calibrator field name |
| `{PHASE_FIELD}` | `ms_field_list({CAL_MS})` | phase calibrator field name(s), comma-separated |
| `{POL_ANGLE_FIELD}`, `{LEAKAGE_FIELD}` | `ms_field_list({CAL_MS})` | distinct pol-angle / leakage cal field name(s), if any |
| `{TRANSFER_CALS}` | C2a | Python `list[str]` of every distinct calibrator other than `{FLUX_FIELD}` (distinct `{BP_FIELD}`, `{PHASE_FIELD}`, distinct `{POL_ANGLE_FIELD}` / `{LEAKAGE_FIELD}`; `[]` on single-cal MS) |
| `{CAL_FIELDS}` | C2a | comma-separated ALL distinct calibrators (`{FLUX_FIELD}` + `{TRANSFER_CALS}`) |
| `{TARGET_FIELD}` | `ms_field_list({FULL_MS})` | science target field name(s); mosaic: comma-separated `mosaic_groups[].field_names` (never `group_name`) |
| `{SOLVE_CHECK_FIELDS}` | C2a | `{TARGET_FIELD}` when `{CAL_MS} == {FULL_MS}`, else `",".join({TRANSFER_CALS})` (or `{FLUX_FIELD}` if `{TRANSFER_CALS}` is empty) |
| `{UV_EXCLUDED_ANTS}` | C2a (`ms_field_list`) | antennas named with `< 4` baselines in `uvrange` warnings |
| `{BP_UVRANGE}` | C2a (`ms_field_list`) | `uvrange` from the `{BP_FIELD}` warning (G0, K, B); `''` when there is none |
| `{G_UVRANGE_BY_FIELD}` | C2a (`ms_field_list`) | dict of calibrator name to the `uvrange` in its own warning (G); `{}` when there is none |
| `{PRIOR_DEAD_ANTS}` | C2c (immutable) | pre-`calibrate` 100%-flagged antennas (online/`P4b`, excluding `C5`) + `{BP_FIELD}`'s `uvrange`-excluded antennas |
| `{PRIOR_DEAD_ANTS_BY_FIELD}` | C2c | `{<f>: {PRIOR_DEAD_ANTS} | <f>'s own uvrange-excluded ants}` for each `<f>` in `{CAL_FIELDS}` |
| `{UV_JUMP}` | C2c | per applied field: flag fraction `applycal` must add for non-flagged antennas excluded by `{BP_FIELD}`'s or the applied gain cal's `uvrange` limit; `0` when none |
| `{ALL_SPW_WHOLE}` | C2b (`ms_spectral_window_list`) | active (`has_data != False`) SPWs (`suggested.science_spw_string` if present, else `suggested.all_spw_string`) with non-null `correlations`, intersected with user `spw:` stripped of `:chan` (whole-SPW IDs only; hard stop if empty) |
| `{CENTER_CHANNELS}` | C2b (`ms_spectral_window_list`) | `suggested.center_channels_string` filtered to `{ALL_SPW_WHOLE}` |
| `{WIDE_CHANNELS}` | C2b (`ms_spectral_window_list`) | `suggested.wide_channels_string` filtered to `{ALL_SPW_WHOLE}` |
| `{REFANT}` | C2e (`ms_refant`) | cross-field reference antenna (`T.refant`) |
| `{N_ANT}`, `{MINBLPERANT}` | `ms_antenna_list({CAL_MS})` | `n_antennas_in_main_table` and `recommended_minblperant` |
| `{PRIORCALS}` | `ms_verify_priorcals({CAL_MS}, workdir)` | `priorcals_list` |
| `{FINAL_GAIN_TABLE}` | C9a--C9b | `'{WORKDIR}/gain.fluxscaled'` when `{TRANSFER_CALS}` non-empty, else `'{WORKDIR}/gain.G'` |

---

## Step 1 -- Initial phase calibration G0 (C3)

```
ms_gaincal(
    ms_path       = {CAL_MS},
    field         = {BP_FIELD},
    spw           = {CENTER_CHANNELS},
    uvrange       = {BP_UVRANGE},
    caltable      = '{WORKDIR}/initial_phase.G0',
    gaintype      = 'G',
    calmode       = 'p',
    solint        = 'int',
    refant        = {REFANT},
    minsnr        = 5.0,
    minblperant   = {MINBLPERANT},
    gaintable     = {PRIORCALS},
    target_fields = {SOLVE_CHECK_FIELDS},
    workdir       = {WORKDIR},
    execute       = False,
)  # -> run; ms_calsol_stats('{WORKDIR}/initial_phase.G0', workdir={WORKDIR})
```

---

## Step 2 -- Delay calibration K (C4--C5)

```
ms_gaincal(
    ms_path       = {CAL_MS},
    field         = {BP_FIELD},
    spw           = {WIDE_CHANNELS},
    uvrange       = {BP_UVRANGE},
    caltable      = '{WORKDIR}/delay.K',
    gaintype      = 'K',
    solint        = 'inf',
    combine       = 'scan',
    refant        = {REFANT},
    minsnr        = 5.0,
    minblperant   = {MINBLPERANT},
    gaintable     = {PRIORCALS} + ['{WORKDIR}/initial_phase.G0'],
    target_fields = {SOLVE_CHECK_FIELDS},
    workdir       = {WORKDIR},
    execute       = False,
)  # -> run; ms_calsol_stats('{WORKDIR}/delay.K', workdir={WORKDIR})
```
Apply C4a--C4d, then C5 dead-antenna check (`G0 & K`).

---

## Step 3 -- Bandpass calibration B (C6)

```
ms_bandpass(
    ms_path       = {CAL_MS},
    field         = {BP_FIELD},
    spw           = {ALL_SPW_WHOLE},
    uvrange       = {BP_UVRANGE},
    caltable      = '{WORKDIR}/bandpass.B',
    solint        = 'inf',
    combine       = 'scan',
    refant        = {REFANT},
    minsnr        = 3.0,
    minblperant   = {MINBLPERANT},
    gaintable     = {PRIORCALS} + ['{WORKDIR}/initial_phase.G0', '{WORKDIR}/delay.K'],
    interp        = [''] * len({PRIORCALS}) + ['', 'nearest,nearestflag'],
    target_fields = {SOLVE_CHECK_FIELDS},
    workdir       = {WORKDIR},
    execute       = False,
)  # -> run; ms_calsol_stats('{WORKDIR}/bandpass.B', workdir={WORKDIR})
ms_flag_caltable(caltable_path='{WORKDIR}/bandpass.B', workdir={WORKDIR}, sigma=5.0, execute=True)
ms_calsol_stats(caltable_path='{WORKDIR}/bandpass.B', workdir={WORKDIR})
```

---

## Step 4 -- Gain calibration G, all calibrators (C7)

```
ms_gaincal(
    ms_path       = {CAL_MS},
    field         = {CAL_FIELDS},
    target_fields = {SOLVE_CHECK_FIELDS},
    spw           = {WIDE_CHANNELS},
    uvrange_by_field = {G_UVRANGE_BY_FIELD},
    caltable      = '{WORKDIR}/gain.G',
    gaintype      = 'G',
    calmode       = 'ap',
    solint        = 'inf',
    solnorm       = False,
    refant        = {REFANT},
    minsnr        = 3.0,
    minblperant   = {MINBLPERANT},
    gaintable     = {PRIORCALS} + ['{WORKDIR}/delay.K', '{WORKDIR}/bandpass.B'],
    interp        = [''] * len({PRIORCALS}) + ['nearest,nearestflag', 'nearest'],
    parang        = True,
    workdir       = {WORKDIR},
    execute       = False,
)  # -> run; ms_calsol_stats('{WORKDIR}/gain.G', workdir={WORKDIR})
```

---

## Step 4b -- Gaincal recovery and flagging (C8)

```
ms_calsol_stats_detail(npz_path=<gain.G npz_path>, kind='low_snr' | 'amp_outliers' | 'antenna', ...)
ms_flag_caltable(caltable_path='{WORKDIR}/gain.G', workdir={WORKDIR}, sigma=5.0, execute=True)
ms_calsol_stats(caltable_path='{WORKDIR}/gain.G', workdir={WORKDIR})
```
If any `C8a` trigger fires, **Read `07b-gaincal-recovery.md` (sibling of `07-calibration-execution.md`, or `../07b-gaincal-recovery.md` relative to `bundles/calibrate.md`)** and execute the named Recovery Tree (happy path skips it).

---

## Step 5 -- Fluxscale (C9)

Skip when `{TRANSFER_CALS}` is empty (single-calibrator MS -> `{FINAL_GAIN_TABLE} = '{WORKDIR}/gain.G'`).
```
ms_fluxscale(
    ms_path     = {CAL_MS},
    caltable    = '{WORKDIR}/gain.G',
    fluxtable   = '{WORKDIR}/gain.fluxscaled',
    reference   = {FLUX_FIELD},
    transfer    = {TRANSFER_CALS},   # Python list[str] of individual field names
    incremental = False,
    workdir     = {WORKDIR},
    execute     = False,
)  # -> run; Read '{WORKDIR}/fluxscale.py.log' for per-SPW fluxd[0]
ms_phase_cal_lookup(ra_deg=..., dec_deg=..., freq_ghz=...)  # if vla_cal_flux_estimate absent
```

---

## Step 6 -- Pre-applycal gate and antenna-set intersection (C10)

```
ms_calsol_stats(caltable_path={FINAL_GAIN_TABLE}, workdir={WORKDIR})
```
Apply C10a (`T.gate`) and C10b (`T.ant_intersection` across `delay.K`, `bandpass.B`, `{FINAL_GAIN_TABLE}` only).

---

## Step 7 -- Apply calibration to {FULL_MS} (C11--C13)

Every call writes to `{FULL_MS}` with `ms_flag_summary({FULL_MS}, field=<field>, spw={ALL_SPW_WHOLE})` immediately before and after (`T.flag_jump`; if `delta >= 0.15`, run `C13r` to restore flags before manual flagging and re-solving).

### 7a -- Flux calibrator
```
ms_applycal(
    ms_path    = {FULL_MS},
    field      = {FLUX_FIELD},
    spw        = {ALL_SPW_WHOLE},
    gaintable  = {PRIORCALS} + ['{WORKDIR}/delay.K', '{WORKDIR}/bandpass.B', {FINAL_GAIN_TABLE}],
    gainfield  = [''] * len({PRIORCALS}) + ['', '', {FLUX_FIELD}],
    interp     = [''] * len({PRIORCALS}) + ['nearest,nearestflag', 'nearest', 'nearest'],
    calwt      = False,
    applymode  = 'calflag',
    parang     = True,
    flagbackup = True,
    workdir    = {WORKDIR},
    execute    = False,
)  # -> run
```

### 7b -- Every non-reference calibrator `<cal>` in `{TRANSFER_CALS}` (one call each; skip if empty)
```
ms_applycal(
    ms_path    = {FULL_MS},
    field      = <cal>,
    spw        = {ALL_SPW_WHOLE},
    gaintable  = {PRIORCALS} + ['{WORKDIR}/delay.K', '{WORKDIR}/bandpass.B', {FINAL_GAIN_TABLE}],
    gainfield  = [''] * len({PRIORCALS}) + ['', '', <cal>],
    interp     = [''] * len({PRIORCALS}) + ['nearest,nearestflag', 'nearest', 'nearest'],
    calwt      = False,
    applymode  = 'calflag',
    parang     = True,
    flagbackup = False,
    workdir    = {WORKDIR},
    execute    = False,
)  # -> run
```

### 7c -- Science target(s)
```
ms_applycal(
    ms_path    = {FULL_MS},
    field      = {TARGET_FIELD},
    spw        = {ALL_SPW_WHOLE},
    gaintable  = {PRIORCALS} + ['{WORKDIR}/delay.K', '{WORKDIR}/bandpass.B', {FINAL_GAIN_TABLE}],
    gainfield  = [''] * len({PRIORCALS}) + ['', '', <nearest phase cal, or {FLUX_FIELD} on single-cal MS>],
    interp     = [''] * len({PRIORCALS}) + ['nearest,nearestflag', 'nearest', 'linear'],
    calwt      = False,
    applymode  = 'calflag',
    parang     = True,
    flagbackup = True,
    workdir    = {WORKDIR},
    execute    = False,
)  # -> run
```
Finish with C14 (`ms_workflow_status({FULL_MS}, workdir)`).

---

## Next stage

Once C14 passes:
- If `precal` passed the polarization feasibility gate (`pol_scope == on`, not restricted to Stokes I): Read `09-polcal-execution.md`.
- Continuum Stokes I imaging: check target spectrum (`13-postcal-rfi-flagging.md` if RFI fails `11-imaging.md` `T.spectrum`), then Read `11-imaging.md`.

---

## Visual inspection (standalone workflows)

In standalone interactive sessions that grant `ms_plot_caltable_library` (not
granted inside `calibrate-stage` / `bundles/calibrate.md`), render archive Bokeh
HTML dashboards after Step 5 (`C9`) before `applycal`:

```
ms_plot_caltable_library(
    caltable_paths = [
        '{WORKDIR}/initial_phase.G0',
        '{WORKDIR}/delay.K',
        '{WORKDIR}/bandpass.B',
        '{WORKDIR}/gain.G',
        {FINAL_GAIN_TABLE},      # omit duplicate if single-calibrator MS
    ],
    output_dir = '{WORKDIR}/plots',
)
```

Verify `n_error == 0`, then check each dashboard:
- `initial_phase.G0`: phase RMS `< 60 deg`; no single wild antenna.
- `delay.K`: delays within `+-30 ns`; both polarizations consistent; heatmap mostly unflagged.
- `bandpass.B`: smooth amplitude vs channel per SPW; edge roll-off normal; no mid-band spikes; parallel hands consistent within `~10%`.
- `gain.G`: flux-cal amplitudes steady in time (`solnorm=False` level need not equal `1.0`); phase-cal amplitudes on their own level; phase RMS `< 20 deg`.
- `gain.fluxscaled`: flux and phase-cal gain amplitudes comparable in scale.

---

## Why (background, no rules)

- **Field names vs IDs:** `split()` renumbers field IDs starting at 0; names survive unchanged.
- **`solint` choices:** G0 `'int'` removes fast phase decorrelation before B; K `'inf'`/`'scan'` fits one quasi-static delay; B `'inf'`/`'scan'` fits one bandpass per scan group; G `'inf'` preserves scan-level gain variation across all calibrators in one table.
- **`interp='nearest,nearestflag'` for K:** linear interpolation of delays produces scan-edge artifacts.
- **`interp='linear'` for target 7c vs `'nearest'` for cals 7a/7b:** targets sit between bracketing phase-cal scans and need temporal interpolation.
- **`parang=True` everywhere:** costs nothing and avoids redoing full calibration if polcal is added later.
- **Why restore flags before retrying `applycal` (`C13r`):** `applymode='calflag'` writes solution flags directly into `FLAG` and never unflags them on a second run; restoring the pre-applycal backup removes those flags so optional `calonly` inspection and manual `ms_flag_data` operate on clean state.
- **Why flag visibility data, not caltable solutions:** bad visibilities remain in the MS and bias downstream solves, while `calflag` still drops the target data without an MS flag-version audit record.
- **Why `gain.G` needs `>= 10` intervals for auto `rflag`:** with 2--3 scan solutions per antenna/field, `rflag` flags real gain points.
- **Why `~10x` low fluxscale on 1-Jy phase cals means `usescratch` collision:** mixing `setjy(usescratch=False)` with physical `MODEL_DATA` leaves the flux cal at 1 Jy default; pre-modeled cals (`setjy`/`setjy_polcal`) naturally report ratio `~1.0`.
- **Why `applymode='calflag'`:** `'calonly'` copies uncalibrated data into `CORRECTED_DATA` where solutions are flagged; `'calonly'` is strictly for interim inspection before manual flagging.
