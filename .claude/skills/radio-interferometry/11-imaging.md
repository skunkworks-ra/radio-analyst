# 11 -- Target Imaging

## Purpose

Image the target after `applycal` has written `CORRECTED_DATA` (Phase 3).
"Imaging algorithm" decides every step. "Thresholds" holds every number the
algorithm uses, once. The Step sections after them are recipes: how to set
parameters and call the tools. Self-calibration (Phase 4) is out of scope.

---

## Imaging algorithm

Continuum, `specmode='mfs'`, Stokes `I` or `IQUV`. Threshold names (`T.x`)
are rows of "Thresholds" below.

```
A1.  Set fields, Stokes, data column (Step 0).
A2.  Coherence (Step 0.5, T.coherence) and time outliers (T.time_outlier)
     are checked before this stage: by the orchestrator, or in E4 and E6 of
     SKILL.md on a standalone run. Failed -> do not image.
A3.  Spectrum check on target (Step 0.5, T.spectrum). Fail -> stop,
     report "run postcal" (RFI triage is 13-postcal-rfi-flagging.md).
A4.  Cube requested -> derive parameters (A5 / Steps 3-7), run one pass
     ('hogbom' or 'multiscale'; Polarization frequency cubes section for
     IQUV), verify convergence (A7) and per-plane ms_image_stats (not
     covered by continuum loop A6-A13). Stop.
A5.  Work out cell, imsize, phasecenter, gridder, threshold (Steps 3-7).
A6.  Phase A seed (Step 2 pass table). Never delivered.
A7.  After every ms_tclean (except Phase C in A12, where non-convergence
     rejects Phase C and falls back to kept_B): stopcode 2 or 8 -> go on.
     7 -> stop and report. 1, 5, 6 -> recovery (Step 8), at most T.retry,
     else stop and report. Then ms_image_stats (Step 9).
A8.  Phase B round N (N is the number of the round being run; 1 first):
     ms_make_mask -> ms_tclean (Step 2 pass table) -> ms_image_stats.
A9.  T.positivity triggered (model_neg_to_pos_flux_ratio >= 0.25, Stokes I):
     N = 1 -> stop and report (no earlier masked round). N > 1 -> move
     round N <prefix>.* to {WORKDIR}/rejected/, keep round N-1, go to A12.
A10. Evaluate all counted gates (T.gates) on Phase B round N:
     - If ALL counted gates pass AND {STOKES} == 'I' AND dynamic_range >= 30
       AND args do NOT say `model_pass: if_gate_fails` -> go to A12
       (populate MODEL_DATA for selfcal).
     - Elif ALL counted gates pass -> go to A13 (deliver Phase B round N
       without a MODEL_DATA pass).
     - Else (one or more counted gates failed) -> go to A11.
A11. T.continue holds -> N = N + 1, go to A8. Otherwise go to A12.
A12. Reached from A9, A10 (branch 1), or A11; this step always applies when
     reached from A9 or A11, even with `model_pass: if_gate_fails` (a gate
     failed, so selfcal may follow). Let kept_B be the kept Phase B round
     (round N-1 from A9, else round N).
     1. If T.phaseC is met on kept_B -> run Phase C once
        (<name>_<deconvolver>, Step 2 pass table: T.nsigma Phase C, Phase C
        threshold, savemodel='modelcolumn' on Stokes I when kept_B
        dynamic_range >= 30 else 'none'), then read stopcode and (if
        converged) run ms_image_stats. Override A7 for Phase C: do NOT stop
        the run or burn T.retry if Phase C fails to converge. Reject Phase C
        when ANY of the following hold:
        - Phase C did not converge (stopcode not in (2, 8));
        - (Stokes I) T.positivity triggered (model_neg_to_pos_flux_ratio >= 0.25);
        - (Stokes I) Phase C failed the bowl gate when kept_B passed it;
        - (Stokes I) Phase C model_neg_to_pos_flux_ratio > kept_B's and
          Phase C sigma_res >= kept_B's.
        If rejected -> move any remaining Phase C <name>_<deconvolver>.*
        products to {WORKDIR}/rejected/ and fall back to kept_B.
        If accepted -> <name>_<deconvolver> is the kept pass.
     2. If {STOKES} == 'I' AND the kept pass has dynamic_range >= 30 AND
        Phase C was skipped, rejected, OR accepted with savemodel='none' ->
        run <name>_<deconvolver> once using the kept pass's mask/usemask,
        nsigma, and threshold ('0mJy' for kept_B; Phase C threshold for an
        accepted Phase C) with savemodel='modelcolumn' (check A7 +
        ms_image_stats) so {VIS} MODEL_DATA matches the delivered
        <name>_<deconvolver> image (never leave rejected Phase C MODEL_DATA
        in {VIS}).
     Go to A13.
A13. If {STOKES} == 'I' AND T.outerpb met AND no peel done yet -> run
     outer-beam procedure (Step 2).
     - Observed pointing added to field -> mark peel done (T.peel), move
       pre-retry <name>_* image products (never .ms) to {WORKDIR}/rejected/,
       reset N = 1, go to A5.
     - Peeled data improve dirty science-beam RMS -> mark peel done (T.peel),
       move pre-peel <name>_* image products (never .ms) to
       {WORKDIR}/rejected/, reset N = 1, set {VIS} =
       '<workdir>/target_peeled.ms' and {DATACOLUMN} = 'corrected', go to A6.
     Otherwise go to A14.
A14. Done. Deliver the last kept pass. Emit the Step 9 handoff block
     (including peeled_ms_path), every failing counted gate (metric, value,
     limit), and every reported-only number (T.report).
```

Side rules:
- A delivered pass has `converged=True` (`stopcode` 2 or 8). Converged alone is
  not done.
- A tool call fails (`ms_make_mask` or `ms_tclean` error, `status=crashed`):
  fix the cause and retry, at most T.retry, else stop and report.
- Phase A is never handed back as the image. `passes: 1` (Phase A only) is for
  diagnostic images such as the noise-ladder calibrator check.
- Noise over 2 x thermal is reported as a failing gate. Finding its cause
  (calibration, RFI, thermal estimate, dynamic range) is the orchestrator's
  noise ladder, not this stage.

---

## Thresholds

Throughout this table, `sigma_res` denotes `residual_out_mask_rms_jy` (falling
back to `residual_rms_jy` when `residual_out_mask_rms_jy` is `null` /
`UNAVAILABLE`).

| Name | Rule |
|---|---|
| `T.coherence` | phase cal `phase_rms_deg < 30`; phase cal `amp_robust_std < 0.2 * amp_median`; target `amp_median > 0` and `amp_robust_std` not much larger than `amp_median` (orchestrator after calibrate, or standalone `E4`) |
| `T.spectrum` | continuum SPWs: `chan_diff_std_over_mad < 1.5`, `max_spw_chan_diff_std_over_mad < 1.8`, `chan_diff_gt10sigma_frac < 0.001` (`ms_spw_amp_severity`) |
| `T.time_outlier` | no integration with `npts >= 0.25 * median_npts` and `ratio_to_median >= 2.0` (orchestrator, or standalone `E6`; not measured by this stage) |
| `T.nsigma` | Phase A: `5.0` `mtmfs` mosaic, `3.5` `hogbom` mosaic, `3.0` single pointing. Phase B: `2.5` (`2.0` once bright sidelobes drop). Empty-mask round: `3.0`. Phase C: `1.5` |
| `T.positivity` | `model_neg_to_pos_flux_ratio >= 0.25` (Stokes I fail trigger; passing requires `< 0.25`) |
| `T.continue` | (`ms_make_mask`) ((`residual_out_mask_peak_snr >= 5.0`) OR ((`N == 1` OR `mask_growth_fraction >= 0.05`) AND `sigma_res` dropped `>= 15%` vs prior pass, skipped if prior `sigma_res` is `null`/0)) AND `mask_fraction_in_pb <= 0.50` AND `N < 4` |
| `T.phaseC` | `residual_in_mask_peak_snr >= 3.5` OR `residual_in_to_out_rms_ratio >= 1.5` OR `residual_in_model_rms_ratio >= 1.5` |
| `T.outerpb` | `residual_outer_pb_peak_snr >= 20` AND (`thermal_rms_jy == null` OR `sigma_res > 1.3 * thermal_rms_jy`) (Stokes I only) |
| `T.retry` | `<= 2` recoveries per failed call or failed convergence, per image-stage run. Orchestrator: `<= 3` image-stage retries |
| `T.gates` (counted) | `converged == True`; `edge_pb_max < 0.02` AND `fov >= extent + 4.0 * pb_fwhm(nu_low, D_min)`; `pixels_per_beam_minor >= 2.5`; `model_neg_to_pos_flux_ratio < 0.25` (Stokes I; skipped when `UNAVAILABLE` on `stokes='IQUV'`); `residual_out_mask_peak_snr < 5.0`; `residual_in_mask_peak_snr < 3.5`; `residual_in_to_out_rms_ratio < 1.5`; `residual_in_model_rms_ratio < 1.5`; `sigma_res <= 2 * thermal_rms_jy` (skipped when `thermal_rms_jy` is `null` / `UNAVAILABLE` -- record `thermal_rms_jy: not_checked (UNAVAILABLE)` in caveats); bowl gate: `abs(min(0, flat_noise_min_jy)) <= max(0.05 * flat_noise_peak_jy, 5.5 * sigma_res)` (Stokes I; fail when `>`; skipped when ANY of `flat_noise_min_jy`, `flat_noise_peak_jy`, or `sigma_res` is `null` / `UNAVAILABLE` -- expected on `stokes='IQUV'`, record `bowl_gate: not_checked (UNAVAILABLE)` in caveats if missing on Stokes I) |
| `T.report` (not counted) | `mask_growth_fraction`, `mask_fraction_in_pb`, `residual_dynamic_range`, `dynamic_range` and `detection`, `beam_major_arcsec`, `peak_jy`, `flat_noise_peak_jy`, `flat_noise_min_jy`, `negative_to_peak_ratio`, `residual_outer_pb_peak_*`, `model_neg_to_pos_peak_ratio`, `model_neg_pixel_fraction`, `model_outer_pb_flux_frac` |
| `T.peel` | peel cutout `model_neg_to_pos_flux_ratio < 0.30` before `uvsub`; Stokes I only; at most one peel / outer-beam retry per run |

---

## Placeholder reference

All placeholders are populated from Phase 1–2 tool outputs before calling `ms_tclean`.
Before every `ms_tclean` or `ms_make_mask` call, record a one-line Pre-Call Provenance
Gate check (`parameter | tool_name -> exact_returned_value | value_to_pass`) for
`field`, `spw`, `phasecenter`, `cell`, `imsize`, `deconvolver`, and `threshold`/`nsigma`
so no parameter is filled from memory. Never import or run `casatasks` or `casatools`
directly in bash (not even for read-only inspection, diagnostics, or scratch-MS tests).

| Placeholder | Source tool | What to extract |
|---|---|---|
| `{VIS}` | provided | calibrated MS path (full MS after `applycal`, or a pre-calibrated split target MS; never `calibrators.ms`) |
| `{DATACOLUMN}` | Step 0 | `'corrected'` (default) on full MSs after `applycal`; `'data'` on pre-calibrated/split MSs whose calibrated visibilities live in `DATA` (never run `applycal` with empty `gaintable=[]` to materialize `CORRECTED_DATA`) |
| `{TARGET_FIELD}` | Step 0 | field **names**, comma-separated, e.g. `'SRC_C1,SRC_C2'` (never numeric IDs; `07-calibration-execution.md` side rule) |
| `{IS_MOSAIC}` | Step 0 | True if imaging multiple pointings together |
| `{STOKES}` | Step 0 | the `stokes:` argument; omitted -> `'I'`, also when polcal ran |
| `{POINTING_CENTERS}` | `ms_field_list` | RA/Dec of each target pointing and `mosaic_groups[]` (`extent_ra_arcmin`, `extent_dec_arcmin`, `max_extent_arcmin`) |
| `{PHASECENTER}` | `ms_field_list` | `mosaic_groups[].bbox_center_j2000` (MANDATORY on every multi-pointing mosaic; check `central_field_id` / `central_field_name` / `central_field_offset_arcmin` for hollow mosaics) |
| `{SURVIVING_SPWS}` | `postcal` / `ms_spw_amp_severity` | comma-separated clean continuum SPWs (or `''` if all SPWs are clean; strip any `:chan` suffix before `ms_spw_amp_severity`, keeping `:chan` intact for `ms_tclean`) |
| `{MAX_BASELINE_M}` | `ms_baseline_lengths` | `max_baseline_m` |
| `{CENTER_FREQ_HZ}` | `ms_radiometer_estimate` | `center_freq_hz` (also read `min_freq_hz` for PB `imsize` and `max_freq_hz` for wideband/cube `cell`) |
| `{BANDWIDTH_HZ}` | `ms_radiometer_estimate` | `total_bw_hz` (`eff_bw_hz` is unflagged effective bandwidth; for thermal RMS only) |
| `{FRACTIONAL_SPAN}` | `ms_radiometer_estimate` | `fractional_span` (`freq_span_hz / center_freq_hz` across `min_freq_hz..max_freq_hz`; use for wideband `mtmfs` trigger) |
| `{DISH_DIAMETER_M}` | `ms_antenna_list` | smallest active dish diameter `D_min` (`min(diameter_m)` across unflagged antennas on heterogeneous arrays; equals `dish_diameter_m` on homogeneous arrays) |
| `{TELESCOPE}` | `ms_radiometer_estimate` | `telescope_name` (also in `ms_observation_info`) |
| `{N_ANT}` | `ms_radiometer_estimate` | `n_ant_unflagged` |
| `{T_ON_SOURCE_S}` | `ms_radiometer_estimate` | `on_source_s` (median per pointing for a mosaic; Step 7) |
| `{THERMAL_RMS_JY}` | `ms_radiometer_estimate` | `thermal_rms_jy` (Step 7) |
| `{WORKDIR}` | provided | directory for image output |

---

## Step 0 — Field selection and Stokes

Decide what to image before deriving any parameter: field selection sets the
gridder, the image size, and whether a mosaic is needed. Take both from the run
arguments. In `mode: batch` (or any unattended / orchestrated / stage-subagent
run), never pause to ask -- apply the defaults below and state them in the
report. Only in `mode: interactive` when the request specifies neither fields
nor Stokes may you ask before proceeding; otherwise use the defaults below and
state them in the report.

1. **Fields.** The target fields named for the run. If none were named, all
   target fields from `ms_field_list`: one mosaic when they are pointings of one
   source, one image per source when they are separate sources.

2. **Stokes.** The `stokes:` argument; omitted -> `'I'`, also when polcal
   ran. After polcal, make the Stokes I image first (selfcal needs its
   model), then run this algorithm again with `stokes: IQUV` and
   `imagename: <accepted Stokes I prefix>_iquv`. IQUV continuum runs the imaging algorithm: `'hogbom'` seed, then
   `'multiscale'` masked passes (`ms_make_mask` takes islands from Stokes I
   and broadcasts the mask to all planes). `mtmfs` cannot image Q and U, so wideband IQUV
   (`{FRACTIONAL_SPAN} > 0.2`) uses the same deconvolvers; then say in the
   report that a frequency cube would avoid bandwidth depolarization and
   allow RM synthesis.

3. **Data column (`{DATACOLUMN}`).** Use `datacolumn='corrected'` (the
   default) on full MSs where `applycal` wrote `CORRECTED_DATA`. On a
   pre-calibrated / split MS whose calibrated visibilities already live in
   `DATA` (e.g. standard `split(datacolumn='corrected')` output with no
   `CORRECTED_DATA` column), pass `datacolumn='data'` to `ms_tclean` (and
   `datacolumn='DATA'` to `ms_spw_amp_severity`). **Never** run `applycal` with
   empty `gaintable=[]` to copy `DATA` into `CORRECTED_DATA` (`parang=True`
   would double-rotate parallactic angle, and empty `gaintable` is rejected).

Record the values as `{TARGET_FIELD}`, `{IS_MOSAIC}`, `{STOKES}`, and `{DATACOLUMN}`.

---

## Step 0.5 — CORRECTED coherence and spectrum checks (before any tclean)

Imaging cannot fix incoherent or RFI-laden `CORRECTED_DATA`: the brightest
residual spike of incoherent data looks like a source.

1. Coherence on phase cal and target, with the same in-band channels as the
   gain and delay solves, checked against `T.coherence`. This runs
   before imaging (A2). Do not report any peak as a detection when
   it failed.
2. Spectrum, on continuum SPWs only (never spectral-line or maser SPWs, never
   rest-frequency line windows): `ms_spw_amp_severity(ms_path,
   datacolumn=('DATA' if {DATACOLUMN} == 'data' else 'CORRECTED_DATA'),
   field='{TARGET_FIELD}', spw=<{SURVIVING_SPWS} stripped of any :chan suffix>,
   workdir={WORKDIR})`, checked against `T.spectrum` (keep any `:chan` suffix
   in `{SURVIVING_SPWS}` intact for `ms_tclean`).
3. Pass -> Step 1. Fail -> stop and report "run postcal" (A3). RFI triage
   and `{SURVIVING_SPWS}` come from 13-postcal-rfi-flagging.md.

Reading the metrics: `chan_diff_*` uses adjacent-channel differences
(`|V(ch) - V(ch-1)| / sqrt(2)`), which cancel smooth sky emission and expose
narrow-band or burst RFI. `chan_diff_std_over_mad` ignores one common noise
level only: uneven noise across the pooled SPWs or times raises it by itself
(about 1.2 for a 2x noise spread); mixed channel widths across pooled SPWs also
inflate global `chan_diff_std_over_mad` (check per-SPW values and
`chan_diff_noise_density`), and a bright off-axis continuum source on long
baselines (adjacent-channel fringe shift `2*pi*B*theta*Delta_nu/c ~ 1 rad`) can
elevate `chan_diff_*` without RFI. `spw_noise_density_ratio` and
`spw_rms_ratio` are reported only: a smooth gradient across the band is
physical; look only at a jump in one SPW.

---

## Step 1 — Choose imaging mode

Determine `specmode` before deriving any other parameter.

| Condition | `specmode` | Notes |
|---|---|---|
| Single SPW or multiple SPWs aggregated, continuum science (including wideband `mtmfs` mosaics) | `'mfs'` | Standard continuum MFS (fast; do NOT use cube-mode `'mvc'` for routine continuum imaging) |
| Spectral line science or per-channel / IQUV polarization cube requested | `'cube'` | Per-plane cube |

Default to `'mfs'` unless the user explicitly asks for a cube.

---

## Step 2 — Deconvolver and pass parameters

| Pass | `deconvolver` |
|---|---|
| Cube (A4) | `'hogbom'` or `'multiscale'`, one pass |
| Phase A, `{FRACTIONAL_SPAN} > 0.2`, Stokes I | `'mtmfs'`, `nterms=2` |
| Phase A, otherwise | `'hogbom'` |
| Phase B and C, `{FRACTIONAL_SPAN} > 0.2`, Stokes I | `'mtmfs'`, `nterms=2`, with `scales` |
| Phase B and C, otherwise (including all IQUV) | `'multiscale'` with `scales` |
| Multiscale still leaves extended flux in the residual | `'asp'` (last resort; expensive; say so in the report) |

`{FRACTIONAL_SPAN}` is `freq_span_hz / center_freq_hz` over the surviving
SPWs. `mtmfs` with `nterms > 1` is Stokes I only (Step 0, Stokes).
`scales = round(k * B)` for `k = 0, 1, 3, 5`, with
`B = beam_major_arcsec / {CELL}` from Phase A, in pixels, 0 first.

**Pass table** (all passes: `datacolumn={DATACOLUMN}`, `spw={SURVIVING_SPWS}`,
`phasecenter={PHASECENTER}` on mosaics, `pblimit=-0.01` mosaic or `-0.1`
single pointing):

| | Phase A (seed) | Phase B round N | Phase C |
|---|---|---|---|
| `imagename` | `<name>_hogbom` (`<name>_mtmfs_init`) | `<name>_<deconvolver>_rN` | `<name>_<deconvolver>` |
| `usemask` | `'pb'`, `pbmask=0.1` | `'user'`, `mask=<name>_rN.mask` | `'user'`, mask of the kept Phase B round |
| `nsigma` | `T.nsigma` Phase A | `T.nsigma` Phase B | `T.nsigma` Phase C |
| `threshold` | `'0mJy'`; `nsigma` stops the pass | `'0mJy'`; `nsigma` stops the round | `max(2 * thermal_rms_jy, 1.5 * sigma_res)` when `thermal_rms_jy != null` and `sigma_res != null`, else `1.5 * sigma_res` (else `'0mJy'`), of the kept Phase B round, in mJy |
| `savemodel` | `'none'` | `'none'` | `'modelcolumn'` on Stokes I when `dynamic_range >= 30`, else `'none'` (A12, Step 8; also used by A12 Step 2 when Phase C is skipped, rejected, or accepted with `'none'`) |

**Mask for Phase B round N:**
1. `ms_make_mask(image_path=<previous pass>.image` (`.image.tt0` for `mtmfs`;
   never `.pbcor`)`, mask_path=<name>_rN.mask, prior_mask=<round N-1 mask, if
   N > 1>, workdir={WORKDIR}, pb_level=0.1` (user `pbmask` if given)`,
   png_path=<name>_rN_mask.png, execute=True)`. On IQUV images it takes
   islands from Stokes I and broadcasts the mask to all planes.
2. N >= 3 and `residual_out_mask_peak_snr >= 5.0` -> add `atrous_do=True`
   and/or `thresh_pix=4.0, thresh_isl=2.5`.
3. `mask_pixels == 0` -> this round uses `usemask='pb'`, `pbmask=0.1`,
   `T.nsigma` empty-mask round. Never pass an empty mask (`stopcode=7`).

Never: `pb_level=0.01` with `mtmfs`; `usemask='auto-multithresh'` (`ms_tclean`
rejects it).

**Primary-beam levels on mosaics.** `pblimit=-0.01` keeps the outer beam and
first sidelobe visible. `pbmask=0.1` (Phase A) and `pb_level=0.1` (masks and
`ms_image_stats`) keep cleaning and the science numbers inside `PB >= 0.1`.
`ms_image_stats` reports the outer beam (`0 < PB < 0.1`) separately as
`residual_outer_pb_peak_*`.

### Outer-beam source procedure (A13)

Runs on `{STOKES} == 'I'` only, at most once per run (`T.peel`).
`ms_image_stats` reports only the brightest outer-beam peak, so only that
source is handled.

1. `T.outerpb` not met -> report the peak position and SNR (`peeled_ms_path:
   none`). Done.
2. Cross-match `(residual_outer_pb_peak_ra_deg, residual_outer_pb_peak_dec_deg)`
   against `ms_field_list`. It is the phase cal or another observed pointing
   -> add that pointing to `field`, mark peel done (`T.peel`), move pre-retry
   `<name>_*` image products (never `.ms`) to `{WORKDIR}/rejected/`, reset
   `N = 1` (fresh masks), and go to `A5` (recompute Steps 3--7 for the expanded
   `field`).
   - **Outlier field (`outlierfile`, optional alternative to peeling):** Pass a
     CASA outlier-field text file centered on `residual_outer_pb_peak_j2000`
     via `outlierfile=<path>` to `ms_tclean`. On `gridder='mosaic'` runs,
     always set `gridder=standard` inside the outlier file (inheriting
     `gridder='mosaic'` on an off-axis cutout that excludes pointing centers
     aborts CASA `MosaicFTNew` with zero weights).
3. Otherwise peel it (every `execute=False` call runs via `run-step.sh`):
   1. Split to a new MS path inside `{WORKDIR}` (default
      `'<workdir>/target_peeled.ms'`; `ms_casa_task` refuses an existing MS
      path, so pick a fresh suffix if needed):
      `ms_casa_task(task='split', params={'vis': ms_path, 'outputvis':
      '<workdir>/target_peeled.ms', 'field': <target>, 'datacolumn':
      {DATACOLUMN}}, workdir={WORKDIR}, execute=False)`, then
      `ms_casa_task(task='clearcal', params={'vis':
      '<workdir>/target_peeled.ms', 'addmodel': False}, workdir={WORKDIR},
      execute=False)`.
   2. One `ms_tclean(ms_path='<workdir>/target_peeled.ms',
      imagename='<workdir>/peel_cutout', field=<target>,
      datacolumn='corrected', spw={SURVIVING_SPWS}, gridder='standard',
      phasecenter=<residual_outer_pb_peak_j2000>, specmode='mfs',
      deconvolver=('mtmfs' if {FRACTIONAL_SPAN} > 0.2 else 'hogbom'),
      nterms=2 [only when deconvolver='mtmfs'], imsize=[128, 128], cell=<CELL>,
      pblimit=-0.01, pbmask=0.0, usemask='user', mask=<tight mask around the
      source only>, niter=500, threshold=<above the cutout sidelobe floor>,
      savemodel='modelcolumn', workdir={WORKDIR}, execute=False)`.
   3. Check the cutout model against `T.peel`. Fail -> do not subtract; report
      (`peeled_ms_path: none`).
   4. `ms_casa_task(task='uvsub', params={'vis': '<workdir>/target_peeled.ms'},
      workdir={WORKDIR}, execute=False)`, then `ms_casa_task(task='delmod',
      params={'vis': '<workdir>/target_peeled.ms', 'otf': True, 'scr': True},
      workdir={WORKDIR}, execute=False)`.
   5. Dirty image (`niter=0`, `spw={SURVIVING_SPWS}`, `datacolumn='corrected'`)
      of `target_peeled.ms`; compare the source peak and the science-beam
      (`PB >= 0.1`) dirty RMS with the unpeeled data's dirty image (`niter=0`,
      `spw={SURVIVING_SPWS}`, `datacolumn={DATACOLUMN}`).
   6. RMS lower -> mark peel done (`T.peel`), move pre-peel `<name>_*` image
      products (never `.ms`) to `{WORKDIR}/rejected/`, reset `N = 1` (fresh
      masks), set `{VIS}` = `'<workdir>/target_peeled.ms'`, `{DATACOLUMN}` =
      `'corrected'`, record `peeled_ms_path` and before/after dirty RMS, go to
      `A6`. Else keep the unpeeled image (`peeled_ms_path: none`) and report
      the before and after numbers.
   7. Large residual flux left at the source after step 5 (pointings see
      different beam gains) -> FIRST reset `CORRECTED_DATA = DATA` and clear
      any scratch/OTF model via `ms_casa_task(task='clearcal', params={'vis':
      '<workdir>/target_peeled.ms', 'addmodel': False}, workdir={WORKDIR},
      execute=False)` and `ms_casa_task(task='delmod', params={'vis':
      '<workdir>/target_peeled.ms', 'otf': True, 'scr': True},
      workdir={WORKDIR}, execute=False)`. Then peel each pointing separately
      (`datacolumn='corrected'`, `gridder='standard'`, same `phasecenter`,
      `deconvolver='mtmfs', nterms=2` when `{FRACTIONAL_SPAN} > 0.2` else
      `'hogbom'`, `savemodel='modelcolumn'`), then one `uvsub` + `delmod` +
      dirty check. Before that `uvsub`, populate `MODEL_DATA` for every field
      in `target_peeled.ms` (run `niter=0, savemodel='modelcolumn'` on any
      pointing skipped from peeling so its `MODEL_DATA` is `0+0j`, never CASA's
      `1+0j` default for unselected fields).
   8. **Downstream handoff when peeling is kept (`peeled_ms_path != none`):**
      Always emit `peeled_ms_path: <abs path>` and the before/after dirty
      science-beam RMS in the Step 9 handoff block. Note explicitly that
      `target_peeled.ms` holds peeled visibilities in `CORRECTED_DATA` while
      its `DATA` column holds unpeeled calibrated visibilities (and the
      original `{VIS}` is unmodified): downstream selfcal (`12-selfcal.md`,
      where `gaincal`/`applycal` read `DATA`) cannot run directly on
      `target_peeled.ms` (would un-peel `CORRECTED_DATA`) or original `{VIS}`
      (lacks matching `MODEL_DATA`) without first splitting peeled
      `CORRECTED_DATA` into a new `DATA`-only MS, and any downstream
      `image_iquv` must note the Stokes-I-only peel rather than assuming
      original `{VIS}` was peeled.

---

## Step 3 -- Derive cell size

```
# For specmode='cube' imaging a narrow sub-band of a wideband SPW, use the
# cube's imaged frequency bounds [nu_cube_min, nu_cube_max] (nu_cube_max here)
# rather than the entire wideband SPW's max_freq_hz.
freq_ref_hz      = nu_cube_max if specmode == 'cube' else (max_freq_hz if {FRACTIONAL_SPAN} > 0.2 else {CENTER_FREQ_HZ})
lambda_ref_m     = c / freq_ref_hz                # c = 2.998e8 m/s
max_bl_lambda    = {MAX_BASELINE_M} / lambda_ref_m
cell_rad         = 1.0 / (max_bl_lambda * 4)      # factor 4: >= 3.0 pixels per beam minor axis (Nyquist safe)
cell_arcsec      = cell_rad * (180 * 3600 / pi)
```

Round `cell_arcsec` down (or to 1--2 significant figures, e.g. 2.87" -> 2.8") so
the actual restored beam stays well sampled: target **`pixels_per_beam_minor >= 3.0`**
(hard floor **`2.5`**, never coarser/sub-Nyquist). At `3` pixels per beam at
`center_freq_hz`, wideband upper-band channels drop below `2.5 px/beam` and
discrete CLEAN pixels incur large peak errors; dividing by `4` at `max_freq_hz`
(or upper-band frequency) keeps every channel safely above Nyquist. State the
value and record it as `{CELL}`.

---

## Step 4 -- Derive image size and mosaic phasecenter

**Mandatory mosaic `phasecenter`:** On every multi-pointing mosaic
(`{IS_MOSAIC} == True`), ALWAYS pass
`phasecenter = mosaic_groups[].bbox_center_j2000` (from `ms_field_list`) to
every `ms_tclean` call. Omitting `phasecenter` (`""`) defaults in CASA to the
first selected pointing -- often an outer-edge pointing -- which shifts the grid
off-center, slices through the opposite edge's primary beam, and triggers
toroidal FFT wrap-around (`stopcode=5`). Also check
`mosaic_groups[].central_field_id`, `central_field_name`, and
`central_field_offset_arcmin`: if `central_field_offset_arcmin > 0.5 * (pb_fwhm_arcsec / 60.0)`
(a hollow or ring mosaic whose bounding-box midpoint sits in an unobserved gap
where `PB ~ 0`), pass `psfphasecenter = central_field_id` (integer field ID) or
a `J2000` direction string to `ms_tclean` so CASA `makePSF()` evaluates on an
observed pointing. For both `phasecenter` and `psfphasecenter`, CASA `tclean`
accepts an integer field ID (`central_field_id`) or a `J2000` direction string
using `d/m/s` or `.` for Declination (e.g. `'J2000 03h26m24.16s +30d35m59.4s'`
or `'J2000 03:26:24.16 +30.35.59.4'` -- NEVER `:` in Declination, which CASA
interprets as hours, and NEVER `'FK5'`); `ms_tclean` also accepts
`central_field_name` (or a numeric string) and converts it to the integer field
ID for CASA. Record `bbox_center_j2000` as `{PHASECENTER}`.

Primary beam FWHM: use the tapered-aperture approximation
`PB_FWHM ~ 1.15 * lambda / D_min` (where `D_min` is the smallest active dish
diameter on heterogeneous arrays, e.g. `min(diameter_m)` from `ms_antenna_list`,
matching real tapered/Cassegrain CASA primary-beam models rather than an
untapered uniform-disk `1.02` factor). Evaluate `lambda_max = c / nu_low`: on
wideband continuum observations (`{FRACTIONAL_SPAN} > 0.2`), set `nu_low =
min_freq_hz` of the imaged SPWs; for `specmode='cube'` imaging a narrow sub-band
of a wideband SPW, set `nu_low = nu_cube_min` of the cube's imaged frequency
range `[nu_cube_min, nu_cube_max]`:
```
pb_fwhm_arcsec = (1.15 * lambda_max / D_min) * (180 * 3600 / pi)
```

**Always pad out PAST the first positive primary-beam sidelobe on EACH side.**
For tapered/Cassegrain CASA primary-beam models, the first null sits near
`~1.2 * FWHM` radius and the **first positive sidelobe peak** sits near
`~1.6 * FWHM` radius (`PB ~ 0.02-0.04`). Padding only `1.5 * FWHM` per side
(`3 * FWHM` total) slices right through the first positive sidelobe peak, and
stopping at the first null reads `PB = 0` on the border while STILL wrapping the
first positive sidelobe toroidally across the periodic FFT boundary (aliasing).
Therefore pad **`2.0 * pb_fwhm_arcsec` on EACH side** (`4.0 * pb_fwhm_arcsec`
total):

**Single pointing:**
```
imsize_pixels = ceil((4.0 * pb_fwhm_arcsec) / cell_arcsec)   # 2.0 * FWHM per side -> clears 1st positive sidelobe
```

**Mosaic:** read `extent_ra_arcmin` and `extent_dec_arcmin` (and
`max_extent_arcmin`) from `ms_field_list` `mosaic_groups[]` (convert to arcsec
by multiplying by 60), then pad by `2.0 * pb_fwhm_arcsec` on EACH side
(`+ 4.0 * pb_fwhm_arcsec` total):
```
imsize_x = ceil((extent_ra_arcsec  + 4.0 * pb_fwhm_arcsec) / cell_arcsec)
imsize_y = ceil((extent_dec_arcsec + 4.0 * pb_fwhm_arcsec) / cell_arcsec)
```

**Rectangular `[nx, ny]` is valid and preferred** when `extent_ra_arcmin` and
`extent_dec_arcmin` differ by `> 20%` (saves memory and gridding time without
clipping either axis). When the aspect ratio is within 20%, square
`[IMSIZE, IMSIZE]` using `max_extent_arcmin * 60` is fine. Do NOT drop to a
first-null fallback (`2 * FWHM` or `3 * FWHM`) -- never shrink `imsize` below
`extent + 4.0 * pb_fwhm_arcsec`.

Round `imsize_x` and `imsize_y` **up** to the smallest **even composite number
of the form `2^a * 3^b * 5^c`** (with `a >= 1`, generated programmatically, e.g.
in Python), subject to the Step 6 cgroup-aware available-RAM check
(`memory_bytes <= 0.70 * avail_bytes`) and default hard pixel cap
`max(imsize_x, imsize_y) <= 16384` (unless an explicit user `imsize:` override
was supplied, still bounded by `0.70 * avail_bytes`). Do not use a prime number
-- `tclean` will run extremely slowly.

**Retry growth on `edge_pb_max >= 0.02`:** If Step 9 measures
`edge_pb_max >= 0.02` even with centered `phasecenter` and the formula above
(e.g. strong tapered/Cassegrain sidelobes), **grow `imsize` beyond the formula**
(add at least `+1.0 * pb_fwhm_arcsec` per side, i.e. `+2.0 * pb_fwhm_arcsec`
total, rounded up to the next even `2^a * 3^b * 5^c` within available RAM)
rather than re-evaluating the identical `4.0 * pb_fwhm_arcsec` formula.

Record as `{IMSIZE}` (or `[{IMSIZE_X}, {IMSIZE_Y}]`).

---

## Step 5 — Check W-term significance

```
fresnel = {DISH_DIAMETER_M}**2 / ({MAX_BASELINE_M} * lambda_m)
```

| `fresnel` | Action |
|---|---|
| ≥ 0.9 | W-terms negligible |
| < 0.9 | W-projection required; set `wprojplanes` per table below |

`wprojplanes` scaling:

| `fresnel` | `wprojplanes` |
|---|---|
| 0.7–0.9 | 16 |
| 0.4–0.7 | 32 |
| 0.1–0.4 | 64 |
| < 0.1 | 128 |

---

## Step 6 -- Choose gridder

Evaluate the dimensionless wide-field W-phase parameter across the imaged half-width
`theta_fov` (in radians; half the mosaic extent + primary beam radius for mosaics,
or the primary beam radius for a single pointing):
```
w_phase_turns = ({MAX_BASELINE_M} / lambda_m) * theta_fov**2
```

| Condition | `gridder` | `wprojplanes` |
|---|---|---|
| Mosaic, telescope has a CASA PB model, and wide-field W-phase `(B_max / lambda) * theta_fov^2` is modest (`< 1` or first-pass imaging) | `'mosaic'` | ignored by CASA (do not set) |
| Mosaic, telescope has a CASA PB model, and wide-field W-phase `(B_max / lambda) * theta_fov^2 >= 1` | **check memory & A-projection CF feasibility first** (below), then `'awp2'` (if supported and within RAM; else `'mosaic'`) | from Step 5 |
| Mosaic, telescope has NO CASA primary-beam model | see note below (`'wproject'` if W-terms required, else `'standard'`) | from Step 5 (if `'wproject'`) |
| Single pointing AND W-terms required | `'wproject'` | from Step 5 |
| Single pointing AND W-terms not required | `'standard'` | not set |

**CASA `gridder='mosaic'` ignores `wprojplanes`.** `wprojplanes` applies only
to `wproject`, `awproject`, and `awp2`. Because `MosaicFTNew` phase-rotates each
pointing onto the common `phasecenter`, W-phase error scales with the
dimensionless wide-field parameter `(B_max / lambda) * theta_fov^2` rather than
a telescope-specific array configuration letter. `gridder='mosaic'` is accurate
and fast for any telescope with a CASA primary-beam model when `phasecenter` is
centered (`bbox_center_j2000`) and wide-field W-phase is small. When wide-field
W-phase is large (`(B_max / lambda) * theta_fov^2 >= 1`), `gridder='mosaic'`
cannot correct non-coplanar W-terms, so `'awp2'` + `wprojplanes` is needed --
but ONLY after verifying both (1) available RAM (cgroup-aware check below) and
(2) that CASA's A-projection convolution functions support the array/Stokes
mode (A-projection gridders cost far more memory and time, and are otherwise a
later choice when the science needs wide-field polarization or beam-squint
correction).

**Large mosaics (long-baseline arrays, `imsize >= 2048`, or `>= 10` pointings): check
that the image fits before calling tclean.** Large footprints with `mtmfs` +
`multiscale` or `IQUV` cubes require significant memory. CASA needs roughly

```
memory_bytes ≈ 5.5 × nterms × nscales × n_stokes × max(1, nchan) × (imsize_x × imsize_y × 4 bytes)
```

where 4 bytes is one float pixel, `nterms` is `2` for `mtmfs` else `1`,
`nscales` is `len(scales)` else `1`, `n_stokes` is `4` for `IQUV` else `1`, and
`nchan` is `1` for MFS continuum (allow `2x` extra headroom for `awp2` /
`awproject` convolution functions). Measure container-aware available RAM
(`avail_bytes`) via Bash (`python3` or `<python>`):

```bash
python3 -c '
import os, subprocess
def rd(p):
    try:
        with open(p) as f: return f.read().strip()
    except OSError: return ""
def st(p, keys):
    vals = {}
    for ln in rd(p).splitlines():
        toks = ln.split()
        if len(toks) == 2 and toks[1].isdigit(): vals[toks[0]] = int(toks[1])
    for k in keys:
        if k in vals: return vals[k]
    return 0
def walk(base, rel, out):
    cur = os.path.join(base, rel.strip("/")) if rel.strip("/") else base
    while True:
        out.append(cur)
        nxt = os.path.dirname(cur)
        if cur == base or nxt == cur: break
        cur = nxt
cands, v2, v1 = [], ["/sys/fs/cgroup"], ["/sys/fs/cgroup/memory"]
for ln in rd("/proc/self/cgroup").splitlines():
    parts = ln.split(":", 2)
    if len(parts) != 3: continue
    _, ctrl, rel = parts
    if ctrl == "": walk("/sys/fs/cgroup", rel, v2)
    elif "memory" in ctrl.split(","): walk("/sys/fs/cgroup/memory", rel, v1)
for d in dict.fromkeys(v2):
    mx = rd(os.path.join(d, "memory.max"))
    if mx.isdigit() and 0 < int(mx) < (1 << 60):
        cur = rd(os.path.join(d, "memory.current"))
        inact = st(os.path.join(d, "memory.stat"), ("inactive_file",))
        cands.append(max(0, int(mx) - max(0, (int(cur) if cur.isdigit() else 0) - inact)))
for d in dict.fromkeys(v1):
    lim = rd(os.path.join(d, "memory.limit_in_bytes"))
    if lim.isdigit() and 0 < int(lim) < (1 << 60):
        use = rd(os.path.join(d, "memory.usage_in_bytes"))
        inact = st(os.path.join(d, "memory.stat"), ("total_inactive_file", "inactive_file"))
        cands.append(max(0, int(lim) - max(0, (int(use) if use.isdigit() else 0) - inact)))
for ln in rd("/proc/meminfo").splitlines():
    if ln.startswith("MemAvailable:"):
        toks = ln.split()
        if len(toks) >= 2 and toks[1].isdigit(): cands.append(int(toks[1]) * 1024)
        break
if not cands:
    try:
        out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, stderr=subprocess.DEVNULL).strip()
        if out.isdigit() and int(out) > 0: cands.append(int(out))
    except Exception: pass
if not cands:
    try:
        ps, pp = os.sysconf("SC_PAGE_SIZE"), os.sysconf("SC_PHYS_PAGES")
        if ps > 0 and pp > 0: cands.append(int(ps * pp))
    except Exception: pass
print(min(cands) if cands else 0)
'
```

Require `memory_bytes <= 0.70 * avail_bytes` (30% container safety margin) AND
default hard pixel cap `max(imsize_x, imsize_y) <= 16384` (unless an explicit
user `imsize:` override was supplied, still bounded by `0.70 * avail_bytes`).
If `avail_bytes == 0` (RAM check unavailable), `memory_bytes > 0.70 * avail_bytes`,
or the pixel cap is exceeded, do NOT start `tclean` and never silently shrink
`imsize` below `extent + 4.0 * pb_fwhm` or coarsen `cell`: stop and report the
derived `imsize`, estimated `memory_bytes`, and `avail_bytes`, recommending
fewer pointings, a smaller sub-mosaic, or a larger-memory machine
(`stop_ask_user` in batch mode; user decision in interactive mode).

Match the telescope against the **canonical** name returned by `ms_inspect`
(`telescope_name` field) -- `VLA`, not the raw `MS::OBSERVATION::TELESCOPE_NAME`
string, which may be `EVLA` or `JVLA`. Name normalization happens in the
telescope profile (`src/ms_inspect/data/telescopes/*.yaml`, `aliases`).

**Telescope without a CASA primary-beam model:** use `'wproject'` if W-terms
are required, else `'standard'`, and warn the user that the pointings will not
be primary-beam corrected as a mosaic.

---

## Step 7 -- Estimate cleaning threshold

Compute the radiometer thermal noise directly with `ms_radiometer_estimate` (do
not hand-derive SEFD, unflagged antennas, effective bandwidth, or per-pointing
time in chat):

```
ms_radiometer_estimate(
    ms_path   = {VIS},
    field     = {TARGET_FIELD},
    spw       = {SURVIVING_SPWS},
    stokes    = {STOKES},
    weighting = 'briggs',
    robust    = 0.5,
)
```

Read `thermal_rms_jy` (along with `sefd_jy`, `eta_c`, `n_pol`, `n_ant_unflagged`,
`on_source_s`, `eff_bw_hz`, and `weighting_factor` for reporting).

Thresholds per pass (Step 2 pass table):
1. Phase A and Phase B: `threshold='0mJy'`, and `nsigma` (`T.nsigma`) stops
   the pass. Always pass `threshold='0mJy'`: the `ms_tclean` default is
   `'1.0mJy'`.
2. Phase C: `threshold = max(2 * thermal_rms_jy, 1.5 * sigma_res)` when
   `thermal_rms_jy != null` and `sigma_res != null`, else `1.5 * sigma_res`
   (else `'0mJy'`), where `sigma_res = residual_out_mask_rms_jy` (else
   `residual_rms_jy`) of the kept Phase B round.
3. Cube (`specmode='cube'`, A4): compute per-plane thermal noise
   `plane_thermal_rms_jy` by calling `ms_radiometer_estimate` on a single
   plane's `spw` or scaling `thermal_rms_jy * sqrt(eff_bw_hz / W_plane_hz)` for
   plane width `W_plane_hz`. Set `{threshold} = 3 * plane_thermal_rms_jy` (in
   mJy) with `nsigma=3.0` (or `'0mJy'` with `nsigma=3.0` when `thermal_rms_jy`
   is `UNAVAILABLE`, so `nsigma` stops each plane cleanly rather than
   `ms_tclean`'s `'1.0mJy'` default).
4. `thermal_rms_jy` is the sensitivity benchmark for the `T.gates` noise row,
   not a clean floor: on bright or extended fields the real residual noise can
   be 5 to 10 times higher.

If `thermal_rms_jy` is marked `UNAVAILABLE` in `field_flags` (for example an
unmodelled telescope or band), report that explicitly rather than substituting
a guessed SEFD.

`ms_radiometer_estimate` evaluates VLA OSS "Sensitivity" equation 1:
```
sigma_natural = SEFD / (eta_c * sqrt(n_pol * n_ant_unflagged * (n_ant_unflagged - 1) * on_source_s * eff_bw_hz))
thermal_rms_jy = weighting_factor * sigma_natural
```

| Term | Value returned by `ms_radiometer_estimate` |
|---|---|
| `sefd_jy` | telescope profile's `sefd_jy` for the observed band (`src/ms_inspect/data/telescopes/<telescope>.yaml`) |
| `eta_c` | correlator efficiency (0.93 with 8-bit samplers; 0.78 to 0.83 with 3-bit when known) |
| `n_pol` | 2 for Stokes I, Q, U, V, or IQUV; 1 for a single hand (RR or LL) |
| `on_source_s` | unflagged on-source integration time in seconds; **for a mosaic, median per pointing** rather than summed across all pointings |
| `eff_bw_hz` | unflagged effective bandwidth across selected SPWs (`total_bw_hz * unflagged_fraction`) |
| `weighting_factor` | 1.0 natural; ~1.2 for `briggs` `robust=0.5` |

Two sky contributions are not in the thermal equation and must be considered
by scientific judgment when interpreting `residual_rms_jy`:
- **Confusion** from sources within the beam adds in quadrature: VLA OSS gives
  D-configuration robust-weighted values (P 5330, L 74, S 12, C 2 uJy/beam;
  negligible at X and above), roughly 10x lower in C-configuration.
- **Galactic synchrotron** at P-band raises the effective SEFD by 2x to 3x in
  the Galactic plane and >= 5x near the Galactic centre.

Express `threshold` in mJy, e.g. `'0.5mJy'`. This is a starting estimate --
tclean will stop at this level or at `niter`, whichever comes first.

Set `niter=50000` as the default upper bound. Adjust down for quick diagnostic
runs (`niter=1000`).

---

## Step 8 -- Call ms_tclean

```
ms_tclean(
    ms_path      = {VIS},
    imagename    = {WORKDIR}/{imagename},
    field        = {TARGET_FIELD},
    datacolumn   = {DATACOLUMN},         # 'corrected' (default) after applycal; 'data' on pre-calibrated split MSs
    spw          = {SURVIVING_SPWS},     # surviving clean continuum SPWs from postcal (or '')
    phasecenter  = {PHASECENTER},        # MANDATORY on multi-pointing mosaics: mosaic_groups[].bbox_center_j2000 (J2000 d/m/s or '.' for Dec, never ':' or FK5; or int field ID)
    psfphasecenter = '',                 # optional: int central_field_id (or central_field_name, converted to int for CASA) or J2000 direction on hollow mosaics (central_field_offset_arcmin > 0.5 * (pb_fwhm_arcsec / 60.0))
    stokes       = {STOKES},
    specmode     = {specmode},
    deconvolver  = {deconvolver},
    nterms       = 2,                    # only when deconvolver='mtmfs'
    gridder      = {gridder},
    wprojplanes  = {wprojplanes},        # only when gridder in ('wproject', 'awproject', 'awp2'); ignored by 'mosaic'
    cell         = {CELL},
    imsize       = [{IMSIZE_X}, {IMSIZE_Y}],
    weighting    = 'briggs',
    robust       = 0.5,
    niter        = 50000,
    threshold    = {threshold},
    nsigma       = {nsigma},             # T.nsigma for this pass
    savemodel    = 'none',               # 'none' on Phase A, all Phase B passes, and all IQUV passes; 'modelcolumn' ONLY on Stokes I A12 (<name>_<deconvolver>) when dynamic_range >= 30 or uvsub will consume MODEL_DATA
    pblimit      = -0.01,                # negative on mosaics keeps outer PB / first sidelobe unblanked (-0.1 single-pointing)
    pbmask       = 0.1,                  # explicit clean boundary when usemask='pb' (never omit with pblimit=-0.01)
    usemask      = 'pb',                 # or 'user' with mask=<path> (e.g. PyBDSF mask); never 'auto-multithresh'
    workdir      = {WORKDIR},
    execute      = False,
)
```

`savemodel`: use **`savemodel='none'`** on Phase A, all Phase B passes, and
all IQUV passes; set `savemodel='modelcolumn'` **ONLY** on Stokes I A12
(`<name>_<deconvolver>`, whether `T.phaseC` deep clean or A12 Step 2
`MODEL_DATA` population pass after Phase C was skipped, rejected, or accepted
with `'none'`) when `selfcal` (`dynamic_range >= 30`) or `uvsub` will actually
consume `MODEL_DATA` (avoids expensive `MODEL_DATA` write/I/O overhead on large
MSs).

**Hard pre-flight guards (`tclean.py`):** Before writing or executing a script,
`ms_tclean` raises `ComputationError` on (a) a live `tclean_*.py.pid` in
`workdir`, (b) missing `phasecenter=''` on a multi-pointing mosaic, (c) an
unparseable or invalid `phasecenter` / `psfphasecenter` (including `:` in
Declination, `'FK5'`, or an out-of-range field ID), (d) an undersized centered
mosaic FOV (`fov < extent + 3.6 * pb_fwhm` or margin `< 1.8 * pb_fwhm`), and
(e) a strict unprojected Nyquist violation (`px_per_beam < 2.0` without
`uvtaper`). Items (a)--(c) are always hard errors; only geometry checks (d)--(e)
can be downgraded to warnings by passing `allow_geometry_override=True`
(reserved for intentional non-standard diagnostics, never for routine science
imaging or panic retries).

Generate the script (`execute=False`), then run it via `run-step.sh` (`--wait 240`,
SKILL.md "Running generated scripts"), re-running on `status=running` until
`status=done` (`rc=0`) -- tclean on a real mosaic can run for hours. **Hard
rule:** NEVER write a final reduction report, summarize completion, assume
`tclean` will finish in the background, or exit while `run-step.sh` reports
`status=running` (exiting tears down the container/session and kills `tclean`
mid-run, leaving zero `.image` products). Keep re-invoking
`run-step.sh <python> <script> --wait 240` until `status=done` (`rc=0`) and
verify `<imagename>.image.pbcor` (or `.image.tt0.pbcor` / `.image.pbcor.tt0`
for `mtmfs`) exists on disk before calling `ms_image_stats` or reporting.

**After every `ms_tclean` (A7).** Read `stopcode` and `converged` from the
output or `stage_log.jsonl`.

| `stopcode` | Meaning | Action |
|---|---|---|
| 2 or 8 | converged | go on |
| 7 | zero mask, nothing to deconvolve | stop and report; never retry |
| 1 | iteration limit | raise `niter` (or tighten the mask if cleaning noise), rerun |
| 5 or 6 | diverged; `tclean.py` moves the products to `{WORKDIR}/rejected/` | recovery below |

Recovery for `stopcode` 1, 5, 6 (at most `T.retry`):
1. Check the rejected `.pb` and `.image`: `edge_pb_max >= 0.02`, missing or
   off-centre `phasecenter`, `imsize < extent + 4.0 * pb_fwhm(min_freq)`,
   `pixels_per_beam_minor < 2.5`. Fix and rerun.
2. Check that the Step 0.5 spectrum check passed on `{SURVIVING_SPWS}`.
3. Phase A diverged unmasked -> retry unmasked once only; then use a PyBDSF
   mask (`ms_make_mask` inside `PB >= 0.1`, `usemask='user'`), keeping
   Phase A `nsigma=5.0` on wideband `mtmfs` mosaics.
4. Still failing -> stop and report the numbers from `{WORKDIR}/rejected/`.

Never: deliver `converged=False`; coarsen `cell` below 2.5 pixels per beam;
shrink `imsize` below `extent + 4.0 * pb_fwhm(min_freq)`; raise `threshold`
above about 3 to 5 times the RMS to stop a divergence.

Other rejected passes (a round dropped by A9 or A12, an abandoned
`stopcode=1`): move `<prefix>.*` to `{WORKDIR}/rejected/` before delivering.
The handoff names only the delivered prefix.

---

## Step 9 — Quality assessment

Call `ms_image_stats` on the pbcor image:

```
ms_image_stats(
    image_path  = {WORKDIR}/{imagename}.image.pbcor,    # for mtmfs: .image.tt0.pbcor or .image.pbcor.tt0 on disk
    psf_path    = {WORKDIR}/{imagename}.psf,            # or .psf.tt0 for mtmfs
    pb_level    = 0.1,                                  # science PB reporting boundary (decoupled from pblimit=-0.01)
    png_path    = {WORKDIR}/{imagename}.png,
)
```

**Which RMS and bowl metric.** Compare `sigma_res` (`residual_out_mask_rms_jy`,
or `residual_rms_jy` when unmasked / `mask_fraction_in_pb == 1.0`) with the
radiometer estimate, not `rms_jy`. `residual_out_mask_rms_jy` is the robust
`1.4826 * MAD` of `.residual` **outside `.mask`** and inside `.pb >= pb_level`,
so uncleaned flux inside the mask does not bias the off-source noise floor.
`rms_jy` is the whole `.pbcor` plane: towards the PB edge the noise is divided
by a small gain, so it reads high. Similarly, the bowl gate evaluates
`abs(min(0, flat_noise_min_jy)) <= max(0.05 * flat_noise_peak_jy, 5.5 * sigma_res)`
on the sibling **flat-noise `.image`** inside `.pb >= pb_level` so neither
`1/PB` edge noise amplification on `.pbcor` nor clean Gaussian thermal-noise
extrema at `DR <= ~110` are mistaken for a negative clean bowl (skip and record
`bowl_gate: not_checked (UNAVAILABLE)` in caveats if any of `flat_noise_min_jy`,
`flat_noise_peak_jy`, or `sigma_res` is `UNAVAILABLE` on Stokes I). Always
also inspect `residual_full_peak_snr`, `residual_full_peak_pb`, and
`residual_outer_pb_peak_snr` (measured across ALL `PB > 0`) so bright uncleaned
outer-PB sources are never hidden below `pb_level=0.1`. Always write in the
report: "The .pbcor image noise rises toward the PB edge; the RMS quoted is from
the .residual inside PB >= {pb_level}."

**Look at the image (programmatic metrics first; PNG optional).** Do NOT assume
vision is available -- evaluate `.model` positivity (`model_neg_to_pos_flux_ratio`,
`model_neg_pixel_fraction`, `model_neg_to_pos_peak_ratio`,
`model_outer_pb_flux_frac`), the flat-noise bowl gate (`flat_noise_min_jy`,
`flat_noise_peak_jy`, `negative_to_peak_ratio`), and residual peaks (inside
`PB >= pb_level` and `residual_outer_pb_peak_*`) programmatically from
`ms_image_stats` on every round. If vision is available, also open `png_path`
with Read to inspect inside the PB contour and outer PB for bowls, stripes,
rings, and edge artefacts.

**Gates.** Read every `T.gates` row on each masked pass (A10). At delivery
(A14) list each failing counted gate (metric, value, limit) and every
`T.report` number. Noise over 2 x thermal is listed, not chased here (A14 side
rules).

**Mandatory delivered-image handoff/report block.** Every imaging handoff and
final summary MUST report these exact fields for the converged final deliverable
prefix ONLY (never a rejected/quarantined prefix):
- Exact delivered image prefix on disk (e.g. `{WORKDIR}/mosaic_mtmfs_r2.image.tt0.pbcor`)
- `stopcode` and `converged` (`True`, `stopcode in (2, 8)`)
- `edge_pb_max` (`< 0.02`, paired with `fov >= extent + 4.0 * pb_fwhm(min_freq)` and `phasecenter`) and `pixels_per_beam_minor` (`>= 2.5`, prefer `>= 3.0`)
- `sigma_res` (`residual_out_mask_rms_jy`, else `residual_rms_jy`) and ratio to `thermal_rms_jy`
- `flat_noise_min_jy`, `flat_noise_peak_jy`, `negative_to_peak_ratio`, and bowl gate vs `max(0.05 * flat_noise_peak_jy, 5.5 * sigma_res)`
- `residual_in_to_out_rms_ratio` and `residual_in_model_rms_ratio`
- `residual_out_mask_peak_snr` and `.model` positivity (`model_neg_to_pos_flux_ratio`, `model_neg_to_pos_peak_ratio`)
- `residual_outer_pb_peak_snr` and `peeled_ms_path: <abs path to target_peeled.ms, or none>` (with before/after dirty science-beam RMS and downstream selfcal/IQUV escalation note if peeling was kept)

### Reading `detection`

`ms_image_stats` returns a **descriptive** `detection` label over
`dynamic_range` (peak-to-noise), plus `detection_thresholds` carrying the two
constants behind it. It does not decide whether you may proceed — you do. Treat
it as a continuum, and say which level you are at when you report a flux:

| `detection` | `dynamic_range` | What it means, and what you may claim |
|---|---|---|
| `undetected` | <= 5 | The peak is consistent with a residual or sidelobe spike. Do not report a flux. At this level the usual cause is calibration decorrelation on `CORRECTED_DATA`, not imaging parameters. |
| `marginal` | > 5, < 10 | A source is probably there. A flux may be quoted with the peak-to-noise stated alongside it; do not quote a spectral index, a polarization fraction, or any second-order quantity. |
| `detection` | ≥ 10 | Report the flux normally. Note that 10 is a floor for *existence*, not for precision — calibrator and self-cal work wants > 100. |
| `unknown` | not computable | `rms_jy` was zero or negative. Something is wrong with the image, not with the source; check the warnings. |

The boundaries are single constants chosen for a typical case. If the science
goal justifies it, recompute the level yourself from `dynamic_range` and
`detection_thresholds` — for a stacking experiment or a known-position
measurement, a peak-to-noise of 4 at the expected position can be a real
measurement, and the label alone would have thrown it away.

---

## Why (background, no rules)

- **Hogbom then multiscale.** Hogbom models the sky as points. On emission much
  larger than the beam it leaves extended flux in the residual and the RMS
  reads high: a modelling failure, not noise. Hogbom is fine for the seed,
  which only measures the beam and seeds the mask.
- **Phase A `nsigma=5.0` on wideband mosaics.** Cleaning a large unmasked area
  down to 3.5 sigma drives `nterms=2` into noise and outer-beam sidelobes
  (`model.tt1` diverges, `stopcode=6`).
- **Phase B `nsigma=2.5`.** CASA's `nsigma` multiplies the residual MAD over
  the whole beam; unmasked faint emission raises it and stalls 3.0 early. The
  user mask already blocks cleaning noise outside it.
- **`pb_level=0.1` with `mtmfs`.** Near the first beam null (`PB` about 0.01
  to 0.04) the beam changes steeply across the band and the 2-term fit goes
  singular (`stopcode=6`).
- **Outer-beam sources.** Uncleaned sources outside `PB >= 0.1` are normal.
  They matter only when their sidelobes raise the science-beam noise
  (`T.outerpb`).
- **No auto-multithresh.** It is slow and makes poor masks.

---

## Polarization frequency cubes (IQUV)

Use this path when the science needs Stokes Q/U as a function of frequency —
rotation-measure (RM) work, depolarization studies, or any check that the
polarization calibration (skill 09) holds across the band. Spectral-line cubes
(continuum subtraction, velocity frames) are a separate workflow and out of
scope here.

### Why a cube, not wideband MFS

`deconvolver='mtmfs', nterms=2` (Step 2's wideband continuum path) **cannot**
image `stokes='IQUV'` — the Taylor-term expansion is defined for total
intensity only, and CASA will error or silently mis-model Q/U/V. So for
polarization spectral coverage you image a **frequency cube**:
`specmode='cube'`, `stokes='IQUV'`, `deconvolver='hogbom'` (per-plane CLEAN; no
joint spectral deconvolution). This trades the wideband sensitivity/spectral-
index benefit of mtmfs for honest per-channel polarization.

A wideband Stokes-I headline image (mtmfs) and an IQUV cube (hogbom) are
complementary, not alternatives — run both if you need both the deep I image
and the polarization spectrum.

### Channelization

Default to **per-SPW-chunk** planes, not per-native-channel. One plane per SPW
(or per N-MHz chunk) gives enough lambda^2 sampling for RM synthesis without the cost
and per-plane noise of full spectral resolution. This mirrors the chunking
precal's polarization model fit already uses.

- Derive `width` from the chunk size: e.g. a 1 GHz SPW split into 64 MHz
  planes -> `width='64MHz'`, `nchan=16`. Match the chunking you used in polcal
  so the model and the cube share a frequency grid.
- **Non-contiguous surviving SPWs (`spw={SURVIVING_SPWS}`):** When RFI triage
  excluded one or more interior SPWs so surviving SPWs are non-contiguous, a
  uniform `start/width/nchan` grid spanning the full band will create empty
  (`sumwt=0`) planes across the dropped SPW gaps. Use gap-aware / per-SPW
  channelization (either image per surviving SPW / contiguous SPW block, or set
  `width` to one SPW width and note the expected empty gap planes explicitly
  rather than treating them as imaging failures).
- Set `start` to the band's low edge and `outframe='LSRK'` (TOPO is acceptable
  for continuum polarization, but be explicit).
- Use **per-native-channel** only for narrow fractional bandwidth, or when RM
  is large enough that Q/U rotates within a chunk (chunk delta(lambda^2) must keep the
  intra-chunk RM rotation well below a radian -- otherwise bandwidth
  depolarization washes out the signal you are trying to measure).

### Call

Pass the cube args through `ms_tclean` (no separate tool):

```
ms_tclean(
    ms_path     = {VIS},
    imagename   = {WORKDIR}/{imagename}_iquv_cube,
    field       = {TARGET_FIELD},
    datacolumn  = {DATACOLUMN},      # 'corrected' after applycal; 'data' on pre-calibrated split MSs
    spw         = {SURVIVING_SPWS},  # surviving clean continuum SPWs from postcal (or '')
    phasecenter = {PHASECENTER},     # MANDATORY on multi-pointing mosaics: mosaic_groups[].bbox_center_j2000
    stokes      = 'IQUV',
    specmode    = 'cube',
    deconvolver = 'hogbom',
    nchan       = {N_CHUNKS},
    start       = {BAND_LOW_EDGE},   # e.g. '1.0GHz'
    width       = {CHUNK_WIDTH},     # e.g. '64MHz'
    outframe    = 'LSRK',
    gridder     = {gridder},         # Steps 5-6 as usual
    cell        = {CELL},            # derived at nu_cube_max (divisor 4) so highest-freq plane stays >= 3.0 px/beam
    imsize      = [{IMSIZE_X}, {IMSIZE_Y}],  # padded by 2.0 * pb_fwhm(nu_cube_min, D_min) per side (tapered 1.15*lambda/D_min) so lowest-freq plane clears 1st positive sidelobe
    weighting   = 'briggs',
    robust      = 0.5,
    niter       = 50000,
    threshold   = {threshold},
    nsigma      = 3.0,               # prevent unmasked cube cleaning into noise
    pblimit     = -0.01,             # keeps outer mosaic PB unblanked (-0.1 single-pointing)
    pbmask      = 0.1,               # explicit clean boundary if usemask='pb' (or usemask='user' with Stokes I mask)
    usemask     = 'pb',              # or 'user' reusing converged Stokes I PyBDSF mask
    savemodel   = 'none',            # preserve Stokes I model in MODEL_DATA
    workdir     = {WORKDIR},
    execute     = False,
)
```

Derive `cell` from the **highest** imaged frequency of the cube (`nu_cube_max`,
which is `max_freq_hz` for a full-band cube or the upper edge of the sub-band
when imaging a narrow sub-band of a wideband SPW, divisor `4`) so even the
narrowest-beam top-of-band plane satisfies `pixels_per_beam_minor >= 2.5`
(prefer `>= 3.0`), and derive `imsize` from tapered `pb_fwhm = 1.15 * lambda /
D_min` at the **lowest** imaged frequency of the cube (`nu_cube_min`,
`extent + 4.0 * pb_fwhm`, rounded up to an even `2^a * 3^b * 5^c` subject to
the Step 6 cgroup-aware available-RAM check and default `16384` pixel cap) so
even the widest-beam bottom-of-band plane clears its first positive sidelobe
(`edge_pb_max < 0.02`; grow `imsize` by `+1.0 * pb_fwhm` per side on retry if
`edge_pb_max >= 0.02` persists). Set `{threshold} = 3 * plane_thermal_rms_jy`
(in mJy, where `plane_thermal_rms_jy` comes from Step 7's per-plane
`ms_radiometer_estimate` or `thermal_rms_jy * sqrt(eff_bw_hz / W_plane_hz)`, or
`'0mJy'` when `thermal_rms_jy` is `UNAVAILABLE`), paired with `nsigma=3.0` so
each plane stops cleanly without falling back to `ms_tclean`'s `'1.0mJy'`
default.

### Quality gates (per-plane)

`ms_image_stats` returns a `planes` array (per Stokes, per channel) for a cube.
Reason over it — the tool does not interpret:

| Check | Expectation | If violated |
|---|---|---|
| Stokes I `rms_jy` per plane | rises smoothly toward band edges / RFI-flagged chunks | a single spiking plane = residual RFI or a flagged-out chunk; flag and re-image or drop the plane |
| Q, U `peak_jy` per plane | present and varying smoothly with frequency | Q/U at noise across all planes when the source is known-polarized = polcal (skill 09) didn't apply, or parang was off in applycal |
| V `flat_noise_rms_jy` / `flat_noise_peak_jy` per plane | empirical thermal noise floor (most continuum sources have negligible circular pol; evaluate on sibling flat-noise `.image`, never `1/PB`-amplified `.image.pbcor`) | report `flat_noise_rms_jy` / `residual_rms_jy` as the cleanest empirical noise measure; note clearly elevated localized V (and `|V_flat_peak| / |I_flat_peak|`) in caveats as possible off-axis beam squint, residual D-term leakage, or intrinsic circular pol (diagnostic, not a hard stop) |
| fractional pol = sqrt(Q²+U²)/I | physically plausible (≲ a few–10% for most sources) | > ~20% smoothly across the band = I likely wrong (model/fluxscale); spiky = per-plane artefact |

Compute fractional polarization and RM-related quantities yourself from the
per-plane numbers — these are skill-level interpretations, deliberately not in
the tool.
