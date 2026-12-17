# 07 — Calibration Execution

## Purpose

This document guides the full calibration solve sequence after the pre-calibration
workflow (skill 10) has produced a clean calibrators.ms with CORRECTED populated.

Sequence: initial phase → delay → bandpass → gain (one solve, all calibrators)
→ fluxscale → quality gate → applycal per field type.

## Execution protocol

Every `execute=False` tool call generates a CASA script and records it in
`stage_log.jsonl`. Run it via `run-step.sh` (`--wait 240`) as SKILL.md "Running
generated scripts" says, re-running on `status=running` until `status=done` --
do not impose retry caps on running CASA solves. Confirm success by `rc=0` and
the expected caltable on disk after the job exits.

Before every modifying call (`ms_gaincal`, `ms_bandpass`, `ms_fluxscale`,
`ms_applycal`, `ms_flag_data`, `ms_flag_caltable`), record a one-line
Pre-Call Provenance Gate check (`parameter | tool_name -> exact_returned_value | value_to_pass`)
from the inspection tools below (`ms_field_list`, `ms_spectral_window_list`,
`ms_antenna_list`, `ms_verify_priorcals`, `ms_refant`). Never import or run
`casatasks` or `casatools` directly in bash (not even read-only, diagnostics, or
scratch-MS tests) or fill parameters from memory.

---

## Placeholder reference

Fill every `{PLACEHOLDER}` from Phase 1–2 tool outputs before calling any solve tool.

| Placeholder | Source tool | What to extract |
|---|---|---|
| `{VIS}` | provided in prompt | absolute path to the MS used for solving (`{FULL_MS}` when precal ran in-place with `do_split=False`, or `{WORKDIR}/calibrators.ms` if a helper calibrators MS was split) |
| `{FULL_MS}` | provided in prompt | absolute path to the full MS holding all calibrator and target fields |
| `{FLUX_FIELD}` | `ms_field_list` | field name of the primary flux/bandpass calibrator |
| `{BP_FIELD}` | `ms_field_list` | same as FLUX_FIELD unless a dedicated BP cal is present |
| `{PHASE_FIELD}` | `ms_field_list` | field name(s) of phase calibrators, comma-separated |
| `{POL_ANGLE_FIELD}`, `{LEAKAGE_FIELD}` | `ms_field_list` | distinct polarization angle / leakage calibrator field name(s), if different from `{FLUX_FIELD}` and `{PHASE_FIELD}` (MUST be included in Step 4 `gain.G`, Step 6 `fluxscale`, and Step 7b `applycal` with `gainfield=<self>`) |
| `{TARGET_FIELD}` | `ms_field_list` | field name(s) of the science target (for a mosaic: comma-separated `mosaic_groups[].field_names`, e.g. `'SRC C1,SRC C2,...'`, never `group_name`) |
| `{CAL_FIELDS}` | `ms_field_list` | comma-separated names of ALL distinct calibrators (`{FLUX_FIELD},{PHASE_FIELD}` plus distinct `{POL_ANGLE_FIELD}` / `{LEAKAGE_FIELD}`) |
| `{ALL_SPW}` | `ms_spectral_window_list` | spw selection string, e.g. `'0~15'` |
| `{CENTER_CHANNELS}` | `ms_spectral_window_list` | from `ms_spectral_window_list.suggested.center_channels_string` |
| `{WIDE_CHANNELS}` | `ms_spectral_window_list` | from `ms_spectral_window_list.suggested.wide_channels_string` |
| `{REFANT}` | `ms_refant` | reference antenna name, e.g. `'eaNN'` |
| `{MINBLPERANT}` | `ms_antenna_list` | from `ms_antenna_list.recommended_minblperant` |
| `{PRIORCALS}` | `ms_verify_priorcals` | from `ms_verify_priorcals.priorcals_list` |
| `{WORKDIR}` | provided in prompt | directory to write all caltables into |

---

## Field selection: names, never numeric IDs

Pass field **names** to every `field`, `reference`, `transfer`, and `gainfield`
argument — never numeric IDs. `split()` re-indexes fields (a `split(field='0,1,2,4')`
renumbers to `0,1,2,3`), so an ID correct on the parent MS silently selects the
wrong source on the split, corrupting the transfer with no error. Names survive
`split()` unchanged. Use the `{*_FIELD}` placeholders; if a tool warns of numeric
IDs, convert to names before proceeding.

---

## Flux standards

The flux model is set in precal (`ms_setjy`, `10-precal-workflow.md`); the
calibrate stage does not call `ms_setjy`. This section is the reason behind the
precal rule.

**Do not pass `standard` to `ms_setjy`.** Leave it empty, which is the default.
The tool then resolves a standard PER FIELD from that field's own observing
frequency, using the same catalogue `ms_field_list` reports from. Passing a
value is a whole-run OVERRIDE that forces one standard on every flux field
**and skips the frequency validity check**.

Why this matters: the standard is a property of the source *and the band*, not
of the run. One MS can need two at once — a solar-system body on
`Butler-JPL-Horizons 2012` plus a quasar on `Perley-Butler 2017` is the ordinary
ALMA case, and a single run-level argument cannot express it. Perley-Butler 2017
also stops at 50 GHz, and individual sources inside it are much narrower still:
Fornax A is valid only over 0.2–0.5 GHz, Virgo A only to 3 GHz.

What to check in the `ms_setjy` response:

- `flux_standard_resolution` — the standard, flag and `range_checked` per field.
- `skipped_no_standard` — flux calibrators that were FOUND but could not be
  scaled, usually because the field was observed outside the model's validity
  range. This is NOT the same list as `skipped_fields` (not a flux calibrator).
  A non-empty `skipped_no_standard` means you must pick a different flux
  calibrator, not that the tool failed.
- `n_range_checked` — how many fields the frequency gate actually ran on. A
  solar-system body modelled at a constant brightness temperature has no range
  to check, so it is scaled without being verified.

Override only when you know better than the catalogue — for example VLA P-band
with 3C147, where `standard='Scaife-Heald 2012'` is required and Perley-Butler
2017 does not cover the band. State the reason when you do.

A source CASA has no model for (PKS0408-65) is skipped, never given a
substitute standard. Supply `manual_flux={'<field>': {'fluxdensity': [I,Q,U,V],
'spix': ..., 'reffreq': ...}}` from the literature.

---

## solint guidance

| Solve step | solint | combine | Rationale |
|---|---|---|---|
| Initial phase (G0) | `'int'` | — | Per-integration; removes time-variable phase decorrelation before BP solve |
| Delay (K) | `'inf'` | `'scan'` | One delay per antenna over all time; delay is quasi-static |
| Bandpass (B) | `'inf'` | `'scan'` | One BP solution over all scans on the BP calibrator |
| Gain, all calibrators (G) | `'inf'` | — | One solution per scan per calibrator, one call, one table (Step 4); preserves scan-level structure |

For VLA P-band, the ionosphere varies on timescales of seconds — see 08-pband-specifics.md
for P-band-specific solint overrides.

---

## Calibration table naming convention

Tables are written to `{WORKDIR}/`:

| Table | Filename | Notes |
|---|---|---|
| Initial phase | `initial_phase.G0` | Temporary; used only as prior for K and B |
| Delay | `delay.K` | Quasi-static; applied to all subsequent solves |
| Bandpass | `bandpass.B` | Final bandpass; replaces BP0.b from initial_bandpass |
| Gain (pre-fluxscale) | `gain.G` | Contains both flux and phase cal solutions |
| Gain (flux-scaled) | `gain.fluxscaled` | Output of fluxscale; applied to target |

---

## Caltable solution flagging (after each table, before it's applied)

Once a caltable is created and *before* it is applied on-the-fly as a prior in
the next solve, run `ms_flag_caltable` on it to catch RFI-contaminated outlier
solutions that still passed the solve-time SNR cut. This keeps a few bad
solutions from propagating into every downstream solve.

| Table | When | mode (auto) | sigma |
|---|---|---|---|
| `bandpass.B` | after Step 3, before Step 4 gain solve | tfcrop | 5.0 |
| `gain.G` | after Step 4, before fluxscale — **only if ≥ 10 solution intervals per antenna per field** (see below) | rflag | 5.0 |
| `dterms.D` (polcal) | after the D-term solve (skill 09) | rflag | 5.0 |
| `delay.K` | — | — | **do not autoflag** — one value per antenna; inspect with `ms_calsol_stats`, flag the bad antenna's data and re-solve (below; not for an antenna flagged under Dead antenna; an antenna with no solution at all is noted, not re-solved) |

`ms_flag_caltable` auto-routes the mode from the table's VisCal type, so you
normally pass only `caltable_path`, `workdir`, and `sigma`. Default `sigma=5.0`
is gentle — it catches the worst outliers without over-flagging.

**Gain tables need enough time samples.** rflag judges each gain solution against
its neighbours in time. With `solint='inf'` on a few calibrator scans there are
only 2–3 points per antenna per field, and rflag flags real solutions (observed:
a flux calibrator on 2 scans went 16 % → 28 % flagged, other fields untouched).
`ms_flag_caltable` reports `solution_intervals` (min / median / max per field,
SpW, antenna) and refuses to auto-route a G/T table whose median is below
`min_intervals` (default 10). In that case inspect with `ms_calsol_stats` and
flag the bad data by hand (next subsection); do not force `mode='rflag'` unless
the counts justify it. Bandpass and D-term tables vary along frequency and are
not affected.

### Dead antenna: lost in G0 and K, flag it on the bandpass field

After the K solve, compare `antennas_lost` from the G0 and K
`ms_calsol_stats`. G0 and K are both solved on `{BP_FIELD}` only, so an
antenna in both lists has no solution during the bandpass scans. That does not
show it is dead for the whole observation: it may have joined late or been
stowed during those scans only. If more than 3 antennas are in both, stop and
report; do not flag. Otherwise, before the bandpass solve, flag each one on
`{VIS}` and on `{FULL_MS}`, on the bandpass field only:
`ms_flag_data(ms_path=<each>, workdir={WORKDIR}, antenna=<name>,
field={BP_FIELD}, reason="<name> in antennas_lost of G0 and K (bandpass field)",
execute=True)` (both calls record automatically to `stage_log.jsonl`). Do not
re-solve. If the antenna is dead on the other fields too, the gain solve (G,
all calibrators) loses it as well, and target applycal with
`applymode='calflag'` flags its target rows where no solution exists.

An antenna lost in only some tables (G0 or K alone, or first at B or G) is not
flagged here: applycal (`applymode='calflag'`) flags its data where it has no
solution. Name it and the tables that lost it in the report.

### Flagging by hand: flag the data, not the solution

When `ms_calsol_stats` names a bad solution — an antenna whose amplitude drops
on one scan, a phase jump, a delay outlier — **flag the visibilities behind it
with `ms_flag_data` and re-solve.** Do not flag the solution in the caltable.
An antenna flagged under Dead antenna is the exception: no re-solve.

Why the data and not the table:

- **The cause stays in the data.** A caltable flag hides one symptom in one
  table. The bad visibilities are still in the MS, and every later solve that
  includes them (B, G, fluxscale, polcal, selfcal) is biased by them again.
- **The target loses the data anyway.** `applycal`'s default
  `applymode='calflag'` "will apply all flags from a calibration table to the
  MS" (casadocs). A flagged solution therefore flags the matching target data
  at apply time, with no entry in the MS flag versions to say why.
- **Re-solving uses what is left.** With the bad data gone, the solver
  re-derives the other antennas' solutions without it. A hole in the table
  only removes one value.

Procedure:

1. Name the selection from the measurement: antenna, SpW, scan, field, and
   timerange if it is part of a scan. Make it no wider than the evidence. A
   phase jump on one scan is that scan, not the antenna for the whole run.
2. `ms_flag_data(ms_path=<the MS you solve on>, antenna=…, scan=…,
   reason='<the ms_calsol_stats numbers>', execute=True)`. In the calibrate
   flow that is `calibrators.ms`. If the fault also covers target scans (a dead
   antenna, a bad SpW for the whole run), flag the same selection in the full
   MS. Read `selection_flagged_after` against `selection_total`. A selection
   matching 0 visibilities means the selection is wrong, not that the data is
   clean.
3. Put the exact measurement in `reason`: `stage_log.jsonl` records the call
   and its `reason` automatically as the audit record of why the data went.
4. Re-solve the table that showed the fault, and every table downstream of it
   that was solved with it as a prior.
5. Re-run `ms_calsol_stats` on the new table. The outlier should be gone and
   the other antennas should not have moved much. If they did, the flag
   removed data the solve needed. Restore the flag version and look again.

**`ms_flag_caltable(mode='manual')` is the last resort.** It flags named
solutions (antenna / spw / field / scan / timerange / observation, any table
type including K) with a required reason. Use it only when re-solving is not
practical, or when the data behind the solution looks clean and re-solving does
not remove the outlier. Say which in the reason. It cannot select a single
polarisation (flagdata does not support `correlation` in manual mode on a
caltable), so a fault in one hand means flagging both, or flagging the data
with `ms_flag_data(correlation=…)`.

**Read the reported flagged fraction:**

| Flagged fraction after | Action |
|---|---|
| < 30% | Normal — outliers removed; proceed |
| ≥ 30% | The a-priori (visibility) flagging was insufficient. **Do not just loosen sigma.** Improve the upstream preflag/RFI excision and redo *this* solve. If it is still ≥ 30% after redoing, raise `sigma` to 6.0 |

The order matters: flagged caltable solutions are a *symptom* of unflagged RFI
in the visibilities. Loosening sigma hides the symptom; fixing the preflag
removes the cause.

---

## Drilling into a caltable problem — ms_calsol_stats_detail

`ms_calsol_stats` returns a **bounded** summary: its `outliers.low_snr` and
`outliers.amp_outliers` lists are capped, so a table with a widespread problem
shows you a truncated sample of it, not the whole thing. The uncapped detail is
always written to an NPZ sidecar, reported as `npz_path` in the response.

Whenever the summary flags a problem you need to characterise — which antennas,
which SPWs, is it one baseline's worth of solutions or half the array — go to
the sidecar rather than re-running the solve or guessing from the sample:

```
ms_calsol_stats_detail(npz_path=<npz_path from ms_calsol_stats>,
                       kind='low_snr' | 'amp_outliers' | 'antenna',
                       antenna=..., spw=..., field=...)
```

- `kind='low_snr'` — the full low-SNR list, not the capped sample. Use it to
  decide whether low SNR is confined to a few antennas (flag them) or spread
  across the array (the solint or the model is wrong).
- `kind='amp_outliers'` — the full amplitude-outlier list, same question.
- `kind='antenna'` (with `antenna=` set) — every quantity for one antenna, when
  you want to know whether a single antenna is bad everywhere or bad in one SPW.

The filters (`antenna`, `spw`, `field`) narrow the slice; `max_rows` caps it,
hard-limited to 300. Reach for this before any recovery procedure in Step 4b:
the recovery you pick depends on whether the problem is localised or global,
and the capped summary cannot tell you which.

---

## Step 1 — Initial phase calibration (G0)

**Purpose:** remove fast phase variations across time on the bandpass calibrator
before the bandpass solve. Without this, vector-averaging across integrations
de-correlates the bandpass solution.

**Call:**
```
ms_gaincal(
    ms_path     = {VIS},
    field       = {BP_FIELD},
    spw         = {CENTER_CHANNELS},       # central ~10% of channels only
    caltable    = {WORKDIR}/initial_phase.G0,
    gaintype    = 'G',
    calmode     = 'p',
    solint      = 'int',
    refant      = {REFANT},
    minsnr      = 5.0,
    minblperant = {MINBLPERANT},
    gaintable   = {PRIORCALS},
    workdir     = {WORKDIR},
    execute     = False,
)
```

**Inspect G0 solutions:**
```
ms_calsol_stats(caltable_path = {WORKDIR}/initial_phase.G0)
```

| Field | Index | Threshold | Action if exceeded |
|---|---|---|---|
| `phase_rms_deg[ant]` | all antennas | < 60 deg | > 60 deg on most antennas -> suspect source model or data column; do not proceed |
| `overall_flagged_frac` | scalar | < 0.15 | > 0.15 → check refant and CENTER_CHANNELS selection |
| `antennas_lost` | list | empty or 1 | any → note it; compare with K (Dead antenna, above); > 1 → also note in the report |
| `outliers.low_snr` | list | empty | non-empty → inspect named antennas; low SNR on G0 is a warning, not a hard stop |

A single integration with a phase jump on one antenna is acceptable — do not re-solve.

---

## Step 2 — Delay calibration (K)

**Purpose:** solve for a single delay (phase slope vs frequency) per antenna per
polarization. This removes the bulk of the bandpass phase slope so that the bandpass
phase solutions in Step 3 are nearly flat.

**Call:**
```
ms_gaincal(
    ms_path     = {VIS},
    field       = {BP_FIELD},
    spw         = {WIDE_CHANNELS},         # wide range, avoid only rolloff edges
    caltable    = {WORKDIR}/delay.K,
    gaintype    = 'K',
    solint      = 'inf',
    combine     = 'scan',
    refant      = {REFANT},
    minsnr      = 5.0,
    minblperant = {MINBLPERANT},
    gaintable   = {PRIORCALS} + [initial_phase.G0],
    workdir     = {WORKDIR},
    execute     = False,
)
```

**Inspect K solutions:**
```
ms_calsol_stats(caltable_path = {WORKDIR}/delay.K)
```

| Field | Index | Threshold | Action if exceeded |
|---|---|---|---|
| `delay_ns[ant]` / `delay_abs_max_ns` | all antennas | abs value < 30 ns | > 50 ns on one antenna -> hardware or cabling problem; note in summary |
| `delay_median_ns[spw, field=0]` & `delay_rms_ns[spw, field=0]` (cross-SPW phase-turn check) | all SPWs | No single-SPW outlier with `max(\|delay_median_ns[spw] - med_spw(delay_median_ns)\|, \|delay_rms_ns[spw] - med_spw(delay_rms_ns)\|) * 1e-9 * spw_bw_hz > 0.25` cycles (`90 deg` across the SPW; equivalently `* spw_bw_ghz > 0.25`) AND `> 5 * MAD_spw_ns` (median and MAD taken within each baseband: SPWs whose `ms_spectral_window_list` names share a baseband token, e.g. `A0C0` vs `B0D1` in `EVLA_C#A0C0#0`; basebands carry different delays, so a median pooled across them flags the minority baseband; when the names carry no baseband token, pool all SPWs) (checks BOTH signed median shift and symmetric antenna-scatter RMS blowup, since `gaintype='K'` antenna delays around `refant` have both signs) | Single-SPW outlier exceeding both `0.25` cycles across the SPW and `5 * MAD_spw_ns` -> narrowband RFI hijacked the FFT delay peak (even at low visibility flag fraction); flag that SPW's solutions via `ms_flag_caltable(caltable_path='{WORKDIR}/delay.K', mode='manual', spw='<bad_spw>', reason=...)` or flag the RFI visibilities and re-solve / exclude that SPW |
| `overall_flagged_frac` | scalar | < 0.10 | > 0.10 → check WIDE_CHANNELS selection |
| `outliers.low_snr` | — | — | not reported for delay tables: CASA writes no solution SNR for K |
| `antennas_lost` | list | empty | also in G0's list → flag it on `{BP_FIELD}` now (Dead antenna, above), no re-solve; only here → note it |

VLA typically shows delays within ±5 ns after a recent configuration change.
Delays of ±200+ ns on any antenna may indicate a polarization feed swap — escalate.

---

## Step 3 — Bandpass calibration (B)

**Purpose:** solve for the complex antenna response as a function of frequency.
Applied on-the-fly to all subsequent gain solves and to the science data at applycal.

**Call:**
```
ms_bandpass(
    ms_path     = {VIS},
    field       = {BP_FIELD},
    spw         = {ALL_SPW},
    caltable    = {WORKDIR}/bandpass.B,
    solint      = 'inf',
    combine     = 'scan',
    refant      = {REFANT},
    minsnr      = 3.0,
    minblperant = {MINBLPERANT},
    gaintable   = {PRIORCALS} + [initial_phase.G0, delay.K],
    interp      = [''] * len(PRIORCALS) + ['', 'nearest,nearestflag'],
    workdir     = {WORKDIR},
    execute     = False,
)
```

**interp note:** use `'nearest,nearestflag'` for the K table — linear interpolation
of a delay solution makes no physical sense and creates artifacts at scan edges.

**Inspect B solutions:**
```
ms_calsol_stats(caltable_path = {WORKDIR}/bandpass.B)
```

| Field | Index | Threshold | Action if exceeded |
|---|---|---|---|
| `overall_flagged_frac` | scalar | < 0.10 | 0.10-0.20 -> note; > 0.20 -> loop back to RFI excision (10 Steps 2 and 7; 13 Step 1 on the primaries; in an orchestrated reduction no stage runs these, so stop and ask) |
| `n_antennas_lost` | scalar | <= 1 | 2-3 -> check refant and bp_field; > 3 -> hard stop |
| `phase_rms_deg[ant]` | all antennas | < 10 deg | 10-30 deg -> warn; > 30 deg -> delay solve likely failed; re-run Step 2. On a single-solution bandpass `phase_rms_axis` is `channel`: scatter across the band about the mean, so a leftover delay slope shows here |
| `amp_mean[ant]`, `amp_std[ant]` | all antennas | consistent across array, low scatter | Large mid-band excursions show in `outliers.amp_outliers` (call `ms_calsol_stats_detail` on named antennas); edge roll-off is normal |
| `outliers.low_snr` | list | empty | non-empty -> inspect named antennas; SNR < 3 on BP is a hard concern |
| `outliers.amp_outliers` | list | empty | non-empty -> antenna has anomalous amplitude shape; inspect with `ms_calsol_stats_detail` |

Both polarizations on a given antenna should show the same amplitude shape within ~10%.

**Before using `bandpass.B` in Step 4, flag its solutions** with `ms_flag_caltable`
(tfcrop, sigma=5.0) — see "Caltable solution flagging" above.

---

## Step 4 — Gain calibration, all calibrators

**Purpose:** solve for complex antenna gains on **ALL distinct calibrators**
(`{FLUX_FIELD}`, `{PHASE_FIELD}`, plus `{POL_ANGLE_FIELD}` and `{LEAKAGE_FIELD}`
whenever distinct from `{FLUX_FIELD}`/`{PHASE_FIELD}`) in a single call.
Solving every calibrator together ensures every calibrator has its own rows in
`gain.G` and `gain.fluxscaled` -- NEVER omit a distinct polarization-angle or
leakage calibrator from `gain.G` or transfer another calibrator's gains onto it.

`solnorm=False` is required -- we need the absolute amplitude scale. With
`solnorm=False` the flux calibrator's gain amplitudes need not sit near 1.0;
what matters is that they are stable, without jumps from scan to scan or
between neighbouring solutions. Phase calibrator amplitudes will differ (its
model is the 1 Jy default); fluxscale rescales them in Step 6.

**Call:**
```
ms_gaincal(
    ms_path       = {VIS},
    field         = '{CAL_FIELDS}',                   # ALL distinct calibrators: {FLUX_FIELD},{PHASE_FIELD} + distinct {POL_ANGLE_FIELD}/{LEAKAGE_FIELD}
    target_fields = '{TRANSFER_CALS}',                # all non-reference calibrators: {PHASE_FIELD} + distinct {POL_ANGLE_FIELD}/{LEAKAGE_FIELD}
    spw           = {WIDE_CHANNELS},
    caltable      = {WORKDIR}/gain.G,
    gaintype      = 'G',
    calmode       = 'ap',
    solint        = 'inf',
    solnorm       = False,
    refant        = {REFANT},
    minsnr        = 3.0,
    minblperant   = {MINBLPERANT},
    gaintable     = {PRIORCALS} + [delay.K, bandpass.B],
    interp        = [''] * len(PRIORCALS) + ['nearest,nearestflag', 'nearest'],
    parang        = True,
    workdir       = {WORKDIR},
    execute       = False,
)
```

---

## Step 4b — Gaincal recovery procedures

**When to use this section:** After running the gaincal call in Step 4, before
moving to inspection. If any of the four failure modes below are detected, use
the corresponding recovery tree to diagnose and retry with modified parameters.

### Source classification (pre-flight)

**Assigning `{PHASE_FIELD}`:** If multiple phase calibrators are present, use
`ms_field_list` and read `nearest_phase_cal` + `separation_deg`
for each target field. Assign the nearest phase calibrator to each target. If two targets
share the same nearest cal, use that cal for both. A field with `pol_calibrator` set
that is not `{FLUX_FIELD}` or `{BP_FIELD}` is its own phase calibrator: it is in
`{PHASE_FIELD}` for the gain solve, fluxscale and its own 7b applycal, and it is never
a target's phase calibrator.

Before the gaincal call, classify each field in `{FLUX_FIELD},{PHASE_FIELD}` into
one of four types. Use `ms_field_list` output and domain knowledge to decide.
This classification determines the recovery strategies.

| Source type | Characteristics |
|---|---|
| Bright flux cal (3C286, 3C147) | Strong, point-like; model well-known |
| Phase calibrator | Moderate strength; coherent structure expected |
| Weak calibrator | Faint but point-like; SNR limit |
| Resolved calibrator (Cas A, Cyg A, Tau A) | Extended structure; large UV range |

### Pre-flight checklist

Before running the gaincal call in Step 4, verify:

1. **Refant availability:**
   ```
   ms_refant(ms_path={VIS}, field={FLUX_FIELD},{PHASE_FIELD})
   ```
   Confirm `{REFANT}` is in the returned ranked list (top 3 preferred).
   If not present, select the top-ranked antenna from the output.

### Post-flight validation (after gaincal completes)

After the gaincal script finishes, run these three checks. Gaincal writes only a
caltable and never changes the MS flags; the flag check is at applycal (Step 7,
"Flag jump at applycal").

**Check 1: Caltable existence and coverage**
```
ms_calsol_stats(caltable_path={WORKDIR}/gain.G)
```
Look for:
- `n_antennas_lost` < `n_antennas` and `antennas_lost` reviewed (unflagged solutions exist)
- `overall_flagged_frac` < 0.5 (at least 50% unflagged solution coverage; per-antenna `flagged_frac`)
- If empty/missing -> **Recovery 1: Caltable Not Produced**; if `overall_flagged_frac` >= 0.5 -> **Recovery 4: Low Coverage**

**Check 2: SNR quality**
```
# From ms_calsol_stats output, inspect:
snr_mean                         # Per-antenna mean SNR; typical > 3.0, ideally > 5.0
outliers.low_snr                 # List of {antenna, spw, field, snr} entries below snr_min
```
- If typical `snr_mean < 3.0` -> **Recovery 2: Low SNR**
- If `outliers.low_snr` is non-empty and covers > 20% of antennas -> **Recovery 2: Low SNR** (refant retry)

**Check 3: Solution distribution (outlier check)**
```
# From ms_calsol_stats, inspect:
outliers.amp_outliers            # {antenna, spw, field, amp, n_sigma, frac_dev, ref_median, ref_sigma, n_sigma_field}
outliers.amp_reference           # per field: spw_median, spw_sigma, spw_offset_n_sigma_field
```
`n_sigma` is against the antenna's own (field, SpW) group, so a phase
calibrator's pre-fluxscale level is not an outlier. An antenna is listed only if
it is past `thresholds.amp_sigma` AND `frac_dev` (its deviation as a fraction of
the group median) exceeds `thresholds.amp_frac_min` (0.30). A whole SpW moving shows in
`amp_reference.spw_offset_n_sigma_field`, not in `amp_outliers`: a large offset
in one SpW with no antenna outliers points to wideband RFI in that SpW.
- Expected: `outliers.amp_outliers` is empty; antenna-to-antenna amplitude variation ~20–30% is normal
- Red flag: one antenna appears in `amp_outliers` across multiple SPWs → **Recovery 1: Caltable Not Produced**
  (refant dependency issue) OR **Recovery 4: Low Coverage**

**If a post-flight check above routed you to a Recovery Tree, or to Escalation,
Read `07b-gaincal-recovery.md` (sibling of `07-calibration-execution.md`, or
`../07b-gaincal-recovery.md` relative to `bundles/calibrate.md`)** -- Recovery
Trees 1-4 and hard-stop Escalation criteria live there; the happy path skips it.

---

## Step 5 -- Inspect gain solutions

```
ms_calsol_stats(caltable_path = {WORKDIR}/gain.G)
```

The `gain.G` table contains solutions for both flux and phase calibrators. Use
`field_names` from the output to identify which field index corresponds to each.

**Before fluxscale (Step 6), flag outlier `gain.G` solutions** — with
`ms_flag_caltable` (rflag, sigma=5.0) only when it reports ≥ 10 solution
intervals per antenna per field. Otherwise flag the data behind the
`ms_calsol_stats` outliers with `ms_flag_data` and re-solve (see "Flagging by
hand" above). Outlier gain solutions left in
place will bias the fluxscale transfer.

| Field | Index | Threshold | Action if exceeded |
|---|---|---|---|
| `overall_flagged_frac` | scalar | < 0.08 | 0.08–0.15 → note; > 0.15 → loop back to RFI excision (10 Steps 2 and 7; 13 Step 1 on the primaries; in an orchestrated reduction no stage runs these, so stop and ask) |
| `n_antennas_lost` | scalar | ≤ 1 | > 3 → check data quality and refant |
| `amp_std[ant]` / `outliers.amp_reference` | all cals | < 5% of `amp_mean` | > 15% -> suspect antenna or RFI (call `ms_calsol_stats_detail` on outlying antennas) |
| `phase_rms_deg[ant]` | all cals | < 20 deg | > 45 deg -> ionospheric or bad data |
| `amp_std[ant]` over time | flux cal | stable; no jumps between solutions | A jump on one antenna -> that antenna; on all antennas at once -> the model or the data at that time. The level itself need not be 1.0 (`solnorm=False`) |
| `outliers.amp_reference` (`field_median`) | per field | phase cal on its own level, offset from flux cal | Expected (its model is the 1 Jy default) -- fluxscale will correct this |
| `outliers.low_snr` | list | empty | non-empty → inspect named antennas; use Recovery Tree 2 (07b) if > 20% of antennas listed |
| `outliers.amp_outliers` | list | empty | non-empty → inspect named antennas; an amplitude outlier on the flux cal is a hard flag before applycal |

---

## Step 6 — Flux scale transfer (fluxscale)

**Purpose:** rescale all non-reference calibrator gain amplitudes (`{PHASE_FIELD}`
plus any distinct `{POL_ANGLE_FIELD}` / `{LEAKAGE_FIELD}`) using the known flux
density of the primary calibrator `{FLUX_FIELD}`. Produces `gain.fluxscaled` in
which every calibrator shares the same amplitude scale.

**Call:**
```
ms_fluxscale(
    ms_path     = {VIS},
    caltable    = {WORKDIR}/gain.G,
    fluxtable   = {WORKDIR}/gain.fluxscaled,
    reference   = {FLUX_FIELD},
    transfer    = [{TRANSFER_CALS}],  # {PHASE_FIELD} plus any distinct {POL_ANGLE_FIELD} / {LEAKAGE_FIELD}
    incremental = False,
    workdir     = {WORKDIR},
    execute     = False,
)
```

**CRITICAL distinction -- pre-modeled calibrators (`setjy` / `setjy_polcal`) vs.
1-Jy-default transfer calibrators:**
When a transfer calibrator ALREADY has a physical `setjy` or `setjy_polcal`
model in `MODEL_DATA` (for example, a distinct polarization-angle calibrator
whose physical model was written by `setjy_polcal` in precal), CASA
`fluxscale` still assumes a 1 Jy transfer model and therefore reports the
**dimensionless ratio $S_{\text{obs}} / S_{\text{model}} \approx 1.0$** (e.g.
`~0.97` to `1.03`), **NOT** its total Jy flux density, while still rescaling
its `gain.fluxscaled` amplitudes cleanly onto the primary flux scale. Do
**NOT** compare that `~1.0` ratio against a catalogued total flux density or
trigger the `~10x low` `usescratch` HARD STOP below on a pre-modeled calibrator
-- `derived_flux_jy ~ 1.0` is the exact expected healthy result for a calibrator
with a physical `MODEL_DATA`! Apply the `flux_estimate` / `~10x low` check below
ONLY to 1-Jy-default transfer calibrators (phase calibrators).

**Check the returned flux density** against an expected value you fetch, not one
you remember:

```
ms_phase_cal_lookup(ra_deg=<phase cal RA>, dec_deg=<phase cal Dec>,
                    band_code=<band>, array_config=<config>,
                    freq_ghz=<observing centre frequency>)
```

The expected value is `flux_estimate.flux_jy`: the catalogue row at the
observed band (COMPLETE) or, when the list has no row there (`band: null`,
reason in `band_note`), a power law through the two catalogued bands that
bracket the observing frequency (INFERRED, with the bands and spectral index
used). A row from another band is not an expected value, and neither is the
flux of a neighbour (`position_match: false`). `ms_field_list` reports the
same estimate as `vla_cal_flux_estimate`. If `flux_estimate` is UNAVAILABLE
(frequency outside the catalogued bands), there is no expected value; quote the
nearest catalogued rows and go on.

Phase calibrators are variable quasars and the list's epoch is old, so a
difference of tens of percent is common and is not by itself a failure. Treat a
difference over 20% as a prompt to check the prior caltables and the flux
calibrator model, then proceed; an order-of-magnitude difference is the `usescratch` signature
below. Quote the derived flux, the estimate and its inputs in the report.

**An order-of-magnitude-low flux (e.g. ~10x low) is the signature of a mixed
`usescratch` MODEL_DATA collision, not a calibration problem.** It happens when
precal's polarized `setjy` (always `usescratch=True`) created physical `MODEL_DATA`
while the flux/bandpass cals were set with `setjy(usescratch=False)`
(virtual) -- leaving their `MODEL_DATA` at the default 1 Jy. fluxscale then
bootstraps off a 1 Jy reference instead of the true model flux. If you see this,
do not retune the solve. STOP and report: the fix is a precal step (re-run
flux `setjy` with `usescratch=True` for the flux cal, skill 10) so the whole MS
uses one consistent physical model; then redo the gain solve and fluxscale here. The rule: all setjy calls on one MS must share the same
`usescratch` (see skill 09 Step 1).

After fluxscale, gain amplitudes for both calibrators should be similar in
magnitude — the phase calibrator corrections should no longer be systematically
higher or lower than the flux calibrator.

---

## Step 6b — Visual inspection: plot all caltables

After fluxscale completes, plot the full calibration library in one call.
This is a mandatory step — do not skip it to save time. The dashboards are
the primary record of calibration quality for the science archive.

```
ms_plot_caltable_library(
    caltable_paths = [
        {WORKDIR}/initial_phase.G0,
        {WORKDIR}/delay.K,
        {WORKDIR}/bandpass.B,
        {WORKDIR}/gain.G,
        {WORKDIR}/gain.fluxscaled,
    ],
    output_dir = {WORKDIR}/plots,
)
```

Check the returned `n_error` count first. If any table failed to plot, read
the `error` field for that entry — a missing table at this stage means a
prior solve step silently produced no output, which must be resolved before
applycal.

For each successfully plotted table, open the HTML dashboard and verify:

| Table | What to look for |
|-------|-----------------|
| `initial_phase.G0` | Phase RMS < 60° across all antennas; no single antenna wildly outlying |
| `delay.K` | Delays within ±30 ns; both polarizations consistent; heatmap mostly unflagged |
| `bandpass.B` | Smooth amplitude vs channel per SPW; edge roll-off expected; no mid-band spikes |
| `gain.G` | Flux cal amplitudes steady in time, no jumps (the level need not be 1.0); phase cal amplitudes on their own level (correct); phase RMS < 20° |
| `gain.fluxscaled` | Flux and phase cal amplitudes now comparable in scale |

If any dashboard shows a hard anomaly (antenna completely missing, half the
SPWs flagged in the heatmap, wildly non-smooth bandpass), stop and diagnose
before proceeding to applycal.

---

## Decision gate — proceed to applycal?

Advance to applycal only when all of the following hold:

| Condition | Threshold |
|---|---|
| BP flagged fraction | < 0.20 |
| Gain flagged fraction | < 0.15 |
| Antennas lost | ≤ 3 |
| Every antenna in `antennas_lost` of both G0 and K | flagged on `{BP_FIELD}` in `{VIS}` and `{FULL_MS}` (Dead antenna) |
| fluxscale derived flux density | 1-Jy-default transfer calibrators (phase cals): not an order of magnitude off `flux_estimate` (> 20% off: check priorcals and flux cal model, then proceed); pre-modeled calibrators with a physical `setjy`/`setjy_polcal` model in `MODEL_DATA`: dimensionless $S_{\text{obs}}/S_{\text{model}} \approx 1.0$ is expected (NOT a `~10x low` failure) |
| `gain.fluxscaled` exists on disk | confirmed |

If BP or gain flagged fraction exceeds threshold: loop back to RFI excision (10 Steps 2 and 7; 13 Step 1 on the primaries; in an orchestrated reduction no stage runs these, so stop and ask).
More RFI excision in the DATA column is needed before the solutions will be usable.

If `n_antennas_lost > 3`: stop and report, naming the lost antennas and the
tables that lost them; find the cause (refant, setup) before going on.

---

## Antenna-set consistency check — run before Step 7

applycal applies a *stack* of caltables to each visibility. With `applymode='calflag'`,
a visibility is flagged if it has no usable solution in **any** table in the stack, so
the antennas that survive applycal are the **intersection** of the surviving antenna
sets across all stacked tables — not any single table's set. Each table can pass its
own `n_antennas_lost ≤ 3` gate while the intersection still collapses (observed in
practice: a target applycal reduced to a 5-antenna intersection). Nothing else in this
workflow intersects the sets, so the collapse is otherwise silent until it shows up as
gutted CORRECTED data — by which point the FLAG damage is done. Each applycal
with `flagbackup=True` (7a, 7c; 7b runs with `flagbackup=False` and saves none) saves a flag version in `<ms>.flagversions`, so the
recovery is restoring that version (`flagmanager(mode='restore')`), not a
re-split.

Compute the intersection explicitly before applycal:

1. `ms_antenna_list(ms_path={VIS})` → array total `N` = number of antennas.
2. For each table in the applycal stack (`delay.K`, `bandpass.B`, `gain.fluxscaled`,
   plus any priorcals), run `ms_calsol_stats(caltable_path=...)` and compute the
   surviving set: `surviving = set(ant_names) − set(antennas_lost)`.
3. `common` = intersection of `surviving` across all tables.
4. `fraction = len(common) / N`.

Gate on `fraction` (denominator is the full array, from `ms_antenna_list`):

| `fraction` | Action |
|---|---|
| ≥ 0.50 | Antenna set is consistent — proceed to Step 7 |
| < 0.50 | Pathological collapse — **do not applycal blindly.** Branch on processing mode (below) |

**If `fraction < 0.50`:**

- **Interactive / intervention requested:** present this as a decision point. Report
  `N`, `len(common)`, and per-table which antennas each table dropped (the set
  difference `surviving_table − common`). Ask the user whether to diagnose the cause
  or apply anyway with the reduced set.
- **Hands-off / autonomous processing:** do **not** proceed to applycal. Treat the
  collapse as a signal of a pathological upstream failure and inspect:
  - a-priori flagging — `ms_flag_summary` per field/antenna, to find an antenna or SPW
    flagged out across the board;
  - the calibration solution logs and per-table `ms_calsol_stats`, to find an antenna
    that died across multiple solves (e.g. a bad refant, a feed swap; a dead
    antenna is flagged as in Dead antenna, no re-solve). Resolve the root cause and re-solve before applycal — switching
    `applymode` will not recover antennas that have no solution at all.

---

## Step 7 — Apply calibration

Applycal is called separately for each field category to ensure the correct
gain solutions are interpolated correctly for each.

**Key parameters across all calls:**
- `gainfield`: selects which rows from `gain.fluxscaled` apply to each field
- `interp`: `'nearest'` for calibrators; `'linear'` for target (interpolate between adjacent cal scans)
- `calwt=False`: VLA data weights are not properly calibrated; calibrating them produces nonsensical results
- `applymode='calflag'` for all final applies. Data whose solutions are flagged is
  flagged, not copied into CORRECTED uncalibrated (`'calonly'` did that: 3C147 scan 60
  read 14 to 16 Jy against a 19 to 22 Jy model). `'calonly'` is only for interim
  applies inside a flagging loop.

### Flag jump at applycal

Applycal is where calibration flags data: `calflag` flags every visibility whose
solution is flagged. A large jump means the solutions are missing for much of a
field — an antenna or scans lost in a solve — and the data behind it is gone.

Around each of 7a, 7b and 7c, run `ms_flag_summary` on the fields that call
writes, before and after it: on `{FULL_MS}` (and `{VIS}` when a separate
`calibrators.ms` was split) for the calibrators, and on `{FULL_MS}` for the
target. Read `per_field.flag_fraction`.

| Jump (after − before), any field | Action |
|---|---|
| < 15 percentage points | Proceed. Quote both numbers in the report. |
| ≥ 15 percentage points | Retry. Find which solutions are flagged (`ms_calsol_stats`, then `ms_calsol_stats_detail` on the antennas it names). Flag the bad data with `ms_flag_data` (see "Flagging by hand"), re-solve the table that showed it and every table downstream of it, and apply again (not for an antenna flagged under Dead antenna). |

One fully lost antenna of 26 adds about 4 points, so it does not trip this
check; `ms_calsol_stats` `antennas_lost` names it.

**Which MS receives calibrator `applycal` (7a and 7b):** always `{FULL_MS}`,
the same MS as the target call (7c). When precal ran in-place (`do_split=False`)
that is also `{VIS}`. When `{WORKDIR}/calibrators.ms` was split for solving, it
is used for solving only: the orchestrator's coherence checks on the
phase calibrator, the noise-ladder calibrator image and the deliverables all
read `CORRECTED_DATA` from `{FULL_MS}`. Run `ms_flag_summary` before and after
each call on `{FULL_MS}`.

### 7a — Flux calibrator

```
ms_applycal(
    ms_path    = {FULL_MS},   # always the full MS; equals {VIS} only when do_split=False
    field      = {FLUX_FIELD},
    gaintable  = {PRIORCALS} + [delay.K, bandpass.B, gain.fluxscaled],
    gainfield  = [''] * len(PRIORCALS) + ['', '', {FLUX_FIELD}],
    interp     = [''] * len(PRIORCALS) + ['nearest,nearestflag', 'nearest', 'nearest'],
    calwt      = False,
    applymode  = 'calflag',
    flagbackup = True,
    workdir    = {WORKDIR},
    execute    = False,
)
```

### 7b -- Phase and other distinct calibrators (`gainfield=<self>`)

Every non-reference calibrator (`{PHASE_FIELD}` plus any distinct
`{POL_ANGLE_FIELD}` / `{LEAKAGE_FIELD}`), one call each, each with its **own**
gains (`<cal>` below is one name from that list -- NEVER transfer a phase
calibrator's gain onto another calibrator, and never leave `gainfield=''` for
`gain.fluxscaled`):

```
ms_applycal(
    ms_path    = {FULL_MS},   # always the full MS; equals {VIS} only when do_split=False
    field      = <cal>,
    gaintable  = {PRIORCALS} + [delay.K, bandpass.B, gain.fluxscaled],
    gainfield  = [''] * len(PRIORCALS) + ['', '', <cal>],
    interp     = [''] * len(PRIORCALS) + ['nearest,nearestflag', 'nearest', 'nearest'],
    calwt      = False,
    applymode  = 'calflag',
    flagbackup = False,
    workdir    = {WORKDIR},
    execute    = False,
)
```

### 7c -- Science target

```
ms_applycal(
    ms_path    = {FULL_MS},
    field      = {TARGET_FIELD},  # for a mosaic: comma-separated mosaic_groups[].field_names, never group_name
    gaintable  = {PRIORCALS} + [delay.K, bandpass.B, gain.fluxscaled],
    gainfield  = [''] * len(PRIORCALS) + ['', '', <the target's phase cal>],  # see Assigning {PHASE_FIELD}
    interp     = [''] * len(PRIORCALS) + ['nearest,nearestflag', 'nearest', 'linear'],
    calwt      = False,
    applymode  = 'calflag',
    flagbackup = True,
    workdir    = {WORKDIR},
    execute    = False,
)
```

**interp='linear' on the target:** the phase calibrator was observed at discrete
times bracketing the target scans. Linear interpolation gives the best estimate
of the gain at the target's observation time. Do not use 'nearest' for the target
— it discards temporal interpolation and produces step discontinuities at scan edges.

---

## Post-applycal assessment

After all applycal calls (7a, each 7b, 7c) complete, inspect the CORRECTED_DATA column:

| Check | Expected | Problem if not met |
|---|---|---|
| Flux cal amplitude vs frequency | Flat, close to model flux | BP solve failed or model column wrong |
| Flux cal phase vs frequency | Flat, near 0° | Delay solve failed |
| Phase cal amplitude vs uv-dist | Flat (point source) or consistent with expected structure | Flux scale wrong or source resolved |
| Phase cal phase vs time | Smooth, low scatter | Remaining RFI or antenna problem |

If the flux calibrator amplitude is not flat across frequency: re-examine the
bandpass solutions (Step 3) before re-running applycal.

If the phase calibrator shows anomalous time structure: consider flagging the
affected scans and re-running Steps 4–6 before re-applying.

**Residual flagging runs on the primaries only.** CORRECTED − MODEL is RFI only
where MODEL is true: the flux and polarization calibrators with setjy /
setjy_polcal models. Never the phase calibrator (its MODEL is the 1 Jy default)
or the target. Follow 13-postcal-rfi-flagging.md Step 1 (threshold at N × the
thermal floor, iterate from the base flags). Re-inspect with `ms_flag_summary`
before/after.

---

## parang parameter

Every solve and apply in the final chain needs `parang=True`. It costs nothing,
and is required for correct polarization calibration later: a chain solved
without it forces a full recalibration from scratch once polcal is added.

`ms_gaincal`, `ms_bandpass`, and `ms_applycal` (plus polarisation `polcal`) default to
`parang=True`, so the templates in this file leave it out. Never pass
`parang=False`. Precal's initial bandpass bootstrap does not set it, which is fine: its
tables (`init_gain.g`, `BP0.b`) only drive the residual rflag, and the final
solves replace them.

---

## Next stage

Once Step 7c target `applycal` completes and `ms_workflow_status` advances past
`applycal_target`:
- If polarization calibration is in scope: **Read `09-polcal-execution.md` and call `ms_pol_cal_conditions`** before calling `ms_polcal` (use `leakage_calibrator` + `recommended_df_poltype` for `Df`/`Df+QU` and `pol_angle_calibrator` for `Xf`; never guess polarization calibrator roles from memory).
- **Mandatory pre-imaging continuum target spectrum gate (NEVER skip on continuum SPWs, `specmode='mfs'`; exempt spectral-line / maser SPWs and rest-frequency line windows):** BEFORE calling `ms_tclean` on continuum target SPWs, you MUST run `ms_spw_amp_severity(ms_path, datacolumn='CORRECTED_DATA', field=<target fields>, spw=<surviving_spws or ''>)` and confirm the noise-scale-invariant within-SPW Gaussianity metrics are clean (`chan_diff_std_over_mad < 1.5`, `max_spw_chan_diff_std_over_mad < 1.8`, `chan_diff_gt10sigma_frac < 0.001`; treat bandwidth-normalized `spw_noise_density_ratio` / `spw_rms_ratio` strictly as a secondary smoothness diagnostic for discontinuous single-SPW jumps vs smooth `T_sys(nu)` / atmospheric / sky-temperature gradients). If ANY primary metric exceeds threshold on continuum SPWs, run bounded `postcal` (`<= 2` `ms_apply_rflag(..., spw=<continuum_spws>)` rounds on continuum SPWs only, `datacolumn='corrected'`, never amplitude-clipping targets, never running automatic `freqdev` `rflag` or `surviving_spws` dropping on spectral-line / maser SPWs, and never destructively flagging whole SPWs) and RE-RUN `ms_spw_amp_severity(..., spw=<surviving_spws>)` to verify the surviving continuum SPWs are clean BEFORE calling `ms_tclean`.
- **Read `11-imaging.md`** before calling `ms_tclean` for any target or calibrator imaging (never guess `specmode`, `deconvolver`, `cell`, `imsize`, `gridder`, `threshold`, `nsigma`, `pblimit`, `pbmask`, or masking parameters from memory).
