# 08 — P-band Specifics (VLA)

## Scope

This document applies to VLA/JVLA P-band observations (low-band). For the band
edges, see the `P` entry in `src/ms_inspect/data/telescopes/vla.yaml` — do not
quote them from memory.
All content is specific to this band and supplements general calibration guidance
in 07-calibration-execution.md.

Applies to VLA P-band (224--480 MHz) continuum observations in any configuration.

---

## Flux density calibration at P-band

Pre-calibration (`10-precal-workflow.md` `P7` / Step 4) resolves the flux
standard per field automatically from `util/calibrators.py` without passing
`standard=` (`Perley-Butler 2017` is valid down to `50 MHz` for 3C147, 3C286,
and 3C48, and down to `200 MHz` for 3C138 -- all covering VLA P-band;
`util/calibrators.py` carries no `Scaife-Heald 2012` entries, so
`Scaife-Heald 2012` applies only as an explicit `standard='Scaife-Heald 2012'`
manual override for uncatalogued low-band standards). Never import or call raw
CASA `setjy` in bash.

Standard P-band flux calibrators:
- **3C147** -- recommended; bright and compact at P-band
- **3C286** -- usable; check `ms_field_list` `uvrange` warnings for extended structure
- **3C48** -- usable; check `ms_field_list` `uvrange` warnings

---

## Parallactic angle correction

**Always set `parang=True`** in `gaincal`, `bandpass`, and `applycal` at P-band.

The VLA P-band feeds are orthogonal linear dipoles (X/Y) fixed to an alt-az
dish. As the sky rotates relative to the feed by parallactic angle `chi(t)`,
linear polarization rotates between X and Y (modulating XX/YY amplitudes on
polarized calibrators such as 3C286/3C138 and rotating XY/YX cross-hands).
Omitting `parang=True` leaves this time-variable polarization-frame rotation
uncorrected, corrupting gain amplitudes on polarized calibrators and all
polarimetric solutions.

---

## Ionospheric effects

At P-band, the ionosphere is the dominant calibration challenge:

- **Dispersive delay**: phase ∝ TEC / ν. At 300 MHz, a 1 TECU change causes
  ~5 ns of delay — significantly larger than at L-band.
- **Faraday rotation**: polarisation angle rotates ∝ RM / ν². At P-band this
  can be many turns even for modest rotation measures.
- **Time variability**: the ionosphere changes on timescales of seconds to minutes.
  Use fast phase-only gain calibration (`calmode='p'`, `solint='int'` or `'10s'`--`'30s'`
  if SNR is low) to track this variation, followed by a per-scan `solint='inf'`,
  `calmode='ap'` gain solve (with the fast phase table pre-applied) to avoid
  injecting Rician amplitude bias into `fluxscale` (see the solint & applycal
  recipe below).

In the delay solve, the reference antenna has zero delay by definition, while
other antennas typically show relative delays of ±20–50 ns at P-band. Values
much larger than 50 ns on an antenna suggest a cabling, receiver, or
polarisation problem.

---

## Known RFI spectral windows

The default VLA P-band setup (16 × 16 MHz SPWs, 224–480 MHz) has predictable
persistent RFI in specific SPWs:

| SPWs | Frequency range | Source |
|---|---|---|
| 1, 2 | 240–272 MHz | Continuous broadband RFI |
| 9, 10 | 368–400 MHz | Continuous broadband RFI |

These SPWs are expected to be heavily flagged (> 50%) after rflag. This is normal
and does not indicate a calibration problem. Do not use them for bandpass or gain
solving if flagging is > 60%.

Additional SPWs may be affected depending on local RFI environment.
SPWs 16, 17, 18 (if present) are auxiliary wide/narrow windows — treat separately.

---

## Bandpass ripples

Sinusoidal amplitude and phase ripples are present in all VLA P-band data.
They arise from signal reflections in cables and within the dish structure.

Characteristics:
- Visible in bandpass amplitude plots as ± 10–50% modulation around the mean
- Present in both polarisations but may differ in amplitude and phase between them
- Quasi-stationary over the duration of a single observation
- Removed correctly by bandpass calibration

**These ripples are not a sign of data corruption.** They are expected and the
bandpass solve handles them. If ripples are unusually large (> 50% of mean amplitude)
for a specific antenna, that antenna may have a cable or connector problem.

---

## Hanning smoothing recommendation

Narrow RFI spikes can cause Gibbs ringing in adjacent channels. If strong
Gibbs ringing is confirmed in inspection spectra, Hanning smoothing suppresses
it at the cost of halving spectral resolution (effective channel width doubles,
acceptable for continuum P-band work). Do **not** run raw `hanningsmooth` in
bash (Tool Authority) and do **not** call `ms_casa_task(task='hanningsmooth', ...)`
inside a pipeline stage: `ms_casa_task` forbids MS outputs, is not granted in
`precal`, and `calibrate` restricts `ms_casa_task` to `flagmanager`. Treat
Hanning smoothing as a standalone pre-precal CASA operation and escalate to
the user before precal if confirmed necessary.

---

## Double data descriptor issue (older data)

Some older P-band datasets have two DATA_DESCRIPTION entries per spectral window —
one pointing to circular (RL) polarisation and one to linear (XY). Symptoms:
- Tool outputs show duplicate SPW entries
- Calibration tasks fail with "inconsistent polarisation basis" errors

Recovery: use the `fixlowband()` contributed task. Check for this if Phase 1 tool
outputs show unexpected duplicate SPW IDs.

---

## Recommended solint values for P-band

| Solve step | Recommended solint | Reason |
|---|---|---|
| Initial phase (`initial_phase.G0`, `calmode='p'`) | `'int'` | Remove fast ionospheric phase per integration before K/B |
| Delay (`delay.K`) | `'inf'` | Quasi-static; one value per calibrator scan group is sufficient |
| Bandpass (`bandpass.B`) | `'inf'` | Time-averaged BP over full calibrator scan group |
| Fast phase gain (`gain_p.G`, `calmode='p'`, all cals, `uvrange_by_field={G_UVRANGE_BY_FIELD}`) | `'int'` (or `'10s'`--`'30s'` if low SNR) | Track fast ionospheric phase without introducing amplitude noise |
| Final amp+phase gain (`gain.G`, `calmode='ap'`, all cals, `uvrange_by_field={G_UVRANGE_BY_FIELD}`, applying `gain_p.G` with `interp='nearest'`) | `'inf'` (per scan) | Prevent positive Rician amplitude bias into `ms_fluxscale` from noisy per-integration amplitudes; use `calmode='ap'` (not `calmode='a'`) so `ms_workflow_status` recognizes the final gain solve on single-calibrator MSs |
| Target-transfer phase (`gain_p_scan.G`, `calmode='p'`, all cals, `uvrange_by_field={G_UVRANGE_BY_FIELD}`, without `gain_p.G`) | `'inf'` (per scan; or moderately averaged `'30s'` if fast phase wrapping decorrelates `'inf'`) | Smooth per-scan phase for linear interpolation onto target scans without single-integration edge noise |

**`applycal` wiring for the two-step P-band gain solve:** Because `gain_p.G` is
pre-applied when solving `gain.G`, `{FINAL_GAIN_TABLE}` (`gain.fluxscaled` or
`gain.G`) carries unbiased amplitudes and only near-zero residual phase:
- **Calibrators (`7a`/`7b`):** include `gain_p.G` (`gainfield=<cal>`,
  `interp='nearest'`) immediately before `{FINAL_GAIN_TABLE}` (`gainfield=<cal>`,
  `interp='nearest'`).
- **Science targets (`7c`):** include `gain_p_scan.G` (`gainfield=<phase_cal>`,
  `interp='linear'`) immediately before `{FINAL_GAIN_TABLE}`
  (`gainfield=<phase_cal>`, `interp='linear'`), so targets receive calibrated
  phase without extrapolating a single noisy integration across multi-minute
  target scans.

Use `minsnr=2.0` for bandpass (P-band SNR is lower than at higher frequencies)
and `minsnr=3.0` for gain calibration.

---

## Reference antenna selection at P-band

Prefer a mid-array antenna with:
- No known RFI sensitivity issues
- Stable gain solutions in the initial phase solve
- Low flag fraction from `ms_flag_summary` (`per_antenna`)

Use the `ms_refant` recommendation unless it has a flag fraction > 20%.
