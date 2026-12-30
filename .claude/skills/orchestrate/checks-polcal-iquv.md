# `stokes=IQUV` Stage Checks (`precal` pol scope, Stage 3b `polcal`, Stage 5 pol tables, Stage 6 IQUV continuum)

Read this file whenever `stokes` was not restricted to `'I'` (before checking
Stage 2 `T.pol_scope` feasibility, and when `{STOKES} == 'IQUV'` before Stage 3b
`polcal`, Stage 5 `pol_tables`, and Stage 6 `image, IQUV continuum`).

## Stage 2 (`precal`): Polarisation feasibility gate (`10-precal-workflow.md` `T.pol_scope`)

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Polarisation feasibility (`{STOKES_REQ} != 'I'`; `10-precal-workflow.md` `T.pol_scope`) | handoff `pol_scope:` and `angle_cal:` lines cross-checked against `ms_spectral_window_list({cal})` (4-corr circular) + `ms_pol_cal_conditions({cal})` (Cat A angle cal with `pol_angle_deg != null` in `{CAL_FIELDS}`, plus `leakage_zero_pol >= 1` scan OR circular cal `>= 3` scans & `pa_spread_deg >= 30.0`) | `pol_scope: on` with `angle_cal: <Cat A field>` matching tool outputs -> set `{STOKES} = 'IQUV'`. Verified `pol_scope: off` (missing prerequisite) when `{STOKES_REQ} == 'auto'` -> set `{STOKES} = 'I'`, record reason in `reason` and final `caveats`, continue Stokes I without stopping | line missing or handoff disagrees with measured `T.pol_scope`: stop. Verified `pol_scope: off` when user explicitly passed `stokes=IQUV`: stop and ask whether Stokes I only is acceptable, quoting the missing prerequisite; on yes, continue with `{STOKES} = 'I'` |

## Stage 3b: `polcal` (`09-polcal-execution.md` Polcal algorithm and Thresholds)

`stokes=IQUV` only. Rows cite `T.*` rows in `09-polcal-execution.md`. If `polcal-stage` hit a terminal hard stop (`T.pa_coverage` infeasible `< 30 deg` / `< 3` scans, missing Category A angle cal, linear feeds, `T.model` redo calibration, or `T.dterms` `amp_median > 0.10`), stop and ask the user (`stop_ask_user`) rather than retrying.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Pol solves and target pol apply recorded (`T.done`) | `ms_workflow_status({ms}, workdir, stokes='IQUV')` `next_recommended_step`, `pol_applied_target`, plus latest target `applycal` on `{ms}` in `{workdir}/stage_log.jsonl` `measurement.pol_types` | `next_recommended_step in ('postcal_target_rfi', 'first_image', 'selfcal_or_done')`, `pol_applied_target == true`, and `measurement.pol_types` holds `Kcross`, `Df`, and `Xf` | terminal hard stop in handoff -> stop; execution/omission fail -> retry |
| Kcross validity & cross-SPW check (`T.kcross`) | `ms_calsol_stats({workdir}/kcross.K)` `delay_abs_max_ns`, `overall_flagged_frac`, signed per-SPW `delay_median_ns` | `delay_abs_max_ns != null`, `overall_flagged_frac < 0.30`; for `n_spw >= 2`: per-baseband `mad_m * bw_ghz < 0.10` and no SPW with `|m_i - med_m| * bw_ghz > 0.25` AND `|m_i - med_m| > 5 * mad_m` | single-SPW outlier: retry `polcal-stage` to flag that SPW in `kcross.K` via `ms_flag_caltable(mode='manual', execute=True)`; array-wide incoherence: pass with caveat; missing/over-flagged: stop |
| D-term amplitude & outliers (`T.dterms`) | `ms_calsol_stats({workdir}/dterms.D)` scalar `amp_median`, per-antenna `amp_mean`, `overall_flagged_frac`, `n_antennas_lost`, `outliers.amp_outliers_n_antennas` | `amp_median != null`, `amp_median < 0.05`, all non-null `amp_mean[i] <= 0.20`, `overall_flagged_frac < 0.30`, newly lost antennas `<= max(3, int(0.15 * N_ANT))` beyond dead antennas from `calibrate` | `amp_median` `0.05..0.10`: pass with caveat; any `amp_mean[i] > 0.20`: retry to flag antenna manually; `amp_median == null`, `amp_median > 0.10`, `overall_flagged_frac >= 0.30`, or newly lost antennas `> max(3, int(0.15 * N_ANT))` beyond dead antennas: stop (`T.dterms`) |
| Leakage poltype & PA coverage (`T.pa_coverage`) | `dterms.D` `polcal` entry in `{workdir}/stage_log.jsonl` (`measurement.poltype`, `params.field`) vs `ms_pol_cal_conditions({cal}).leakage_cal_candidates` | (`poltype == 'Df'` AND `effective_role_at_band == 'leakage_zero_pol'` AND `n_scans >= 1`) OR (`poltype == 'Df+QU'` on circular basis AND `n_scans >= 3` AND `pa_spread_deg >= 30.0`; record `T.pa_coverage` caveat if `pa_spread_deg < 60.0`) | valid `L2c` candidate exists in `{CAL_FIELDS}` -> retry `polcal-stage`; else stop |
| Xf solved (`T.xf`) | `ms_workflow_status` `polcal_solves_completed` + `ms_calsol_stats({workdir}/polangle.X)` | holds `'Xf'` with `amp_median != null` and `overall_flagged_frac < 0.30` (report `phase_rms_deg`; never gate `phase_mean_deg`) | missing `'Xf'` -> retry; over-flagged -> stop |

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
| Pol tables in target's latest apply (`12-selfcal.md` `S4` / `T.apply`) | the last `applycal` line for `{ms}` in `{workdir}/stage_log.jsonl` (Read it), `measurement.pol_types` | holds `Kcross`, `Df`, and `Xf` | retry, with the `pol_tables:` line |

## Stage 6: `image, IQUV continuum` (`11-imaging.md` Imaging algorithm)

`stokes=IQUV` only, after Stage 5 selfcal (or after Stage 4 if selfcal was
skipped; `imagename` is `<prefix>_sc1_iquv` when Stage 5 improved DR without
rollback, else `<Stage 4 delivered prefix>_iquv` after skip, `S2`/`S3` clean
stop, or verified `S5`/`S6` rollback). The image stage runs the same continuum
algorithm with `stokes='IQUV'`: `hogbom` seed, `multiscale` masked passes, mask
from Stokes I. Apply Section 4 **hygiene** (`converged == True`, `stopcode in
(2, 8)`, masked pass) and **input-geometry** (`edge_pb_max < 0.02`, `fov`,
`pixels_per_beam_minor >= 2.5`) checks only -- do **not** re-fail Stage 6 on
Stokes-I thermal/deconvolution `residual_*` gates (already settled in Stage 4/5
or broadened by wideband `nterms=1` vs `mtmfs`); record any Stokes-I DR or
wideband `nterms=1` residual in caveats instead. Wideband (`fractional_span >
0.2`): the report says a frequency cube would avoid bandwidth depolarization
and allow RM synthesis.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Per-Stokes measures | `ms_image_stats(<delivered>.image.pbcor, psf_path, pb_level)` (where `<delivered>` is Stage 6's delivered prefix, e.g. `<prefix>_iquv_multiscale` or `_rN`) | status ok, `planes` present | rerun with a named change (section 4) |
| Q, U, V thermal noise | same, `planes` for `Q`, `U`, `V`: `residual_rms_jy` vs Stage 4 `thermal_rms_jy` (skip ratio if `thermal_rms_jy` is `UNAVAILABLE`) | `<= 2 * thermal_rms_jy` (report per-plane `residual_rms_jy`) | `> 2 * thermal_rms_jy` on Q/U/V: record in caveats (and stop only if severe leakage / uncalibrated pol) |
| Stokes V noise floor (flat-noise diagnostic) | same, `planes` for `V`: `flat_noise_rms_jy`, `residual_rms_jy`, `flat_noise_peak_jy`, `flat_noise_dynamic_range` (on sibling flat-noise `.image`, NOT `1/PB`-amplified `.image.pbcor`) | report as the empirical thermal noise measure (and `abs(V.flat_noise_peak_jy) / abs(I.flat_noise_peak_jy)` when bright); note elevated localized V in caveats (beam squint, residual leakage, or intrinsic circular pol) | none (diagnostic only -- never `stop_ask_user` on Stokes V alone) |
| Q and U present | same, Q and U `peak_jy` and `flat_noise_dynamic_range` | report it | none |

Read `<delivered>.png` and record `png_reviewed` as in section 4.
