# `stokes=IQUV` Stage Checks (`precal` pol scope, Stage 3b `polcal`, Stage 5 pol tables, Stage 6 IQUV continuum)

Read this file only when `stokes=IQUV` (before checking Stage 2 `pol_scope`,
Stage 3b `polcal`, Stage 5 `pol_tables`, and Stage 6 `image, IQUV continuum`).

## Stage 2 (`precal`): Polarisation scope (`10-precal-workflow.md` `T.pol_scope`)

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Polarisation scope (`stokes=IQUV` only; `10-precal-workflow.md` `T.pol_scope`) | handoff `pol_scope:` and `angle_cal:` lines | `pol_scope: on` with `angle_cal: <field>` (`Df+Xf`) or `angle_cal: none` (`Df`-only; record uncalibrated absolute EVPA in `reason` and final `caveats`) | line missing: stop. `off`: stop and ask the user whether a Stokes I only reduction is acceptable, with the reason from the line. On yes, continue with `stokes=I`; record the user's answer in `reason` |

## Stage 3b: `polcal` (`09-polcal-execution.md` Polcal algorithm and Thresholds)

`stokes=IQUV` only. Rows cite `T.*` rows in `09-polcal-execution.md`. If `polcal-stage` hit a terminal hard stop (`T.pa_coverage` degenerate `< 10 deg` / `< 3` scans, `T.model` redo calibration, `T.dterms` `amp_median > 0.10`, or no polarized calibrator for `KCROSS`), stop and ask the user (`stop_ask_user`) rather than retrying.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Pol solves and target pol apply recorded (`T.done`) | `ms_workflow_status({ms}, workdir, stokes='IQUV')` `next_recommended_step`, `pol_applied_target` | `next_recommended_step in ('postcal_target_rfi', 'first_image', 'selfcal_or_done')` and `pol_applied_target == true` | terminal hard stop in handoff -> stop; execution/omission fail -> retry |
| Kcross validity & cross-SPW check (`T.kcross`) | `ms_calsol_stats({workdir}/kcross.K)` `delay_abs_max_ns`, `overall_flagged_frac`, signed per-SPW `delay_median_ns` | `delay_abs_max_ns != null`, `overall_flagged_frac < 0.30`; for `n_spw >= 2`: per-baseband `mad_m * bw_ghz < 0.10` and no SPW with `|m_i - med_m| * bw_ghz > 0.25` AND `|m_i - med_m| > 5 * mad_m` | single-SPW outlier: retry `polcal-stage` to flag that SPW in `kcross.K` via `ms_flag_caltable(mode='manual', execute=True)`; array-wide incoherence: pass with caveat; missing/over-flagged: stop |
| D-term amplitude & outliers (`T.dterms`) | `ms_calsol_stats({workdir}/dterms.D)` scalar `amp_median`, per-antenna `amp_mean`, `overall_flagged_frac`, `n_antennas_lost`, `outliers.amp_outliers_n_antennas` | `amp_median < 0.05`, all non-null `amp_mean[i] <= 0.20`, `overall_flagged_frac < 0.30`, `n_antennas_lost <= 3` beyond dead antennas from `calibrate` | `amp_median` `0.05..0.10`: pass with caveat; any `amp_mean[i] > 0.20`: retry to flag antenna manually; `amp_median > 0.10`, `overall_flagged_frac >= 0.30`, or `n_antennas_lost > 3` beyond dead antennas: stop (`T.dterms`) |
| Leakage poltype & PA coverage (`T.pa_coverage`) | `dterms.D` `polcal` entry in `{workdir}/stage_log.jsonl` (`measurement.poltype`, `params.field`) vs `ms_pol_cal_conditions({cal}).leakage_cal_candidates` | (`poltype == 'Df'` AND `effective_role_at_band == 'leakage_zero_pol'` AND `n_scans >= 1`) OR (`poltype == 'Df+QU'` on circular basis AND `n_scans >= 3` AND `pa_spread_deg >= 10.0`; record `T.pa_coverage` caveat if `pa_spread_deg < 60.0`) | valid `L2c` candidate exists in `{CAL_FIELDS}` -> retry `polcal-stage`; else stop |
| Xf solved (`T.xf`) | `ms_workflow_status` `polcal_solves_completed` + `ms_calsol_stats({workdir}/polangle.X)` when solved | holds `'Xf'` with `overall_flagged_frac < 0.30` whenever circular basis AND `angle_cal != 'none'` AND `pol_angle_calibrator.category == 'A'` AND `pol_angle_calibrator.pol_angle_deg != null` (report `phase_rms_deg`; never gate `phase_mean_deg`); otherwise report uncalibrated absolute EVPA | missing `'Xf'` when required -> retry; over-flagged -> stop |

Note as `not_checked` for `caveats`, with the reason that no tool measures them:
the sky EVPA residual after `Xf` and the `Df+QU` recovered Q/U (`09-polcal-execution.md` `## Why`).

## Stage 5 (`selfcal`): Pol tables in selfcal apply (`12-selfcal.md` Step 4 / `T.apply`)

With `stokes=IQUV`, selfcal's `applycal` (and any `S6` rollback re-apply)
rebuilds `CORRECTED_DATA` on the target, so it must carry the polarisation
tables again. On an `S2`/`S3` clean stop (no selfcal `applycal` executed), the
last `applycal` line on `{ms}` remains Stage 3b's `applycal` (pass; do not
retry).

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Pol tables in target's latest apply (`12-selfcal.md` `S4` / `T.apply`) | the last `applycal` line for `{ms}` in `{workdir}/stage_log.jsonl` (Read it), `measurement.pol_types` vs `ms_workflow_status` `polcal_solves_completed` | holds `Kcross` and `Df`, plus `Xf` whenever `'Xf'` is in `polcal_solves_completed` | retry, with the `pol_tables:` line |

## Stage 6: `image, IQUV continuum` (`11-imaging.md` Imaging algorithm)

`stokes=IQUV` only, after Stage 5 selfcal (or after Stage 4 if selfcal was
skipped; `imagename` is `<prefix>_sc1_iquv` when Stage 5 improved DR without
rollback, else `<Stage 4 delivered prefix>_iquv` after skip, `S2`/`S3` clean
stop, or verified `S5`/`S6` rollback). The image stage runs the same continuum
algorithm with `stokes='IQUV'`: `hogbom` seed, `multiscale` masked passes, mask
from Stokes I. Section 4 steps 1--3 and 5 apply to the delivered image
`<delivered>` (the two Stokes-I-only `T.gates` rows
`model_neg_to_pos_flux_ratio` and `negative_to_peak_ratio` return `UNAVAILABLE`
on `IQUV` and do not apply; if a remaining non-input `T.gates` row fails on
Stage 6 after Stage 4/5 already ran, emit `decision="stop_ask_user"` instead of
re-entering Stage 4's Stokes-I `noise-ladder.md` / Stage 5 `selfcal`).
Wideband (`fractional_span > 0.2`): the report says a frequency cube would
avoid bandwidth depolarization and allow RM synthesis.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Per-Stokes measures | `ms_image_stats(<delivered>.image.pbcor, psf_path, pb_level)` (where `<delivered>` is Stage 6's delivered prefix, e.g. `<prefix>_iquv_multiscale` or `_rN`) | status ok, `planes` present | rerun with a named change (section 4) |
| Stokes V near the noise | same, `planes`: V `abs(peak_jy) / rms_jy` (i.e. V `dynamic_range`, since `peak_jy` is signed on Stokes V) | `<= 5` (report it) | `abs(peak_jy) > 5 * rms_jy` (`V dynamic_range > 5`): stop and ask (`11-imaging.md` leakage check) |
| Q and U present | same, Q and U `peak_jy` | report it | none |

Read `<delivered>.png` and record `png_reviewed` as in section 4.
