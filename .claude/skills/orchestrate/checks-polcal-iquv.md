# `stokes=IQUV` Stage Checks (`precal` pol scope, Stage 3b `polcal`, Stage 5 pol tables, Stage 6 IQUV continuum)

Read this file only when `stokes=IQUV` (before checking Stage 2 `pol_scope`,
Stage 3b `polcal`, Stage 5 `pol_tables`, and Stage 6 `image, IQUV continuum`).

## Stage 2 (`precal`): Polarisation scope (`10-precal-workflow.md` `T.pol_scope`)

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Polarisation scope (`stokes=IQUV` only; `10-precal-workflow.md` `T.pol_scope`) | handoff `pol_scope:` and `angle_cal:` lines | `pol_scope: on` with `angle_cal: <field>` (`Df+Xf`) or `angle_cal: none` (`Df`-only; record uncalibrated absolute EVPA in `reason` and final `caveats`) | line missing: stop. `off`: stop and ask the user whether a Stokes I only reduction is acceptable, with the reason from the line. On yes, continue with `stokes=I`; record the user's answer in `reason` |

## Stage 3b: `polcal` (`09-polcal-execution.md`, "Decision summary")

`stokes=IQUV` only. Rows cite the skill heading, not a line.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Pol solves and the pol apply on the target recorded (`commands/polcal.md` steps 4-7) | `ms_workflow_status({ms}, workdir, stokes='IQUV')` `next_recommended_step` | `postcal_target_rfi` or `first_image` | retry |
| Kcross cross-SPW coherence & jump (09 "Decision summary") | `ms_calsol_stats({workdir}/kcross.K)` signed per-SPW `delay_median_ns` and `delay_abs_max_ns` | Cross-SPW coherence `MAD_spw_ns * 1e-9 * spw_bw_hz << 0.1` cycles (equivalently `MAD_spw_ns * spw_bw_ghz << 0.1`; static cable offsets calibrate out cleanly on any array/band); no SPW with `\|delay_ns - median_delay_ns\| * 1e-9 * spw_bw_hz > 0.25` cycles (`90 deg`; equivalently `* spw_bw_ghz > 0.25`) AND `\|delay_ns - median_delay_ns\| > 5 * MAD_spw_ns` | single-SPW outlier: retry `polcal-stage` to flag that SPW in `kcross.K` via `ms_flag_caltable(mode='manual')` or exclude that SPW; array-wide incoherence: pass and put it in the caveats ("Flag in summary") |
| D-term median amplitude (09 "Decision summary") | `ms_calsol_stats({workdir}/dterms.D)` `amp_median` | < 0.05 | 0.05 to 0.10: pass, and put it in the caveats. Over 0.10: stop and ask; 09 names no action there, so this stop is our rule: say so |
| D-term outlier antennas (09 "Decision summary") | same, `outliers.amp_outliers_n_antennas` and `amp_outliers_by_antenna` | report it | none |
| PA coverage of the leakage cal (09 "PA coverage for a `Df+QU` solve") | `ms_pol_cal_conditions({cal})` `leakage_calibrator.pa_spread_deg` | report it | none |
| Xf solved | same `ms_workflow_status` call, `polcal_solves_completed` | report whether it holds `Xf` | none |

Note as `not_checked` for `caveats`, with the reason that no tool measures them:
the Xf PA residual and the `Df+QU` recovered Q/U (09 "Decision summary").

## Stage 5 (`selfcal`): Pol tables in selfcal apply (`12-selfcal.md` Step 2)

With `stokes=IQUV`, selfcal's applycal rebuilds CORRECTED on the target, so it
must carry the polarisation tables again.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Pol tables in selfcal's apply (12 Step 2) | the last `applycal` line for `{ms}` in `{workdir}/stage_log.jsonl` (Read it), `measurement.pol_types` | holds `Kcross` and `Df` | retry, with the `pol_tables:` line |

## Stage 6: `image, IQUV continuum` (`11-imaging.md` Imaging algorithm)

`stokes=IQUV` only, after selfcal. The image stage runs the same algorithm with
`stokes='IQUV'`: `hogbom` seed, `multiscale` masked passes, mask from Stokes I.
Section 4 applies to the delivered image. Wideband
(`fractional_span > 0.2`): the report says a frequency cube would avoid
bandwidth depolarization and allow RM synthesis.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Per-Stokes measures | `ms_image_stats(<prefix>_iquv.image.pbcor, psf_path, pb_level)` | status ok, `planes` present | rerun with a named change (section 4) |
| Stokes V near the noise | same, `planes`: V `peak_jy` / `rms_jy` | report it | V over 5 times its rms: stop and ask. 11 gives no number, so 5 is our rule: say so |
| Q and U present | same, Q and U `peak_jy` | report it | none |

Read `<prefix>_iquv.png` and record `png_reviewed` as in section 4.
