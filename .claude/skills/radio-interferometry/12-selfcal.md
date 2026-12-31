# 12 -- Single-Pass Phase Self-Calibration

## Purpose

Run ONE round of phase-only self-calibration (`pcal1.g`) against the target's
`MODEL_DATA` after first-pass Stokes I imaging (`11-imaging.md`), re-image with
identical imaging parameters (`<prefix>_sc1`), and compare before vs after
metrics (rolling back cleanly if selfcal fails to converge or degrades the
image). Never iterate automatically (multi-round / amplitude+phase selfcal is
out of scope). "Selfcal algorithm" decides every step. "Thresholds" holds every
limit, once. The Step sections after them are recipes: how to call each tool.

---

## Selfcal algorithm

Threshold names (`T.x`) are rows of "Thresholds" below. Placeholders (`{X}`)
are rows of "Placeholder reference" below.

```
S1.  Verify prerequisites and extract prior state (Step 1):
     - If imagename= argument is missing -> hard stop. Normalize {IMAGENAME}:
       strip any trailing .image* / .pbcor* suffix, and prepend '{WORKDIR}/'
       whenever imagename= is a bare or relative prefix not already inside
       {WORKDIR}.
     - Call ms_field_list({VIS}) -> map all field names <-> integer field_ids
       and note all OBSERVE_TARGET fields on {VIS}.
     - Read {WORKDIR}/stage_log.jsonl:
       * Find the latest tclean entry whose product matches {IMAGENAME}.image
         or {IMAGENAME}.image.tt0 -> extract its exact params dict
         ({TCLEAN_PARAMS}), script_path ({TCLEAN_SCRIPT}), and set
         {IS_MTMFS} = (deconvolver == 'mtmfs' and (nterms is None or
         nterms > 1)). If absent or image missing on disk -> hard stop.
       * Resolve {TARGET_FIELD} from {TCLEAN_PARAMS}.field via ms_field_list
         to explicit comma-separated target field names (never numeric IDs,
         never wildcards, never mosaic group_name) and their integer field_ids.
       * Check T.prereq model provenance: {TCLEAN_PARAMS}.ms_path must resolve
         to {VIS} (catches passing original {VIS} when 11-imaging.md A13
         imaged target_peeled.ms), {TCLEAN_PARAMS}.savemodel must be
         'modelcolumn', AND no subsequent tclean entry on {VIS} covering
         {TARGET_FIELD} may have savemodel == 'modelcolumn' (guards against a
         rejected Phase C pass leaving stale MODEL_DATA behind a kept Phase B
         image). Also hard-stop if stage_log.jsonl records ms_casa_task:uvsub
         on {VIS} (A13 peeling leaves peeled visibilities in CORRECTED_DATA
         while DATA remains unpeeled; gaincal/applycal read DATA and would
         un-peel CORRECTED_DATA -- split CORRECTED_DATA to a new DATA-only MS
         first if selfcal is wanted). If failed -> hard stop.
       * Scan the latest pre-selfcal batch of completed applymode='calflag' /
         'calflagstrict' applycal entries on {VIS} covering {TARGET_FIELD}
         (excluding pcal1.g and unity.g; stop at any pre-selfcal applycal-type
         flagmanager(mode='restore') such as 07 C13r, while ignoring a crashed
         S6 flagmanager(mode='restore') after pcal1.g):
         - Extract {BASE_SPW} = union of SPWs across those entries
           (measurement.spw or params.spw or '', treating '*' as ''; '' if any
           entry covers all SPWs), and {I_GAINTABLE}, {I_GAINFIELD},
           {I_INTERP}, {I_SPWMAP} (= params.spwmap or []) = the shared
           Stokes-I base stack (with any kcross.K / dterms.D / polangle.X and
           aligned entries stripped). If the pointings in {TARGET_FIELD} do NOT
           share one single Stokes-I prior applycal stack (e.g. separate
           phase-calibrator groups), hard stop and selfcal each phase-cal group
           separately.
         - Extract {POL_BASE_SPW} = union of SPWs across those entries whose
           measurement.pol_types holds Kcross, Df, Xf ('' if all-SPW, 'none'
           if no pol applycal exists) and {BASE_POL_TYPES} (=
           measurement.pol_types from the latest pol applycal, else []).
         - Also note any other OBSERVE_TARGET fields on {VIS} with completed
           pre-selfcal calflag/calflagstrict applycal (excluding pcal1.g /
           unity.g) as {OTHER_APPLIED_TARGETS}, recording each target's pre-S4
           Stokes-I stack/SPW plus (if any) pol stack/SPW for rollback.
       * Detect pre-calibrated DATA-only split MS: {IS_PRECAL_SPLIT} = True
         iff {TCLEAN_PARAMS}.datacolumn == 'data' AND stage_log.jsonl has no
         prior pre-selfcal applycal (excluding pcal1.g / unity.g) / preflag /
         calibrate entries on {VIS}.
       * Find the gain.G gaincal entry (if present) -> note prior refant
         ({PRIOR_REFANT}).
     - Set {SPW} = explicit spw: argument if given, else {TCLEAN_PARAMS}.spw,
       stripped of any :chan suffix (whole-SPW syntax or ''). If {BASE_SPW}
       is non-empty and {SPW} is non-empty with any SPW outside {BASE_SPW} ->
       hard stop (S2 also enforces {GAINCAL_SPW} <= {BASE_SPW} when {SPW} ==
       ''). Set {PB_LEVEL} = explicit pb_level / pbmask (default 0.1).
     - Resolve {POL_TABLES} and {PARANG}:
       * If {IS_PRECAL_SPLIT}: set {I_GAINTABLE} = {BASE_GAINTABLE} = [],
         {I_GAINFIELD} = {BASE_GAINFIELD} = [], {I_INTERP} = {BASE_INTERP} =
         [], {I_SPWMAP} = {BASE_SPWMAP} = [], {BASE_SPW} = '', {POL_BASE_SPW}
         = 'none', {POL_TABLES} = [], {PARANG} = False.
       * Else: set {PARANG} = True. If pol_tables: arg is supplied, set
         {POL_TABLES} to those paths in order [kcross.K, dterms.D, polangle.X];
         else keep any pol tables from the active pol applycal. Build
         {BASE_GAINTABLE} = {I_GAINTABLE} + {POL_TABLES} (deduplicated once),
         appending gainfield='', interp='nearest', and aligned spwmap
         (preserving any multiband kcross.K spwmap = [kcross_spw_id] * n_spw
         from stage_log.jsonl, [] for per-SPW tables, or empty [] if all
         tables are per-SPW). Verify every table in {BASE_GAINTABLE} exists on
         disk.
     - Call ms_spectral_window_list({VIS}) (reused in S2) -> set
       {POL_SPW_SCOPE} = active (has_data != False) 4-corr full-Stokes SPWs
       (cross-hands RL/LR or XY/YX) intersected with ({SPW} or {BASE_SPW})
       when non-empty.
     - Recover any crashed prior S4--S6 attempt on {VIS} BEFORE calling
       ms_workflow_status (inspect the latest applycal or
       ms_casa_task:flagmanager(mode='restore') entry on {VIS}):
       * If that latest entry is an applycal containing pcal1.g -> run full S6
         Rollback Steps 1--3 (quarantine stray {IMAGENAME}_sc1.*, restore
         pre-S4 applycal_* flagbackup, AND re-apply pre-S4 stacks / unity.g
         to restore CORRECTED_DATA and target coverage).
       * Else if that latest entry is flagmanager(mode='restore') (mid-rollback
         crash before Step 3) -> quarantine any stray {IMAGENAME}_sc1.* and run
         S6 Rollback Step 3 (ms_applycal).
     - Call ms_workflow_status({VIS}, {WORKDIR}, stokes='IQUV' if
       ({POL_TABLES} or {BASE_POL_TYPES}) else 'I'):
       * Set {CAL_MS} = '{WORKDIR}/calibrators.ms' if
         calibrators_ms_present == True, else {VIS}.
       * Check T.prereq (full coverage, or verified PARTIAL partial-SPW
         coverage on ({SPW} or {BASE_SPW}) and when IQUV on ({POL_SPW_SCOPE}
         or {POL_BASE_SPW}) with {POL_BASE_SPW} != 'none', or 'tclean' in
         stages_completed on {IS_PRECAL_SPLIT}). If failed -> hard stop.
     - If not {IS_PRECAL_SPLIT}: call ms_verify_priorcals({CAL_MS}, {WORKDIR})
       -> record {PRIORCALS} and verify it matches the prefix of
       {BASE_GAINTABLE}.
     - Call ms_verify_model({VIS}, field={TARGET_FIELD}, spw=({SPW} or
       {BASE_SPW})) -> check T.prereq:
       * Every target field must be listed in per_field[] with no note saying
         'pinned at MODEL=1 Jy default' ('outside plausible band' alone is
         fine for a faint target). Quantitative override for a genuine ~1 Jy
         compact target: ONLY override a 'pinned at MODEL=1 Jy default' note
         when stage_log.jsonl confirms {TCLEAN_PARAMS}.savemodel ==
         'modelcolumn' for {IMAGENAME} on {VIS} AND (abs(par_amp - 1.0) >
         1e-5 OR par_amp_std > 1e-5 OR par_phase_rms > 1e-3).
       * Single pointing: status != 'UNAVAILABLE'. Multi-pointing mosaic
         (>= 2 target fields): at least one target field has status !=
         'UNAVAILABLE'. Set {SOLVE_TARGET_FIELD} to the comma-separated target
         fields with status != 'UNAVAILABLE' (excludes source-free mosaic
         pointings with MODEL_DATA == 0+0j so pcal1.g has no 100%-flagged scan
         rows). If failed -> hard stop.

S2.  Assess whether selfcal is warranted (Step 2):
     - Whenever supplied first-pass stats omit ANY of dynamic_range,
       flat_noise_peak_jy, flat_noise_min_jy, sigma_res
       (residual_out_mask_rms_jy else residual_rms_jy), or
       model_neg_to_pos_flux_ratio, call ms_image_stats on {FIRST_PBCOR}
       (with {FIRST_PSF}, pb_level={PB_LEVEL}). Record {DR_BEFORE},
       {RES_DR_BEFORE}, {RMS_BEFORE}, {RES_RMS_BEFORE}, {SIGMA_RES_BEFORE}
       (= residual_out_mask_rms_jy else residual_rms_jy), {PEAK_BEFORE},
       {FLAT_PEAK_BEFORE}, {FLAT_MIN_BEFORE}, {NEG_TO_PEAK_BEFORE}, and
       {MODEL_NEG_POS_BEFORE}.
     - Check T.warrant image gates:
       * {DR_BEFORE} < 30 -> clean stop (calibration/sensitivity limit;
         selfcal unlikely to help).
       * ANY of {FLAT_MIN_BEFORE}, {FLAT_PEAK_BEFORE}, or {SIGMA_RES_BEFORE}
         is null / UNAVAILABLE -> clean stop (cannot verify an unbowled
         first-pass Stokes I model before selfcal; record
         bowl_gate: not_checked (UNAVAILABLE)).
       * abs(min(0, {FLAT_MIN_BEFORE})) > max(0.05 * {FLAT_PEAK_BEFORE},
         5.5 * {SIGMA_RES_BEFORE}) OR {MODEL_NEG_POS_BEFORE} >= 0.25 -> clean
         stop (never selfcal against a bowled or over-negative model).
     - If {TCLEAN_PARAMS}.datacolumn == 'corrected' (CORRECTED_DATA exists):
       for each target field_id in {TARGET_FIELD}, call
       ms_residual_stats(ms_path={VIS}, field_id=<id>, workdir={WORKDIR}).
       Inspect ONLY per_spw[] entries whose spw_id is in {SPW} (all SPWs if
       {SPW} == ''), skipping entries where median_amp is null or <= 0:
       * Any in-scope SPW has p95_amp / median_amp > 10.0 (T.warrant) -> clean
         stop (residuals RFI-dominated; run postcal before selfcal).
       Else ({IS_PRECAL_SPLIT}, no CORRECTED_DATA): mark ms_residual_stats
       not_checked in the summary.
     - Reuse ms_spectral_window_list({VIS}) from S1 -> set {GAINCAL_SPW} =
       {SPW} if non-empty, else suggested.science_spw_string if present, else
       suggested.all_spw_string (active has_data != False SPWs with non-null
       correlations). If {BASE_SPW} is non-empty and {GAINCAL_SPW} contains
       any SPW outside {BASE_SPW} -> hard stop.
       When {POL_TABLES} is non-empty and {POL_BASE_SPW} not in ('', 'none'):
       set {NON_POL_SPW} = {GAINCAL_SPW} - {POL_BASE_SPW} and {POL_APPLY_SPW}
       = intersect({GAINCAL_SPW}, {POL_BASE_SPW}); else {NON_POL_SPW} = '' and
       {POL_APPLY_SPW} = {GAINCAL_SPW}.
     - Call ms_refant({VIS}, field={TARGET_FIELD}, spw={GAINCAL_SPW}):
       * Record {PRIOR_DEAD_ANTS} = set of antennas with flag_score == 0.0
         (already 100% flagged on {TARGET_FIELD}).
       * Keep {PRIOR_REFANT} whenever its flag_score > 0 (or null, not
         measured) on {TARGET_FIELD};
         else pick highest-ranked healthy antenna as {REFANT}.

S3.  Solve phase-only gains pcal1.g against MODEL_DATA (Step 3):
     - Call ms_gaincal({VIS}, caltable='{WORKDIR}/pcal1.g',
       field={SOLVE_TARGET_FIELD}, target_fields={TARGET_FIELD},
       spw={GAINCAL_SPW}, solint='inf', refant={REFANT}, gaintype='G',
       calmode='p', minsnr=3.0,
       gaintable=({I_GAINTABLE} if ({POL_TABLES} and {NON_POL_SPW}) else {BASE_GAINTABLE}),
       gainfield=({I_GAINFIELD} if ({POL_TABLES} and {NON_POL_SPW}) else {BASE_GAINFIELD}),
       interp=({I_INTERP} if ({POL_TABLES} and {NON_POL_SPW}) else {BASE_INTERP}),
       spwmap=({I_SPWMAP} if ({POL_TABLES} and {NON_POL_SPW}) else {BASE_SPWMAP}) (if non-empty),
       parang={PARANG}, workdir={WORKDIR}, execute=False) -> run via run-step.sh.
       (Omitting {POL_TABLES} on mixed 2-corr + 4-corr runs prevents missing
       pol-table rows from flagging 2-corr SPWs out of parallel-hand pcal1.g.)
     - Check T.pcal:
       * If gaincal_pcal1_g.py exited with rc=1 AND {WORKDIR}/pcal1.g was NOT
         created on disk (zero target solutions above minsnr=3.0) -> retry
         ms_gaincal ONCE with minsnr=2.0 -> run; if pcal1.g is still not
         created on disk -> clean stop (insufficient target SNR; do NOT apply).
       * Else call ms_calsol_stats(caltable_path='{WORKDIR}/pcal1.g',
         workdir={WORKDIR}). If active_flagged_frac is None OR
         active_flagged_frac > 0.30 (at minsnr=3.0) -> retry ms_gaincal ONCE
         with minsnr=2.0 (same caltable pcal1.g) -> run -> re-run
         ms_calsol_stats (or clean stop if pcal1.g absent).
       * If active_flagged_frac is None OR active_flagged_frac > 0.50 OR
         len(set(antennas_lost) - {PRIOR_DEAD_ANTS}) > max(3, int(0.15 * n_antennas)) ->
         clean stop (do NOT apply broken pcal1.g).
       * If phase_mean_abs_max_deg is not None AND
         phase_mean_abs_max_deg < 1.0 AND
         all((r is None or r < 1.0) for r in phase_rms_deg) -> clean stop
         (near-zero phase errors; selfcal will not help; do NOT apply or
         re-image).
     - Call ms_plot_caltable_library(caltable_paths=[t for t in
       {BASE_GAINTABLE} if t not in {PRIORCALS}] + ['{WORKDIR}/pcal1.g'],
       output_dir={WORKDIR}) (only after T.pcal passes).

S4.  Apply full stack + pcal1.g to {TARGET_FIELD} (Step 4):
     - If {POL_TABLES} and {NON_POL_SPW} are both non-empty (mixed 2-corr +
       4-corr), split into two disjoint sequential calls:
       * S4a: ms_applycal(ms_path={VIS}, field={TARGET_FIELD},
         spw={NON_POL_SPW}, gaintable={I_GAINTABLE} + ['{WORKDIR}/pcal1.g'],
         gainfield={I_GAINFIELD} + [''], interp={I_INTERP} + ['nearest'],
         spwmap={I_SPWMAP} + [[]] (if {I_SPWMAP} is non-empty), calwt=False,
         applymode='calflag', parang={PARANG}, flagbackup=True,
         workdir={WORKDIR}, execute=False) -> run via run-step.sh.
       * S4b (if {POL_APPLY_SPW} is non-empty): ms_applycal(ms_path={VIS},
         field={TARGET_FIELD}, spw={POL_APPLY_SPW},
         gaintable={BASE_GAINTABLE} + ['{WORKDIR}/pcal1.g'],
         gainfield={BASE_GAINFIELD} + [''], interp={BASE_INTERP} + ['nearest'],
         spwmap={BASE_SPWMAP} + [[]] (if {BASE_SPWMAP} is non-empty),
         calwt=False, applymode='calflag', parang={PARANG}, flagbackup=False,
         workdir={WORKDIR}, execute=False) -> run via run-step.sh.
     - Else (Stokes I only, or all {GAINCAL_SPW} SPWs are inside
       {POL_BASE_SPW}): single ms_applycal(ms_path={VIS}, field={TARGET_FIELD},
       spw={GAINCAL_SPW}, gaintable={BASE_GAINTABLE} + ['{WORKDIR}/pcal1.g'],
       gainfield={BASE_GAINFIELD} + [''], interp={BASE_INTERP} + ['nearest'],
       spwmap={BASE_SPWMAP} + [[]] (if {BASE_SPWMAP} is non-empty),
       calwt=False, applymode='calflag', parang={PARANG}, flagbackup=True,
       workdir={WORKDIR}, execute=False) -> run via run-step.sh.
     - Confirm {WORKDIR}/stage_log.jsonl last applycal entry for {VIS}
       records corrected_data == True (and expected pol_types when both
       {POL_TABLES} and {POL_APPLY_SPW} are non-empty, T.apply).

S5.  Re-image with identical parameters as {IMAGENAME}_sc1 (Step 5):
     - Read {TCLEAN_SCRIPT} (and cross-check {TCLEAN_PARAMS}) so every imaging
       parameter (field, spw, phasecenter, psfphasecenter, stokes, specmode,
       deconvolver, nterms, scales, gridder, wprojplanes, weighting, robust,
       cell, imsize, niter, threshold, nsigma, pblimit, pbmask, usemask, mask,
       cfcache, outlierfile, allow_geometry_override, and any cube args) is
       IDENTICAL to the first-pass image, changing ONLY:
       * imagename = '{IMAGENAME}_sc1'
       * datacolumn = 'corrected' (always 'corrected', even on pre-calibrated
         DATA-only split MSs, because S4 applycal wrote CORRECTED_DATA)
       * savemodel = 'none' (preserves first-pass MODEL_DATA untouched on disk)
     - Call ms_tclean(..., execute=False) -> run via run-step.sh until
       status=done (rc=0).
     - Read stopcode and converged from stage_log.jsonl (T.converge):
       * stopcode in (2, 8) and converged == True -> go to S6.
       * Else -> run Rollback (below), then go to S7 reporting non-converged
         stopcode and verified rollback.

S6.  Measure {IMAGENAME}_sc1 and compare before vs after (Step 5):
     - Call ms_image_stats on {SC1_PBCOR} (with {SC1_PSF},
       pb_level={PB_LEVEL}, png_path='{IMAGENAME}_sc1.png').
     - Compute dr_change_pct = 100 * ({DR_AFTER} - {DR_BEFORE}) / {DR_BEFORE},
       sigma_res = residual_out_mask_rms_jy (else residual_rms_jy), plus deltas
       in rms_jy, sigma_res, residual_dynamic_range, peak_jy,
       flat_noise_peak_jy, flat_noise_min_jy, negative_to_peak_ratio, and
       model_neg_to_pos_flux_ratio. If ANY of flat_noise_min_jy,
       flat_noise_peak_jy, or sigma_res is null / UNAVAILABLE on
       {IMAGENAME}_sc1, skip the bowl check and record a
       bowl_gate: not_checked (UNAVAILABLE) warning in S7; otherwise evaluate
       bowl_fail = (abs(min(0, flat_noise_min_jy)) >
       max(0.05 * flat_noise_peak_jy, 5.5 * sigma_res)).
     - Classify against T.improve:
       * dr_change_pct <= 0 OR bowl_fail OR
         model_neg_to_pos_flux_ratio >= 0.25 -> diverged / no gain: run
         Rollback (below) so {VIS} FLAG and CORRECTED_DATA return cleanly to
         the pre-selfcal state, keep the first-pass image, point at pcal1.g
         solutions, and go to S7.
       * 0 < dr_change_pct < 10 -> negligible improvement (keep {IMAGENAME}_sc1
         or first-pass per user; no further selfcal recommended; go to S7).
       * 10 <= dr_change_pct < 50 -> moderate improvement (effective; recommend
         one more round to user; go to S7).
       * dr_change_pct >= 50 -> significant improvement (phase errors were
         dominant; strongly recommend full selfcal loop to user; go to S7).

     Rollback (ONLY on S5 non-convergence or S6 divergence/gate violation):
     1. Move any remaining {IMAGENAME}_sc1.* products into
        {WORKDIR}/rejected/ (if not already auto-quarantined by tclean.py).
     2. List flag versions via ms_casa_task(task='flagmanager',
        params={'vis': {VIS}, 'mode': 'list'}, workdir={WORKDIR},
        execute=True), find the pre-S4 applycal_* backup, and restore it via
        ms_casa_task(task='flagmanager', params={'vis': {VIS},
        'mode': 'restore', 'versionname': '<pre_S4_ver>', 'merge': 'replace'},
        workdir={WORKDIR}, execute=True).
     3. Restore CORRECTED_DATA and stage_log.jsonl coverage:
        * If {BASE_GAINTABLE} is non-empty: immediately re-run ms_applycal on
          {VIS} (flagbackup=False, calwt=False, applymode='calflag',
          parang={PARANG}):
          - If {POL_TABLES} is non-empty AND ({BASE_SPW} == '' with
            {POL_BASE_SPW} not in ('', 'none'), OR {BASE_SPW} includes SPWs
            outside {POL_BASE_SPW}): re-apply {I_GAINTABLE} on
            spw=({BASE_SPW} - {POL_BASE_SPW} if {BASE_SPW} != '' else '')
            (and any Stokes-I / non-pol {OTHER_APPLIED_TARGETS} stacks/SPWs)
            FIRST, THEN re-apply {BASE_GAINTABLE} on spw={POL_BASE_SPW} (and
            any pol {OTHER_APPLIED_TARGETS} stacks/SPWs) LAST so the final
            applycal line for {VIS} carries pol_types=['Kcross','Df','Xf'].
          - Else: re-apply {BASE_GAINTABLE} on spw={BASE_SPW} for
            {TARGET_FIELD} (and {OTHER_APPLIED_TARGETS} with their pre-S4
            stacks/SPWs, running any non-pol targets before pol targets when
            {POL_TABLES} is non-empty).
          Run each script via run-step.sh.
        * Else ({IS_PRECAL_SPLIT} == True, {BASE_GAINTABLE} == []): overwrite
          the diverged CORRECTED_DATA column with 1.0 * DATA (parang=False) via
          ms_casa_task(task='gencal', params={'vis': {VIS}, 'caltable':
          '{WORKDIR}/unity.g', 'caltype': 'amp', 'parameter': [1.0]},
          workdir={WORKDIR}, execute=True) followed by ms_applycal(ms_path={VIS},
          field=<all OBSERVE_TARGET field names on {VIS}>, spw={SPW},
          gaintable=['{WORKDIR}/unity.g'], gainfield=[''], interp=['nearest'],
          calwt=False, applymode='calflag', parang=False, flagbackup=False,
          workdir={WORKDIR}, execute=False) -> run via run-step.sh.

S7.  Done (T.done). Emit the outcome (clean early stop, verified rollback, or
     accepted {IMAGENAME}_sc1), before/after comparison table (rms_jy,
     sigma_res = residual_out_mask_rms_jy / residual_rms_jy, dynamic_range,
     residual_dynamic_range, peak_jy, flat_noise_peak_jy, flat_noise_min_jy,
     negative_to_peak_ratio, bowl_gate status, model_neg_to_pos_flux_ratio),
     pcal1.g stats, plot/PNG paths, and T.improve classification. Stop here --
     NEVER run a second selfcal pass automatically.
```

Side rules:
- **One pass only.** Never iterate automatically to `pcal2.g` or `apcal`.
- **Full prior calibration stack is mandatory in BOTH S3 (`ms_gaincal`) and S4
  (`ms_applycal`).** Both read `DATA` and apply `gaintable` on the fly (except
  on a pre-calibrated `DATA`-only split MS where `{BASE_GAINTABLE} == []` and
  `{PARANG} == False`). On mixed 2-corr + 4-corr MSs where `{NON_POL_SPW}` is
  non-empty, `S3` and `S4a` use `{I_GAINTABLE}` on non-pol SPWs while `S4b`
  applies `{BASE_GAINTABLE}` (including `{POL_TABLES}`) on `{POL_APPLY_SPW}`.
- **`ms_casa_task` is granted ONLY for `flagmanager(mode='list'|'restore')`
  (rollback / crashed-attempt recovery) and `gencal(caltype='amp',
  parameter=[1.0])` (solely for `{IS_PRECAL_SPLIT}` rollback).** Never use
  `ms_casa_task` for any other CASA task.
- **Tool authority:** never import or run `casatasks` or `casatools` directly
  in bash (not even read-only or diagnostics). Run every generated script via
  `run-step.sh --wait 240` until `status=done` (`rc=0`).

---

## Thresholds

Throughout this table, `sigma_res` denotes `residual_out_mask_rms_jy` (else
`residual_rms_jy`).

| Name | Limit |
|---|---|
| `T.prereq` | Normal MS: `ms_workflow_status` full coverage (`corrected_populated_target == True`, `next_recommended_step == 'selfcal_or_done'`, plus `pol_applied_target == True` if IQUV) OR explicit partial `({SPW} or {BASE_SPW})` with `'tclean' in stages_completed`, `next_recommended_step in ('selfcal_or_done', 'applycal_target', 'applycal_pol_target')`, `corrected_populated_target` `True` or `PARTIAL` (non-empty all-`list[int]` `uncalibrated_target_spws` disjoint from `{SPW} or {BASE_SPW}`), and when IQUV `'Kcross'/'Df'/'Xf'` in `polcal_solves_completed` with `{POL_BASE_SPW} != 'none'` and `pol_applied_target` `True` or `PARTIAL` (non-empty all-`list[int]` `uncalibrated_pol_target_spws` disjoint from `{POL_SPW_SCOPE} or {POL_BASE_SPW}`); pre-calibrated split MS (`datacolumn='data'`): `'tclean' in stages_completed`. First-pass image exists, `{TCLEAN_PARAMS}.ms_path` resolves to `{VIS}`, `{TCLEAN_PARAMS}.savemodel == 'modelcolumn'` with no later target `savemodel='modelcolumn'` pass, no `ms_casa_task:uvsub` peeled-only `CORRECTED_DATA` on `{VIS}`, `{TARGET_FIELD}` shares one Stokes-I prior `applycal` stack, and `{SPW}`/`{GAINCAL_SPW}` stays within `{BASE_SPW}`. `ms_verify_model({VIS}, field={TARGET_FIELD}, spw=({SPW} or {BASE_SPW}))`: every target field present by name, no `'pinned at MODEL=1 Jy default'` note (`outside plausible band` alone is fine; quantitative override on a genuine ~1 Jy compact target ONLY when `stage_log.jsonl` confirms `savemodel == 'modelcolumn'` on `{VIS}` AND (`abs(par_amp - 1.0) > 1e-5` OR `par_amp_std > 1e-5` OR `par_phase_rms > 1e-3`)), `status != 'UNAVAILABLE'` on single pointing (or `>= 1` target field on a multi-pointing mosaic) |
| `T.warrant` | First-pass `dynamic_range >= 30`; `flat_noise_min_jy`, `flat_noise_peak_jy`, and `sigma_res` all non-null (`UNAVAILABLE` -> clean stop, cannot verify unbowled model) with bowl gate `abs(min(0, flat_noise_min_jy)) <= max(0.05 * flat_noise_peak_jy, 5.5 * sigma_res)`; `model_neg_to_pos_flux_ratio < 0.25`; when `CORRECTED_DATA` exists, `ms_residual_stats` across every target pointing and every in-scope SPW in `{SPW}` (with `median_amp > 0`): `p95_amp / median_amp <= 10.0` |
| `T.pcal` | Initial `minsnr=3.0`; if `pcal1.g` is not created (zero solutions, `rc=1`) or `active_flagged_frac is None` or `active_flagged_frac > 0.30` -> retry once with `minsnr=2.0`; after retry, absent `pcal1.g`, `active_flagged_frac is None`, `active_flagged_frac > 0.50`, or `len(set(antennas_lost) - {PRIOR_DEAD_ANTS}) > max(3, int(0.15 * n_antennas))` -> clean stop (do NOT apply); if `phase_mean_abs_max_deg is not None and phase_mean_abs_max_deg < 1.0 and all((r is None or r < 1.0) for r in phase_rms_deg)` -> clean stop (near-zero phase error; do NOT apply or re-image) |
| `T.apply` | Full prior stack `{BASE_GAINTABLE}` (including `{POL_TABLES}` if `stokes=IQUV`, never duplicated) + `pcal1.g` (`gainfield=''`, `interp='nearest'`), `spw={GAINCAL_SPW}` (or on mixed 2-corr + 4-corr MSs: `S4a` `{I_GAINTABLE} + [pcal1.g]` on `{NON_POL_SPW}` with `flagbackup=True`, then `S4b` `{BASE_GAINTABLE} + [pcal1.g]` on `{POL_APPLY_SPW}` with `flagbackup=False` when `{POL_APPLY_SPW}` is non-empty), `calwt=False`, `applymode='calflag'`, `parang={PARANG}`; `stage_log.jsonl` last `applycal` confirms `corrected_data == True` and expected `pol_types` when both `{POL_TABLES}` and `{POL_APPLY_SPW}` are non-empty |
| `T.converge` | `{IMAGENAME}_sc1` `ms_tclean` has `converged == True` (`stopcode in (2, 8)`); else run Rollback |
| `T.improve` | `dr_change_pct = 100 * (DR_after - DR_before) / DR_before`: `<= 0%` (or `abs(min(0, flat_noise_min_jy)) > max(0.05 * flat_noise_peak_jy, 5.5 * sigma_res)` when all three are non-null, else warn `bowl_gate: not_checked (UNAVAILABLE)`, or `model_neg_to_pos_flux_ratio >= 0.25`) -> diverged / no gain (run Rollback, keep first-pass image); `0..10%` -> negligible (stop, no further selfcal recommended); `10..50%` -> moderate (recommend one more round to user, stop); `>= 50%` -> significant (strongly recommend full selfcal loop to user, stop) |
| `T.done` | Either clean stop at `S2`/`S3`, verified rollback at `S5`/`S6`, or accepted `{IMAGENAME}_sc1` with before/after table (`rms_jy`, `sigma_res` = `residual_out_mask_rms_jy` / `residual_rms_jy`, `dynamic_range`, `residual_dynamic_range`, `peak_jy`, `flat_noise_peak_jy`, `flat_noise_min_jy`, `negative_to_peak_ratio`, bowl-gate status, `model_neg_to_pos_flux_ratio`), `pcal1.g` stats, plot/PNG paths, and `T.improve` verdict; never iterates automatically |

---

## Placeholder reference

Before every `ms_gaincal`, `ms_applycal`, or `ms_tclean` call, write a one-line
provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`)
for `field`, `spw`, `refant`, `gaintable`, `gainfield`, `interp`, and
`imagename`.

| Placeholder | Source tool / file | What to extract |
|---|---|---|
| `{VIS}` | provided | full calibrated MS path (`CORRECTED_DATA` and `MODEL_DATA` populated on targets, or pre-calibrated `DATA`-only split MS) |
| `{CAL_MS}` | `ms_workflow_status` | `{WORKDIR}/calibrators.ms` if `calibrators_ms_present == True`, else `{VIS}` |
| `{WORKDIR}` | provided | working directory containing caltables, `stage_log.jsonl`, and images |
| `{IMAGENAME}` | `imagename=` arg | full prefix inside `{WORKDIR}` of the converged first-pass Stokes I target image (strip `.image*`/`.pbcor*` if given; prepend `{WORKDIR}/` if bare/relative) |
| `{TCLEAN_PARAMS}`, `{TCLEAN_SCRIPT}`, `{IS_MTMFS}` | `Read({WORKDIR}/stage_log.jsonl)` | exact `params` dict and `script_path` of the `tclean` entry for `{IMAGENAME}`; `{IS_MTMFS} = (deconvolver == 'mtmfs' and (nterms is None or nterms > 1))` |
| `{FIRST_PBCOR}`, `{FIRST_PSF}` | disk (`{IMAGENAME}`) | `{IMAGENAME}.image.pbcor` + `.psf` (or `.image.tt0.pbcor` / `.image.pbcor.tt0` + `.psf.tt0` when `{IS_MTMFS}`) |
| `{SC1_PBCOR}`, `{SC1_PSF}` | disk (`{IMAGENAME}_sc1`) | `{IMAGENAME}_sc1.image.pbcor` + `.psf` (or `.tt0` variants when `{IS_MTMFS}`) |
| `{TARGET_FIELD}` | `{TCLEAN_PARAMS}.field` via `ms_field_list` | explicit comma-separated target field names (never IDs, wildcards, or mosaic `group_name`) |
| `{SOLVE_TARGET_FIELD}` | `S1` `ms_verify_model` | subset of `{TARGET_FIELD}` with `status != 'UNAVAILABLE'` (excludes zero-model outer mosaic pointings) |
| `{SPW}`, `{GAINCAL_SPW}` | `spw:` arg or `{TCLEAN_PARAMS}.spw`, fallback `ms_spectral_window_list` | surviving continuum SPWs stripped of `:chan` (whole-SPW syntax or `''`; must stay within `{BASE_SPW}`); `{GAINCAL_SPW}` falls back to `suggested.science_spw_string` else `suggested.all_spw_string` (`has_data != False`, non-null `correlations`) |
| `{PB_LEVEL}` | `pbmask` / default `0.1` | science PB boundary matching first-pass `ms_image_stats` |
| `{IS_PRECAL_SPLIT}`, `{PARANG}` | `S1` `stage_log.jsonl` | `{IS_PRECAL_SPLIT}` True on `DATA`-only split MS (`{PARANG} = False`); else False (`{PARANG} = True`) |
| `{PRIORCALS}` | `ms_verify_priorcals({CAL_MS}, {WORKDIR})` | `priorcals_list` (`[]` on `{IS_PRECAL_SPLIT}`) |
| `{I_GAINTABLE}`, `{I_GAINFIELD}`, `{I_INTERP}`, `{I_SPWMAP}` | `S1` `stage_log.jsonl` | shared pre-selfcal Stokes-I target stack (without `{POL_TABLES}`; `[]` on `{IS_PRECAL_SPLIT}`) |
| `{BASE_GAINTABLE}`, `{BASE_GAINFIELD}`, `{BASE_INTERP}`, `{BASE_SPWMAP}`, `{BASE_SPW}`, `{POL_BASE_SPW}`, `{BASE_POL_TYPES}` | `Read({WORKDIR}/stage_log.jsonl)` + `pol_tables:` arg | full prior target stack (`{I_GAINTABLE}` + deduplicated `{POL_TABLES}`), union `{BASE_SPW}` across active pre-selfcal `calflag`/`calflagstrict` target `applycal` entries (`'*'` -> `''`), and union `{POL_BASE_SPW}` across full-pol (`Kcross`+`Df`+`Xf`) entries (`''` all-SPW, `'none'` if absent) |
| `{POL_SPW_SCOPE}`, `{NON_POL_SPW}`, `{POL_APPLY_SPW}` | `S1`/`S2` `ms_spectral_window_list({VIS})` | active 4-corr full-Stokes SPWs in `({SPW} or {BASE_SPW})`; mixed-corr split `{NON_POL_SPW} = {GAINCAL_SPW} - {POL_BASE_SPW}` and `{POL_APPLY_SPW} = intersect({GAINCAL_SPW}, {POL_BASE_SPW})` |
| `{POL_TABLES}` | `pol_tables:` arg or active pol `applycal` | `[kcross.K, dterms.D, polangle.X]` when `stokes=IQUV`, else `[]` |
| `{REFANT}`, `{PRIOR_REFANT}`, `{PRIOR_DEAD_ANTS}` | `ms_refant({VIS}, field={TARGET_FIELD}, spw={GAINCAL_SPW})` + `stage_log.jsonl` | healthy reference antenna (preferring `calibrate`'s refant) and set of antennas with `flag_score == 0.0` on `{TARGET_FIELD}` |

---

## Step 1 -- Verify prerequisites and prior stack (S1)

```python
ms_field_list(ms_path={VIS})
ms_spectral_window_list(ms_path={VIS})  # reused in S2; derives {POL_SPW_SCOPE}
ms_workflow_status(ms_path={VIS}, workdir={WORKDIR}, stokes='IQUV' if ({POL_TABLES} or {BASE_POL_TYPES}) else 'I')
ms_verify_priorcals(ms_path={CAL_MS}, workdir={WORKDIR})  # skip if {IS_PRECAL_SPLIT}
ms_verify_model(ms_path={VIS}, field={TARGET_FIELD}, spw=({SPW} or {BASE_SPW}))
```

Also `Read({WORKDIR}/stage_log.jsonl)` to extract `{TCLEAN_PARAMS}`,
`{TCLEAN_SCRIPT}`, `{I_GAINTABLE}` / `{I_GAINFIELD}` / `{I_INTERP}` /
`{I_SPWMAP}`, `{BASE_GAINTABLE}` / `{BASE_GAINFIELD}` / `{BASE_INTERP}` /
`{BASE_SPWMAP}`, `{BASE_SPW}`, `{POL_BASE_SPW}`, and `{BASE_POL_TYPES}`.

---

## Step 2 -- Warrant check, residuals, SPWs, and refant (S2)

```python
ms_image_stats(
    image_path = {FIRST_PBCOR},
    psf_path   = {FIRST_PSF},
    pb_level   = {PB_LEVEL},
)  # skip if first-pass stats already supplied

# Only when {TCLEAN_PARAMS}.datacolumn == 'corrected' (once per target pointing integer field_id):
ms_residual_stats(
    ms_path  = {VIS},
    field_id = <target_field_id>,
    workdir  = {WORKDIR},
)

# Reuse ms_spectral_window_list({VIS}) from S1 to derive {GAINCAL_SPW}, {NON_POL_SPW}, {POL_APPLY_SPW}
ms_refant(ms_path={VIS}, field={TARGET_FIELD}, spw={GAINCAL_SPW})
```

---

## Step 3 -- Phase-only gain solve pcal1.g and verification (S3)

```python
ms_gaincal(
    ms_path       = {VIS},
    caltable      = '{WORKDIR}/pcal1.g',
    field         = {SOLVE_TARGET_FIELD},
    target_fields = {TARGET_FIELD},
    spw           = {GAINCAL_SPW},
    solint        = 'inf',
    refant        = {REFANT},
    gaintype      = 'G',
    calmode       = 'p',
    minsnr        = 3.0,          # retry once with 2.0 if active_flagged_frac > 0.30
    gaintable     = {I_GAINTABLE} if ({POL_TABLES} and {NON_POL_SPW}) else {BASE_GAINTABLE},
    gainfield     = {I_GAINFIELD} if ({POL_TABLES} and {NON_POL_SPW}) else {BASE_GAINFIELD},
    interp        = {I_INTERP} if ({POL_TABLES} and {NON_POL_SPW}) else {BASE_INTERP},
    spwmap        = {I_SPWMAP} if ({POL_TABLES} and {NON_POL_SPW}) else {BASE_SPWMAP},  # omit when empty
    parang        = {PARANG},
    workdir       = {WORKDIR},
    execute       = False,
)  # -> run via run-step.sh

ms_calsol_stats(caltable_path='{WORKDIR}/pcal1.g', workdir={WORKDIR})

# Run ONLY after T.pcal passes:
ms_plot_caltable_library(
    caltable_paths = [t for t in {BASE_GAINTABLE} if t not in {PRIORCALS}] + ['{WORKDIR}/pcal1.g'],
    output_dir     = {WORKDIR},
)
```

---

## Step 4 -- Apply full stack + pcal1.g to targets (S4)

```python
# Standard single-stack path (Stokes I only, or all {GAINCAL_SPW} inside {POL_BASE_SPW}):
ms_applycal(
    ms_path    = {VIS},
    field      = {TARGET_FIELD},
    spw        = {GAINCAL_SPW},
    gaintable  = {BASE_GAINTABLE} + ['{WORKDIR}/pcal1.g'],
    gainfield  = {BASE_GAINFIELD} + [''],
    interp     = {BASE_INTERP} + ['nearest'],
    spwmap     = {BASE_SPWMAP} + [[]],  # omit when {BASE_SPWMAP} is empty
    calwt      = False,
    applymode  = 'calflag',
    parang     = {PARANG},
    flagbackup = True,
    workdir    = {WORKDIR},
    execute    = False,
)  # -> run via run-step.sh
```

On mixed 2-corr + 4-corr MSs (`{POL_TABLES}` and `{NON_POL_SPW}` both
non-empty), split into two disjoint sequential calls: `S4a` (`spw={NON_POL_SPW}`,
`{I_GAINTABLE} + [pcal1.g]`, `flagbackup=True`) followed by `S4b` (when
`{POL_APPLY_SPW}` is non-empty: `spw={POL_APPLY_SPW}`,
`{BASE_GAINTABLE} + [pcal1.g]`, `flagbackup=False`).

---

## Step 5 -- Re-image as {IMAGENAME}_sc1, measure, and rollback if diverged (S5, S6)

Read `{TCLEAN_SCRIPT}` and call `ms_tclean` with every parameter identical to
`{TCLEAN_PARAMS}` except `imagename='{IMAGENAME}_sc1'`,
`datacolumn='corrected'`, and `savemodel='none'`, `execute=False` -> run via
`run-step.sh --wait 240` until `status=done` (`rc=0`). Then:

```python
ms_image_stats(
    image_path = {SC1_PBCOR},
    psf_path   = {SC1_PSF},
    pb_level   = {PB_LEVEL},
    png_path   = '{IMAGENAME}_sc1.png',
)
```

If `S5` did not converge OR `S6` diverged / violated bowl or positivity gates,
run the `S6` Rollback: move `{IMAGENAME}_sc1.*` to `{WORKDIR}/rejected/`,
restore the pre-`S4` `applycal_*` flagbackup via `ms_casa_task(task='flagmanager',
params={'vis': {VIS}, 'mode': 'list'|'restore', 'merge': 'replace'},
workdir={WORKDIR}, execute=True)`, and restore `CORRECTED_DATA` by re-running `ms_applycal` (`flagbackup=False`) with `{BASE_GAINTABLE}` on `spw={BASE_SPW}` (or on mixed 2-corr + 4-corr MSs, `{I_GAINTABLE}` on `spw=({BASE_SPW} - {POL_BASE_SPW} if {BASE_SPW} != '' else '')` first, then `{BASE_GAINTABLE}` on `spw={POL_BASE_SPW}` last, ordering any `{OTHER_APPLIED_TARGETS}` non-pol applies before pol applies) -- or on `{IS_PRECAL_SPLIT}`, creating `{WORKDIR}/unity.g` via
`ms_casa_task(task='gencal', params={'vis': {VIS}, 'caltable':
'{WORKDIR}/unity.g', 'caltype': 'amp', 'parameter': [1.0]}, workdir={WORKDIR},
execute=True)` and applying it (`spw={SPW}`, `parang=False`,
`flagbackup=False`) via `run-step.sh`.

---

## Next stage

Stop here (one pass only). On `stokes=IQUV` orchestrated runs, Stage 6
(`11-imaging.md`, IQUV continuum) runs next using `{IMAGENAME}_sc1_iquv` when
selfcal improved DR (`dr_change_pct > 0` without rollback), or
`{IMAGENAME}_iquv` when selfcal stopped cleanly at `S2`/`S3` or rolled back at
`S5`/`S6`.

---

## Why (background, no rules)

- **Why phase-only (`calmode='p'`) with `solint='inf'`:** solving amplitude on
  a first pass risks absorbing real unmodeled sky structure into antenna gains;
  scan-averaged `solint='inf'` preserves SNR on faint or extended targets.
- **Why the full prior `gaintable` stack is required in both `gaincal` and
  `applycal`:** CASA applies `gaintable` on the fly to `DATA` (never
  `CORRECTED_DATA`); omitting `delay.K`, `bandpass.B`, `{FINAL_GAIN_TABLE}`,
  or `{POL_TABLES}` forces `pcal1.g` to absorb instrumental phases and wipes
  the flux scale or polarization calibration on apply. On mixed 2-corr + 4-corr
  MSs, `kcross.K`/`dterms.D`/`polangle.X` hold solutions only for 4-corr SPWs,
  so `S3` and `S4a` omit `{POL_TABLES}` on 2-corr SPWs (preventing CASA from
  flagging them out) while `S4b` applies the full stack on `{POL_APPLY_SPW}`.
- **Why `{SOLVE_TARGET_FIELD}` excludes zero-model mosaic pointings:** outer
  mosaic pointings with no clean components have `MODEL_DATA == 0+0j`; solving
  on them writes 100%-flagged scan rows into `pcal1.g`, which `applycal`
  (`calflag`, `interp='nearest'`) would propagate onto the entire pointing.
- **Why `gainfield=''` and `interp='nearest'` for `pcal1.g`:** with
  `solint='inf'`, each target scan has its own solution; `'linear'` would
  interpolate across different mosaic pointings.
- **Why `{PARANG} = True` on calibrated MSs and `False` on pre-calibrated split
  MSs:** when `{POL_TABLES}` are applied on the fly, `parang=True` is mandatory;
  on a split MS whose `DATA` already came from `parang=True` `applycal`,
  `parang=True` would double-rotate parallactic angle.
- **Why rollback restores both `FLAG` and `CORRECTED_DATA`:** `S4`
  `applymode='calflag'` mutates `FLAG` and overwrites `CORRECTED_DATA`; leaving
  a diverged `pcal1.g` applied would corrupt Stage 6 `image_iquv`.
- **Why `dynamic_range >= 30`, `abs(min(0, flat_noise_min_jy)) <= max(0.05 * flat_noise_peak_jy, 5.5 * sigma_res)`, and `model_neg_to_pos_flux_ratio < 0.25`:** below DR ~30 solutions fit noise rather than antenna phase errors, and selfcal against a bowled or negative model locks artefacts into the phases permanently. The `5.5 * sigma_res` floor prevents clean Gaussian thermal-noise extrema (typically ~4.5 sigma, i.e. 0.15 of peak at DR=30) from falsely failing the bowl gate across `30 <= DR <= ~110`.
