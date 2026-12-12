# `stokes=IQUV` Stage Checks (`precal` pol scope, Stage 3b `polcal`, Stage 5 pol tables, Stage 6 IQUV cube)

Read this file only when `stokes=IQUV` (before checking Stage 2 `pol_scope`,
Stage 3b `polcal`, Stage 5 `pol_tables`, and Stage 6 `image, IQUV cube`).

## Stage 2 (`precal`): Polarisation scope (`commands/precal.md` step 6)

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Polarisation scope (`stokes=IQUV` only; `commands/precal.md` step 6) | handoff `pol_scope:` and `angle_cal:` lines | `pol_scope: on` with an `angle_cal` | line missing: stop. `off`: stop and ask the user whether a Stokes I only reduction is acceptable, with the reason from the line. On yes, continue with `stokes=I`; record the user's answer in `reason` |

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

## Stage 6: `image, IQUV cube` (`11-imaging.md`, "Polarization frequency cubes")

`stokes=IQUV` only, after every Stokes I stage. The cube is one hogbom pass with
`savemodel='none'`, so the Stokes I model in MODEL_DATA stays as it was. Pass
`spw: <surviving_spws>` (noting gap-aware / per-SPW channelization on
non-contiguous surviving SPWs) and enforce `phasecenter = bbox_center_j2000` on
multi-pointing mosaics; orchestrator retry cap is `<= 3`.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Cube measures | `ms_image_stats(<prefix>_iquv.image.pbcor, psf_path, pb_level)` | status ok, `planes` present | retry |
| Cube geometry & Nyquist (11 Step 3, 4 & 9) | same: `edge_pb_max`, `pixels_per_beam_minor`, `fov >= extent + 4.0 * pb_fwhm(nu_cube_min, D_min)` (tapered `1.15 * lambda / D_min`) | `edge_pb_max < 0.02` + `fov` padded `2.0 * pb_fwhm(nu_cube_min, D_min)` per side, `pixels_per_beam_minor >= 2.5` (prefer `>= 3.0`) | retry with `phasecenter = bbox_center_j2000`, `cell` at cube's imaged `nu_cube_max` (divisor `4`), `imsize` at cube's imaged `nu_cube_min` (`4.0 * pb_fwhm`, growing `imsize` by `+1.0 * pb_fwhm` per side if `edge_pb_max >= 0.02` persists) |
| Stokes V near the noise (11 "Quality gates (per-plane)") | same, `planes`: V `peak_jy` / `rms_jy` per plane | report it | V over 5 times its rms in every plane: stop and ask. 11 gives no number, so 5 is our rule: say so |
| Q and U present (same table) | same, Q and U `peak_jy` per plane | report it | none |

Read `<prefix>_iquv.png` and record `png_reviewed` as in section 4.
