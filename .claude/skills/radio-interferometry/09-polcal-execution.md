# 09 -- Polarisation Calibration Execution

## Purpose

Run the full-Stokes polarisation calibration sequence after Stokes I calibration
(skill 07) when the dataset passes the polarisation feasibility gate (`T.pol_scope`
in skill 10): verify polarized angle model -> cross-hand delay (`kcross.K`) ->
D-term leakage (`dterms.D`) -> absolute EVPA (`polangle.X`) -> full-Stokes
`applycal` with `parang=True` onto `{FULL_MS}`. "Polcal algorithm" decides every
branch in flat order. "Thresholds" holds every numeric limit once. Steps 1--5 are
exact MCP tool recipes.

---

## Polcal algorithm

Threshold names (`T.x`) are rows of "Thresholds" below.

```
L1.  ms_workflow_status({FULL_MS}, workdir, stokes='IQUV').
     Stop unless next_recommended_step in ("polcal", "applycal_pol_target"),
     OR (next_recommended_step == "applycal_target" with PARTIAL
     corrected_populated_target and non-empty all-list[int]
     uncalibrated_target_spws -- verified disjoint from {POL_SPW_WHOLE} at
     L2b), OR ("postcal_target_rfi"/"first_image" with "retry:" in args).
     Set {CAL_MS} = {WORKDIR}/calibrators.ms if calibrators_ms_present == True,
     else {FULL_MS}.
     Set {FINAL_GAIN_TABLE} = '{WORKDIR}/gain.fluxscaled' if
     fluxscale_required == True (or gain.fluxscaled exists on disk), else
     '{WORKDIR}/gain.G' (single-calibrator MS).
     If resuming before Step 5 (not a retry, and next_recommended_step ==
     "applycal_pol_target" or {'Kcross', 'Df'} <= set(polcal_solves_completed)):
     populate placeholders (L2, verifying L2b uncalibrated_target_spws), verify
     existing kcross.K (T.kcross) and dterms.D (T.dterms), then jump to L6
     (solve Xf if 'Xf' not in polcal_solves_completed, else verify polangle.X
     and build {POLTABLES}) before L7.

L2.  Placeholders and conditions (Pre-Call Provenance Gate -- NEVER guess from
     memory):
     L2a. ms_field_list({CAL_MS}) and ms_field_list({FULL_MS}) ->
          extract {FLUX_FIELD}, {CAL_FIELDS} (comma-separated distinct
          non-target calibrator names), {TARGET_FIELD} (mosaic: comma-separated
          mosaic_groups[].field_names, never group_name), and per-target
          nearest_phase_cal (else {FLUX_FIELD} on single-calibrator MS).
          Set {SOLVE_CHECK_FIELDS} = {TARGET_FIELD} if {CAL_MS} == {FULL_MS},
          else {CAL_FIELDS}.
     L2b. ms_spectral_window_list({CAL_MS}) -> filter active
          (has_data != False) 4-correlation full-Stokes SPWs containing
          cross-hands (RL/LR or XY/YX) intersected with explicit user spw:
          (if given, stripped of any :chan suffix) -> set strictly whole-SPW
          {POL_SPW_WHOLE}, {N_SPW}, {FEED_BASIS} ('circular' or 'linear'),
          and lookup table spw_id -> (spw_name, total_bw_hz). If
          {POL_SPW_WHOLE} is empty -> hard stop (no in-scope full-Stokes
          SPWs). If L1 had PARTIAL uncalibrated_target_spws, hard stop if
          any {POL_SPW_WHOLE} SPW appears in it. Record {N_SPW_TOTAL} =
          ms_spectral_window_list({FULL_MS}).n_spw only if multiband Kcross
          is used.
     L2c. ms_pol_cal_conditions({CAL_MS}, spw={POL_SPW_WHOLE}) -- enforce full feasibility gate:
          - Feed basis: require {FEED_BASIS} == 'circular'. On linear feeds
            (e.g. MeerKAT), CASA circular-basis Df+QU / Xf do not apply and
            linear-feed Xfparang+QU / PosAng is not yet supported -> HARD STOP
            (Stokes I only).
          - Angle & Kcross calibrator ({ANGLE_CAL_FIELD}, REQUIRED):
            * Require pol_angle_calibrator.available == True AND
              pol_angle_calibrator.category == 'A' AND
              pol_angle_calibrator.pol_angle_deg != null (not UNAVAILABLE in
              field_flags) AND pol_angle_calibrator.field_name in {CAL_FIELDS}
              (and matching explicit angle_cal: arg if passed).
            * If missing or invalid (e.g. angle_cal: none, no Category A angle
              standard, or 3C48 below 2.565 GHz [L-band] with UNAVAILABLE
              pol_angle_deg) -> HARD STOP (insufficient polcal calibrators --
              Stokes I only; Df-only / uncalibrated-EVPA paths are not
              supported).
            * Otherwise set {ANGLE_CAL_FIELD} = pol_angle_calibrator.field_name
              and {KCROSS_FIELD} = {ANGLE_CAL_FIELD} (always uses physical
              polarized MODEL_DATA; omit smodel). PA spread is IRRELEVANT to
              Xf. Note pol_angle_calibrator.variability_warning (with
              observation date vs flare date) if present.
          - Leakage calibrator ({LEAKAGE_CAL_FIELD}) and {DF_POLTYPE}
            (REQUIRED):
            poltype='Df' BEFORE Xf is valid ONLY on an unpolarized calibrator
            (effective_role_at_band == 'leakage_zero_pol', n_scans >= 1,
            Q=U=0). On ANY polarized calibrator ('unknown', 'known_pol', or
            'angle_known_pol' including {ANGLE_CAL_FIELD}), the uncalibrated
            instrumental R-L phase offset X_0 rotates observed (Q, U) relative
            to MODEL_DATA before Xf, so poltype='Df' dumps |e^{i X_0} - 1| * p
            directly into dterms.D. Every non-'leakage_zero_pol' calibrator
            solved before Xf MUST use poltype='Df+QU' with n_scans >= 3 and
            spin-2 mod-180 deg pa_spread_deg >= 30.0 (T.pa_coverage:
            pa_spread_deg = 0.5 * circular_span(2 * PA) in [0, 180) deg, max
            90 deg for 2 scans; equatorial mounts return 0.0 deg or
            UNAVAILABLE and are disqualified from Df+QU), solving
            simultaneously for D and the apparent instrumental-frame (Q', U').
            Surface any mount warnings and non-COMPLETE
            field_flags['leakage_calibrator.pa_spread_deg'] (PARTIAL
            mixed-equatorial; INFERRED non-standard rotating mount) as caveats
            in the summary.
            Select directly from leakage_cal_candidates (restricted to
            name in {CAL_FIELDS}) in strict priority order:
            1. effective_role_at_band == 'leakage_zero_pol' AND n_scans >= 1
               -> poltype = 'Df' (no PA coverage needed; if multiple tie,
               prefer is_identified_leakage_cal == True).
            2. Highest pa_spread_deg candidate with n_scans >= 3 AND
               pa_spread_deg >= 30.0 -> poltype = 'Df+QU' (apply T.pa_coverage
               caveats: 30..60 percent-level caveat, >= 60 clean).
            3. None matched (no zero-pol cal and best candidate has
               pa_spread_deg < 30.0, null, or n_scans < 3, e.g. equatorial
               mount) -> HARD STOP (insufficient PA coverage / leakage
               calibrator -- report Stokes I only).
            State any swap when chosen name != leakage_calibrator.source and
            reason in the summary.
     L2d. ms_verify_priorcals({CAL_MS}, workdir) -> {PRIORCALS}.
     L2e. ms_refant({CAL_MS}, field={KCROSS_FIELD}, spw={POL_SPW_WHOLE})
          (and on {LEAKAGE_CAL_FIELD} with spw={POL_SPW_WHOLE} if distinct) -> keep calibrate's refant (from gain.G in
          {WORKDIR}/stage_log.jsonl) whenever its flag_score > 0 (or null,
          not measured) on both fields; else pick the highest-ranked healthy antenna across both as
          {REFANT}.

L3.  Verify polarized model (Step 1):
     ms_verify_model({CAL_MS}, field={CAL_FIELDS}, spw={POL_SPW_WHOLE},
     polcal_fields={ANGLE_CAL_FIELD}). Check T.model:
     - Ordering / non-commutativity rule: MODEL_DATA is last-writer-wins per
       (field, spw) and usescratch cannot be mixed across an MS -- precal's
       Stokes-I setjy(usescratch=True) must run strictly before
       ms_setjy_polcal (never in parallel, and never plain setjy after
       ms_setjy_polcal on {ANGLE_CAL_FIELD}, which silently wipes its
       polarized model).
     - Tool raises ComputationError (MODEL_DATA absent, usescratch=False),
       OR cross_amp == null on {ANGLE_CAL_FIELD}, OR {FLUX_FIELD} is pinned
       at MODEL=1 Jy default -> HARD STOP before calling ms_setjy_polcal
       (full precal/calibration with consistent usescratch=True is required).
     - {ANGLE_CAL_FIELD} per_field entry has unpolarized_spws == [] ->
       proceed to L4 (do NOT re-run ms_setjy_polcal).
     - Cross-hands missing/zero on {ANGLE_CAL_FIELD} while {FLUX_FIELD}
       already has physical MODEL_DATA -> run ms_setjy_polcal({CAL_MS},
       field={ANGLE_CAL_FIELD}, workdir={WORKDIR}, spw={POL_SPW_WHOLE},
       execute=False) -> run, verify with ms_verify_model(...,
       spw={POL_SPW_WHOLE}), then HARD STOP (report that full calibration
       must be redone against the updated polarized MODEL_DATA).
     - Distinct angle cal note: if {ANGLE_CAL_FIELD} differs from the bandpass
       calibrator, precal ran initial bandpass and residual rflag strictly on
       the bandpass calibrator (running them on uncalibrated {ANGLE_CAL_FIELD}
       flags ~90% of it), so inspect L4c kcross.K closely for narrowband RFI
       SPWs on {ANGLE_CAL_FIELD}.

L4.  Cross-hand delay Kcross (Step 2):
     ms_gaincal(KCROSS) -> run; ms_calsol_stats('{WORKDIR}/kcross.K',
     workdir={WORKDIR}). Check T.kcross:
     L4a. Solution validity: delay_abs_max_ns == null OR
          active_flagged_frac == null OR active_flagged_frac >= 0.30 ->
          hard stop (do not proceed to L5/L7).
     L4b. If {N_SPW} == 1: record delay_abs_max_ns and delay_median_ns; skip
          cross-SPW comparison.
     L4c. If {N_SPW} >= 2: compute cross-SPW coherence and per-baseband jump
          check via python -c over spw_ids[si] looking up (spw_name,
          total_bw_hz) by spw_id == spw_ids[si] (pool by baseband token in
          spw_name e.g. A0C0 vs B0D1, else all SPWs; m_i = median of non-None
          entries in delay_median_ns[si], skipping SPWs with no non-None
          entries; bw_ghz = total_bw_hz * 1e-9):
          - Flag SPW spw_ids[si] when
            |m_i - med_m| * bw_ghz > 0.25 AND |m_i - med_m| > 5 * mad_m
            via ms_flag_caltable('{WORKDIR}/kcross.K', workdir={WORKDIR},
            mode='manual', spw='<bad_spw>',
            reason='cross-SPW kcross phase-turn outlier (>0.25 cycles and >5*MAD)',
            execute=True) BEFORE L5, then re-check L4a.
          - If mad_m * bw_ghz >= 0.10 across a baseband -> note array-wide
            cross-SPW incoherence in caveats (do not autoflag kcross.K).
     Default combine='scan' (per-SPW, no spwmap). Use combine='scan,spw' ONLY
     as a deliberate VLA multiband choice, in which case pass spwmap with
     [kcross_spw_id] * {N_SPW_TOTAL} where kcross_spw_id =
     ms_calsol_stats('{WORKDIR}/kcross.K').spw_ids[0] (NOT min(polcal_spw)
     and NOT [0] * N) in the kcross.K slot (and [] elsewhere) of L5, L6, L7.

L5.  D-term leakage Df / Df+QU (Step 3):
     ms_polcal(dterms.D, field={LEAKAGE_CAL_FIELD}, spw={POL_SPW_WHOLE},
     poltype={DF_POLTYPE}) -> run.
     Auto-flag outlier solutions:
     ms_flag_caltable('{WORKDIR}/dterms.D', workdir={WORKDIR}, sigma=5.0,
     execute=True).
     Inspect: ms_calsol_stats('{WORKDIR}/dterms.D', workdir={WORKDIR}).
     Check T.dterms (ordered):
     L5a. Per-antenna check: for each ant_names[i] where amp_mean[i] != null
          AND amp_mean[i] > 0.20 (20% leakage) -> flag via
          ms_flag_caltable('{WORKDIR}/dterms.D', workdir={WORKDIR},
          mode='manual', antenna='<ant_names[i]>',
          reason='D-term amp_mean > 20%', execute=True), then re-run
          ms_calsol_stats('{WORKDIR}/dterms.D', workdir={WORKDIR}).
     L5b. Solution validity: amp_median == null OR active_flagged_frac ==
          null OR active_flagged_frac >= 0.30 OR newly lost antennas beyond
          calibrate > max(3, int(0.15 * n_antennas)) -> hard stop (do not
          applycal).
     L5c. Table-wide scalar data.amp_median (median of unflagged |CPARAM|):
          - > 0.10 -> hard stop and report (elevated array-wide D-terms).
          - 0.05..0.10 -> proceed with caveat.
          - < 0.05 -> clean.
     L5d. When {DF_POLTYPE} == 'Df+QU': Read {WORKDIR}/polcal_dterms_D.py.log
          (CASA log; not reported by ms_calsol_stats) to sanity-check
          recovered per-SPW (Q', U') -- roughly noise-like on an unpolarized
          source or smooth/coherent across frequency on a polarized source;
          erratic scatter indicates thin PA coverage or a bad kcross.K prior.
     Record outliers.amp_outliers_n_antennas and amp_outliers_by_antenna.

L6.  Position angle Xf (Step 4, always runs):
     If 'Xf' not in polcal_solves_completed (or retry): ms_polcal(polangle.X,
     field={ANGLE_CAL_FIELD}, spw={POL_SPW_WHOLE}, poltype='Xf') -> run.
     Inspect ms_calsol_stats('{WORKDIR}/polangle.X', workdir={WORKDIR}).
     Check T.xf: amp_median == null OR active_flagged_frac == null OR
     active_flagged_frac >= 0.30 -> hard stop. Report active_flagged_frac and
     channel scatter phase_rms_deg (phase_mean_deg is the arbitrary
     [-180, +180] deg instrumental R-L receiver phase offset -- NEVER gate
     phase_mean_deg near 0 deg; sky EVPA residual on the calibrated/imaged
     angle cal should be < 5 deg -- > 10 deg indicates a wrong polangle[0]
     model in radians, unmodeled ionospheric Faraday rotation especially at
     L-band, or source variability e.g. 3C138).
     Set {POLTABLES} = ['{WORKDIR}/kcross.K', '{WORKDIR}/dterms.D',
     '{WORKDIR}/polangle.X'], {POLFIELD} = ['', '', ''], {POLINTERP} =
     ['nearest', 'nearest', 'nearest'].

L7.  Apply full-Stokes calibration to {FULL_MS} (Step 5):
     Every call writes to {FULL_MS} with spw={POL_SPW_WHOLE}, parang=True,
     calwt=False, applymode='calflag', and {FINAL_GAIN_TABLE} (gain.fluxscaled
     when present, else gain.G on single-cal MS).
     L7a. Calibrators (Step 5a): for each distinct <cal> in {CAL_FIELDS} (one
          call each, gainfield=<cal>, interp='nearest' on gain table;
          flagbackup=True on first call, flagbackup=False on remaining cals) ->
          run.
     L7b. Science target(s) (Step 5b): for each target (or mosaic group sharing
          one gain calibrator: nearest_phase_cal if non-null else {FLUX_FIELD};
          interp='linear' on gain table; flagbackup=True on first 5b call,
          flagbackup=False on any additional target calls) -> run.

L8.  Completion check: ms_workflow_status({FULL_MS}, workdir, stokes='IQUV').
     Check T.done -> fail: hard stop.
     Done: report per-step tables, kcross delay_abs_max_ns and per-SPW
     delay_median_ns, dterms amp_median and outlier antennas, solved leakage
     cal name/poltype/pa_spread_deg, Xf status (and any variability_warning),
     pol-apply confirmation, and hand-off for postcal / IQUV imaging.
```

Side rules:
- Pass field **names**, never numeric IDs, to every `field`, `polcal_fields`,
  `target_fields`, and `gainfield` argument.
- Always pass explicit `gainfield=[..., <solve_field>, ...]` in the `gain.G`
  slot of `ms_gaincal(KCROSS)` and `ms_polcal(Df/Df+QU/Xf)` -- never `''`.
- Never pass `parang=False` in any polcal solve or `applycal`.
- Never transfer one calibrator's gains onto another calibrator in `L7a`, and
  never leave `gainfield=''` on `{FINAL_GAIN_TABLE}`.
- Never gate `Xf` on parallactic-angle coverage, and never gate `polangle.X`
  `phase_mean_deg` near `0 deg`.
- Never autoflag `kcross.K` (`mode='manual'` on single-SPW outliers only) or
  `polangle.X`.
- Pass `workdir={WORKDIR}, execute=True` on every `ms_flag_caltable` call
  (executes in-process; do NOT re-run its `script_path` via `run-step.sh`).
- Before every modifying call, record a one-line Pre-Call Provenance Gate check
  (`parameter | tool_name -> exact_returned_value | value_to_pass`) quoting
  `ms_pol_cal_conditions` verbatim (including any chosen
  `leakage_cal_candidates` entry).
- Never import or run `casatasks` or `casatools` directly in bash. Run every
  `execute=False` generated script via `run-step.sh --wait 240` until
  `status=done` (`rc=0`).
- Before editing or debugging a manual `setjy` polarization model, Read
  `09b-polcal-reference.md` (or `../09b-polcal-reference.md` from
  `bundles/polcal.md`).

---

## Thresholds

| Name | Limit |
|---|---|
| `T.pa_coverage` | `Df+QU` (`{FEED_BASIS} == 'circular'` only; any non-`leakage_zero_pol` calibrator solved before `Xf`): spin-2 mod-180° `pa_spread_deg = 0.5 * circular_span(2 * PA)` in `[0, 180) deg` (max `90 deg` for 2 scans; equatorial mounts return `0.0 deg` / `UNAVAILABLE` -> disqualified): `>= 60` well conditioned; `30..60` usable (percent-level caveat); `< 30`, `null`, or `n_scans < 3` infeasible / degenerate (hard stop -> Stokes I only). Surface `PARTIAL`/`INFERRED` mount flags & warnings as caveats. `Df` (`leakage_zero_pol >= 1` scan) and `Xf` (`{FEED_BASIS} == 'circular'` only) do NOT require PA coverage |
| `T.model` | `MODEL_DATA` present, `{FLUX_FIELD}` not pinned at 1 Jy default, and `{ANGLE_CAL_FIELD}` `cross_amp != null` with `unpolarized_spws == []` (precal Stokes-I `setjy(usescratch=True)` strictly before `ms_setjy_polcal`, never parallel or reversed) |
| `T.kcross` | Solution validity: `delay_abs_max_ns != null` and `active_flagged_frac != null` and `active_flagged_frac < 0.30` (else hard stop). Cross-SPW (`{N_SPW} >= 2`): per-baseband `mad_m * bw_ghz < 0.10` cycles (warn if `>= 0.10`); single-SPW outlier: `|m_i - med_m| * bw_ghz > 0.25` AND `|m_i - med_m| > 5 * mad_m` -> flag SPW via `ms_flag_caltable(mode='manual', execute=True)` before `L5` |
| `T.dterms` | Post-`ms_flag_caltable(sigma=5.0, execute=True)`: per-antenna `amp_mean[i] > 0.20` -> flag antenna manually (`execute=True`) and re-check; validity: `amp_median != null`, `active_flagged_frac != null`, `active_flagged_frac < 0.30`, newly lost antennas `<= max(3, int(0.15 * n_antennas))` beyond already-dead antennas from `calibrate` (else hard stop); scalar `data.amp_median`: `< 0.05` clean, `0.05..0.10` caveat, `> 0.10` hard stop; `Df+QU`: sanity-check `(Q', U')` in `{WORKDIR}/polcal_dterms_D.py.log` |
| `T.xf` | Required (`{FEED_BASIS} == 'circular'`, Category A `{ANGLE_CAL_FIELD}` with `pol_angle_deg != null`, independent of PA coverage); validity: `amp_median != null`, `active_flagged_frac != null`, and `active_flagged_frac < 0.30` (else hard stop); report `active_flagged_frac` and `phase_rms_deg` (never gate `phase_mean_deg` near `0 deg`; sky EVPA residual `< 5 deg` expected, `> 10 deg` check `polangle[0]` / L-band RM / source variability) |
| `T.done` | `ms_workflow_status({FULL_MS}, workdir, stokes='IQUV')`: `polcal_solves_completed` holds `'Kcross'`, `'Df'`, `'Xf'`, AND either full coverage (`pol_applied_target == True`, `next_recommended_step in ('postcal_target_rfi', 'first_image', 'selfcal_or_done')`) OR partial `{POL_SPW_WHOLE}` with `next_recommended_step` past `'delay_bandpass_gain'` (not `'probe_failed_*'`), `pol_applied_target` `True` or `PARTIAL` (non-empty all-`list[int]` `uncalibrated_pol_target_spws` disjoint from `{POL_SPW_WHOLE}`), and if `next_recommended_step == 'applycal_target'` also `corrected_populated_target` `PARTIAL` with non-empty all-`list[int]` `uncalibrated_target_spws` disjoint from `{POL_SPW_WHOLE}` |

---

## Placeholder reference

| Placeholder | Source tool / arg | What to extract |
|---|---|---|
| `{FULL_MS}` | provided | full MS path (receives all Step 5 applies) |
| `{CAL_MS}` | L1 (`ms_workflow_status`) | `{WORKDIR}/calibrators.ms` if `calibrators_ms_present == True`, else `{FULL_MS}` |
| `{WORKDIR}` | provided | output directory for caltables and scripts |
| `{FLUX_FIELD}`, `{CAL_FIELDS}` | L2a (`ms_field_list({CAL_MS})`) | primary flux cal and comma-separated distinct non-target calibrator names |
| `{TARGET_FIELD}` | L2a (`ms_field_list({FULL_MS})`) | science target field names (mosaic: `mosaic_groups[].field_names`) |
| `{SOLVE_CHECK_FIELDS}` | L2a | `{TARGET_FIELD}` if `{CAL_MS} == {FULL_MS}`, else `{CAL_FIELDS}` |
| `{POL_SPW_WHOLE}`, `{N_SPW}`, `{FEED_BASIS}` | L2b (`ms_spectral_window_list({CAL_MS})`) | active (`has_data != False`) 4-correlation full-Stokes SPWs intersected with user `spw:` (stripped of `:chan`; whole-SPW IDs only), count, and `'circular'` / `'linear'` |
| `{ANGLE_CAL_FIELD}` | L2c (`angle_cal:` arg or `ms_pol_cal_conditions`) | required Category A EVPA angle calibrator name (`pol_angle_deg != null`) |
| `{LEAKAGE_CAL_FIELD}`, `{DF_POLTYPE}` | L2c (`ms_pol_cal_conditions`) | leakage cal field name and `'Df'` or `'Df+QU'` |
| `{KCROSS_FIELD}` | L2c | `{ANGLE_CAL_FIELD}` (always uses physical polarized `MODEL_DATA`; omit `smodel`) |
| `{PRIORCALS}` | L2d (`ms_verify_priorcals({CAL_MS}, workdir)`) | `priorcals_list` |
| `{FINAL_GAIN_TABLE}` | L1 | `'{WORKDIR}/gain.fluxscaled'` when present, else `'{WORKDIR}/gain.G'` |
| `{REFANT}` | L2e (`stage_log.jsonl` + `ms_refant`) | healthy reference antenna across `{KCROSS_FIELD}` and `{LEAKAGE_CAL_FIELD}` |
| `{POLTABLES}`, `{POLFIELD}`, `{POLINTERP}` | L6 | `['{WORKDIR}/kcross.K', '{WORKDIR}/dterms.D', '{WORKDIR}/polangle.X']`, matching `''` and `'nearest'` lists |

---

## Step 1 -- Verify polarized calibrator model (L3)

```
ms_verify_model(
    ms_path       = {CAL_MS},
    field         = {CAL_FIELDS},
    spw           = {POL_SPW_WHOLE},
    polcal_fields = {ANGLE_CAL_FIELD},
)
# Only if physical MODEL_DATA exists on {FLUX_FIELD} but cross-hands are missing on {ANGLE_CAL_FIELD}
# (never run plain Stokes-I setjy in parallel with or after ms_setjy_polcal on {ANGLE_CAL_FIELD}):
ms_setjy_polcal(
    ms_path = {CAL_MS},
    field   = {ANGLE_CAL_FIELD},
    workdir = {WORKDIR},
    spw     = {POL_SPW_WHOLE},
    execute = False,
)  # -> run, verify with ms_verify_model(..., spw={POL_SPW_WHOLE}), then HARD STOP to redo calibration
```

---

## Step 2 -- Cross-hand delay Kcross (L4)

```
ms_gaincal(
    ms_path       = {CAL_MS},
    field         = {KCROSS_FIELD},
    spw           = {POL_SPW_WHOLE},
    caltable      = '{WORKDIR}/kcross.K',
    gaintype      = 'KCROSS',
    solint        = 'inf',
    combine       = 'scan',
    refant        = {REFANT},
    gaintable     = {PRIORCALS} + ['{WORKDIR}/delay.K', '{WORKDIR}/bandpass.B', '{WORKDIR}/gain.G'],
    gainfield     = [''] * len({PRIORCALS}) + ['', '', {KCROSS_FIELD}],
    interp        = [''] * len({PRIORCALS}) + ['nearest,nearestflag', 'nearest', 'nearest'],
    parang        = True,
    target_fields = {SOLVE_CHECK_FIELDS},
    workdir       = {WORKDIR},
    execute       = False,
)  # -> run; ms_calsol_stats('{WORKDIR}/kcross.K', workdir={WORKDIR})
# Flag any single-SPW outlier (T.kcross) in-process:
ms_flag_caltable(
    caltable_path = '{WORKDIR}/kcross.K',
    workdir       = {WORKDIR},
    mode          = 'manual',
    spw           = '<bad_spw>',
    reason        = 'cross-SPW kcross phase-turn outlier (>0.25 cycles and >5*MAD)',
    execute       = True,
)
```

---

## Step 3 -- D-term leakage calibration Df / Df+QU (L5)

```
ms_polcal(
    ms_path       = {CAL_MS},
    field         = {LEAKAGE_CAL_FIELD},
    spw           = {POL_SPW_WHOLE},
    caltable      = '{WORKDIR}/dterms.D',
    poltype       = {DF_POLTYPE},
    solint        = 'inf',
    combine       = 'scan',
    refant        = {REFANT},
    gaintable     = {PRIORCALS} + ['{WORKDIR}/delay.K', '{WORKDIR}/bandpass.B', '{WORKDIR}/gain.G', '{WORKDIR}/kcross.K'],
    gainfield     = [''] * len({PRIORCALS}) + ['', '', {LEAKAGE_CAL_FIELD}, ''],
    interp        = [''] * len({PRIORCALS}) + ['nearest,nearestflag', 'nearest', 'nearest', 'nearest'],
    parang        = True,
    target_fields = {SOLVE_CHECK_FIELDS},
    workdir       = {WORKDIR},
    execute       = False,
)  # -> run
ms_flag_caltable(caltable_path='{WORKDIR}/dterms.D', workdir={WORKDIR}, sigma=5.0, execute=True)
ms_calsol_stats(caltable_path='{WORKDIR}/dterms.D', workdir={WORKDIR})
# If any antenna has amp_mean[i] > 0.20 (T.dterms):
ms_flag_caltable(
    caltable_path = '{WORKDIR}/dterms.D',
    workdir       = {WORKDIR},
    mode          = 'manual',
    antenna       = '<ant_names[i]>',
    reason        = 'D-term amp_mean > 20%',
    execute       = True,
)  # then re-run ms_calsol_stats('{WORKDIR}/dterms.D', workdir={WORKDIR})
```

---

## Step 4 -- Position angle calibration Xf (L6)

```
ms_polcal(
    ms_path       = {CAL_MS},
    field         = {ANGLE_CAL_FIELD},
    spw           = {POL_SPW_WHOLE},
    caltable      = '{WORKDIR}/polangle.X',
    poltype       = 'Xf',
    solint        = 'inf',
    combine       = 'scan',
    refant        = {REFANT},
    gaintable     = {PRIORCALS} + ['{WORKDIR}/delay.K', '{WORKDIR}/bandpass.B', '{WORKDIR}/gain.G', '{WORKDIR}/kcross.K', '{WORKDIR}/dterms.D'],
    gainfield     = [''] * len({PRIORCALS}) + ['', '', {ANGLE_CAL_FIELD}, '', ''],
    interp        = [''] * len({PRIORCALS}) + ['nearest,nearestflag', 'nearest', 'nearest', 'nearest', 'nearest'],
    parang        = True,
    target_fields = {SOLVE_CHECK_FIELDS},
    workdir       = {WORKDIR},
    execute       = False,
)  # -> run; ms_calsol_stats('{WORKDIR}/polangle.X', workdir={WORKDIR})
```

---

## Step 5 -- Apply full-Stokes calibration to {FULL_MS} (L7)

If `kcross.K` used multiband `combine='scan,spw'`, pass `spwmap` with `[kcross_spw_id] * {N_SPW_TOTAL}` (`L4`) in the `kcross.K` slot (and `[]` elsewhere) in Steps 3--5.

### 5a -- EVERY calibrator `<cal>` in `{CAL_FIELDS}` (one call each)
```
ms_applycal(
    ms_path    = {FULL_MS},
    field      = <cal>,
    spw        = {POL_SPW_WHOLE},
    gaintable  = {PRIORCALS} + ['{WORKDIR}/delay.K', '{WORKDIR}/bandpass.B', {FINAL_GAIN_TABLE}] + {POLTABLES},
    gainfield  = [''] * len({PRIORCALS}) + ['', '', <cal>] + {POLFIELD},
    interp     = [''] * len({PRIORCALS}) + ['nearest,nearestflag', 'nearest', 'nearest'] + {POLINTERP},
    parang     = True,
    calwt      = False,
    applymode  = 'calflag',
    flagbackup = True,      # True on first 5a call; False on remaining calibrators
    workdir    = {WORKDIR},
    execute    = False,
)  # -> run
```

### 5b -- Science target(s)
```
ms_applycal(
    ms_path    = {FULL_MS},
    field      = {TARGET_FIELD},
    spw        = {POL_SPW_WHOLE},
    gaintable  = {PRIORCALS} + ['{WORKDIR}/delay.K', '{WORKDIR}/bandpass.B', {FINAL_GAIN_TABLE}] + {POLTABLES},
    gainfield  = [''] * len({PRIORCALS}) + ['', '', <nearest phase cal, or {FLUX_FIELD} on single-cal MS>] + {POLFIELD},
    interp     = [''] * len({PRIORCALS}) + ['nearest,nearestflag', 'nearest', 'linear'] + {POLINTERP},
    parang     = True,
    calwt      = False,
    applymode  = 'calflag',
    flagbackup = True,      # True on first 5b call; False on additional target calls
    workdir    = {WORKDIR},
    execute    = False,
)  # -> run
```
Finish with L8 (`ms_workflow_status({FULL_MS}, workdir, stokes='IQUV')`).

---

## Next stage

Once L8 passes:
- Check continuum target spectrum (`13-postcal-rfi-flagging.md` if RFI fails `11-imaging.md` `T.spectrum`), then Read `11-imaging.md` (Stokes I imaging and selfcal before final Stokes `IQUV` continuum imaging).

---

## Why (background, no rules)

- **Why RIME table order matters:** cross-hand delay (`Kcross`) must be solved and applied before D-terms (`Df`), and D-terms before position angle (`Xf`); reversing order aliases cross-hand delay into D-terms.
- **Why `smodel` is omitted with physical polarized `MODEL_DATA`:** hardcoding `smodel=[1,0,1,0]` hits a zero-signal null on linear feeds (`XX/XY/YX/YY`) near `psi = +-45 deg`; using `ms_setjy_polcal`'s `(I, Q, U)` model with `parang=True` avoids the null.
- **Why `usescratch` cannot be mixed:** creating physical `MODEL_DATA` via `ms_setjy_polcal` causes CASA to read `MODEL_DATA` for all fields, leaving any virtual-model flux calibrator at 1 Jy default.
- **Why `Df` before `Xf` requires an unpolarized (`leakage_zero_pol`) calibrator:** before `polangle.X` (`Xf`) removes the arbitrary instrumental R-L phase offset `X_0`, observed cross-hands on any polarized source carry `e^{i X_0} (Q + iU)` while `MODEL_DATA` carries `(Q + iU)` (or `0` for unmodeled sources). Running `poltype='Df'` on a polarized source before `Xf` dumps `|e^{i X_0} - 1| * p` directly into `dterms.D`. Only zero-pol sources (`Q = U = 0`, e.g. 3C84 where `< 1%`, 3C147 `< 10 GHz`, OQ208, J0713+4349, J2355+4950) are immune to `X_0`; any polarized source solved before `Xf` requires `poltype='Df+QU'` with real PA coverage (`n_scans >= 3`, `pa_spread_deg >= 30 deg`) to separate `D` from the apparent instrumental-frame `(Q', U')`.
- **Why `polangle.X` `phase_mean_deg` is not an EVPA residual:** `Xf` solves the arbitrary `[-180, +180]` deg instrumental R-L receiver phase offset on `refant`; sky EVPA residual (`< 5 deg` expected, `> 10 deg` suspect) is not measured directly by `ms_calsol_stats`.
- **Why `gain.fluxscaled` is used in Step 5 instead of `gain.G`:** on multi-calibrator MSs, `gain.G` carries unscaled phase-calibrator amplitudes; Steps 2--4 may use `gain.G` as a prior, while final `applycal` uses `{FINAL_GAIN_TABLE}`.
- **Why `gainfield=<solve_field>` on `gain.G` in Steps 2--4:** leaving `gainfield=''` lets CASA interpolate another calibrator's gains across flagged scans/SPWs.
- **Why `per-SPW` vs `multiband` Kcross:** `combine='scan,spw'` is VLA-specific and requires `spwmap=[kcross_spw_id]*N_SPW_TOTAL` (`kcross_spw_id = ms_calsol_stats('kcross.K').spw_ids[0]`) everywhere downstream; `combine='scan'` is telescope-general and needs no `spwmap`.
- **Setjy polynomial conventions:** see `09b-polcal-reference.md` (Stokes I `spix` is a log-exponent power law; `polindex`/`polangle` are ascending linear Taylor polynomials about `reffreq`, per-band).
