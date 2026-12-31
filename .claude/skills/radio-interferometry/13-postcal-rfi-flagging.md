# 13 -- Post-Calibration Target RFI Flagging & Channel Triage

## Purpose

Remove residual continuum RFI from the science target's `CORRECTED_DATA` after
calibration (`applycal`) using bounded `rflag` (no amplitude clipping, no
destructive whole-SPW flagging), and emit the clean `{SURVIVING_SPWS}` selection
for imaging, self-calibration, and IQUV continuum imaging. "Postcal algorithm"
decides every step. "Thresholds" holds every limit, once. The Step sections
after them are recipes: how to call each tool. Interactive primary-calibrator
residual clipping and manual per-channel triage live after "Next stage" and are
not part of the automated `postcal` stage bundle.

---

## Postcal algorithm

Threshold names (`T.x`) are rows of "Thresholds" below. Placeholders (`{X}`)
are rows of "Placeholder reference" below. Scope strictly to continuum SPWs on
verified science target fields (`T.scope`).

```
R1.  Validate inputs and scope (Step 1):
     - If field: argument is missing -> hard stop (never run target rflag
       without an explicit target field list).
     - Call ms_field_list({VIS}). Verify every name in {TARGET_FIELD} exists
       in fields[].name, has no calibrator role in field_role (only ["target"]
       or null allowed), and has calibrator_match and pol_calibrator null or
       omitted (slimmed >= 3-pointing mosaic entries omit those keys after
       verifying they are null; mosaic callers must pass
       mosaic_groups[].field_names, never group_name). If any check fails ->
       hard stop.
     - Set {ORIG_INPUT_SPW} (immutable) = explicit continuum spw: argument
       stripped of any :chan suffix if given, normalizing wildcard '*'
       (including stripped '*:chan') to '' (whole-SPW ID / range syntax only,
       e.g. '2,3,4,5' or '0~15', no ':' slices, no '*', no names), else ''.
       Initialize {R1_SPW} = {ORIG_INPUT_SPW}. (Exempt spectral-line / maser
       SPWs and rest-frequency line windows by passing only continuum SPWs in
       {ORIG_INPUT_SPW}.)
     - Set {R1_TIME} / {R1_FREQ} = retry-specified timedevscale / freqdevscale
       if supplied, else T.rflag Round 1 defaults (5.0 / 5.0).
     - Set {FORCE_RFLAG} = True if force_rflag: true or retry thresholds were
       supplied, else False.
     - Set {MAX_ROUNDS} = explicit max_rounds: argument (1 or 2) if supplied,
       else 2 (never > 2).

R2.  Measure baseline before flagging (Step 2):
     - ms_flag_summary({VIS}, field={TARGET_FIELD}, spw={ORIG_INPUT_SPW}) ->
       record {FLAG_BEFORE_OVERALL} (total_flag_fraction),
       per_field[].flag_fraction, and per_spw[].flag_fraction.
     - ms_spw_amp_severity({VIS}, datacolumn='CORRECTED_DATA',
       field={TARGET_FIELD}, spw={ORIG_INPUT_SPW}, workdir={WORKDIR}) -> record
       before-flagging global and per_spw[] metrics (including which SPWs
       already pass per-SPW T.spectrum for T.flag_warn).
     - If ms_spw_amp_severity errors OR every SPW in per_spw[] has
       unflagged_fraction < 0.05 (or band_floor == null, e.g. uncalibrated
       all-zero CORRECTED_DATA) -> hard stop immediately before R3
       (surviving_spws: none).
     - If global T.spectrum passes AND {FORCE_RFLAG} == False:
       * {ROUNDS_RUN} = 0, {FLAG_VER_1} = 'none', {FLAG_VER_2} = 'none',
         {FLAG_AFTER_OVERALL} = {FLAG_BEFORE_OVERALL}.
       * If any SPW in per_spw[] meets T.drop_spw (e.g. unflagged_fraction <
         0.05) -> go to R5 to exclude it into {SURVIVING_SPWS}.
       * Else -> {SURVIVING_SPWS} = {ORIG_INPUT_SPW}; go to R6 (R2 already
         recorded the spw_amp_severity stage_log marker).

R3.  Round 1 rflag on continuum target CORRECTED_DATA (Step 3):
     - ms_apply_rflag({VIS}, workdir={WORKDIR}, field={TARGET_FIELD},
       spw={R1_SPW}, datacolumn='corrected', timedevscale={R1_TIME},
       freqdevscale={R1_FREQ}, execute=False) -> run via run-step.sh.
       Read {VIS}.flagversions/FLAG_VERSION_LIST to record the new flag backup
       version name ({FLAG_VER_1}).
     - {ROUNDS_RUN} = 1.
     - Re-measure: ms_spw_amp_severity({VIS}, datacolumn='CORRECTED_DATA',
       field={TARGET_FIELD}, spw={ORIG_INPUT_SPW}, workdir={WORKDIR}).
     - Inspect global and per_spw[] against T.spectrum and T.drop_spw:
       * Global T.spectrum passes AND no SPW in per_spw[] meets T.drop_spw ->
         {SURVIVING_SPWS} = {ORIG_INPUT_SPW}; go to R5.
       * Otherwise, classify per_spw[] into:
         - drop candidates: SPWs already meeting T.drop_spw after Round 1
           (unflagged_fraction < 0.05; null chan_diff_std_over_mad on
           n_channels >= 2 with chan_diff_std != 0; discontinuous uniform
           noise/absorption outlier; or estimated_discardable_frac >= 0.50 and
           (chan_diff_std_over_mad >= 1.8 or chan_diff_gt10sigma_frac >=
           0.001)).
         - cleanable candidates: remaining SPWs (unflagged_fraction >= 0.05,
           not a drop candidate) that have chan_diff_std_over_mad >= 1.8 OR
           chan_diff_gt10sigma_frac >= 0.001, OR chan_diff_std_over_mad >= 1.5
           whenever global chan_diff_std_over_mad >= 1.5 (including single-SPW
           datasets).
       * If cleanable candidates is non-empty AND {ROUNDS_RUN} < {MAX_ROUNDS}
         -> set {R2_SPW} to the cleanable candidate SPW IDs (whole-SPW ID /
         range syntax, or {ORIG_INPUT_SPW} if all continuum SPWs are
         candidates); go to R4.
       * Else -> go to R5.

R4.  Round 2 rflag (at most ONE stricter pass; HARD CAP T.rflag <= 2 rounds;
     Step 3):
     - ms_apply_rflag({VIS}, workdir={WORKDIR}, field={TARGET_FIELD},
       spw={R2_SPW}, datacolumn='corrected', timedevscale=4.0,
       freqdevscale=4.0, execute=False) -> run via run-step.sh.
       Read {VIS}.flagversions/FLAG_VERSION_LIST to record the new flag backup
       version name ({FLAG_VER_2}).
     - {ROUNDS_RUN} = 2.
     - Re-measure full continuum scope: ms_spw_amp_severity({VIS},
       datacolumn='CORRECTED_DATA', field={TARGET_FIELD}, spw={ORIG_INPUT_SPW},
       workdir={WORKDIR}).
     - Go to R5. (Never run a 3rd rflag round.)

R5.  Per-SPW triage, surviving SPW verification, and after-flag summary
     (Step 4):
     - If {ROUNDS_RUN} > 0:
       * Call ms_flag_summary({VIS}, field={TARGET_FIELD},
         spw={ORIG_INPUT_SPW}) -> record {FLAG_AFTER_OVERALL},
         per_field[].flag_fraction, per_spw[].flag_fraction, and deltas vs R2
         (same immutable {ORIG_INPUT_SPW} scope).
       * Check T.flag_warn: if {FLAG_AFTER_OVERALL} >= 0.90 OR any SPW that
         passed per-SPW T.spectrum in R2 increased flag_fraction by > 0.50 ->
         record a prominent warning citing {FLAG_VER_1}.
     - Build {SURVIVING_SPWS} from the latest per_spw[] (continuum SPWs only):
       * Keep every SPW NOT meeting T.drop_spw (evaluating clause (d) whenever
         {ROUNDS_RUN} >= {MAX_ROUNDS}, or after Round 1 when
         estimated_discardable_frac >= 0.50).
       * If ZERO continuum SPWs survive -> hard stop (report all per_spw[]
         metrics and `surviving_spws: none`; never emit '' when 0 SPWs pass).
       * If ALL SPWs in {ORIG_INPUT_SPW} survive -> {SURVIVING_SPWS} =
         {ORIG_INPUT_SPW} ('' ONLY when {ORIG_INPUT_SPW} == ''; NEVER the
         literal word 'all').
       * If a strict subset survives -> format surviving SPW IDs in whole-SPW
         ID / range CASA syntax (e.g. '2,3,4,5' or '0~3,5~7'; no ':' or '*';
         NEVER 'all').
     - Verification call:
       * If {SURVIVING_SPWS} != {ORIG_INPUT_SPW} (SPWs were excluded by
         selection) -> call ms_spw_amp_severity({VIS},
         datacolumn='CORRECTED_DATA', field={TARGET_FIELD},
         spw={SURVIVING_SPWS}, workdir={WORKDIR}) to verify the surviving
         subset and record its stage_log marker.
       * Else ({SURVIVING_SPWS} == {ORIG_INPUT_SPW}) -> the latest post-rflag
         (or R2 when {ROUNDS_RUN} == 0) ms_spw_amp_severity call already
         verified {SURVIVING_SPWS}.
     - Check global T.spectrum on {SURVIVING_SPWS}:
       * Passes -> go to R6.
       * Fails AND {ROUNDS_RUN} == 0 AND {MAX_ROUNDS} >= 1 -> set
         {R1_SPW} = {SURVIVING_SPWS} (keep {ORIG_INPUT_SPW} immutable); go to
         R3 (run Round 1 on {R1_SPW}).
       * Fails AND {ROUNDS_RUN} == 1 AND {MAX_ROUNDS} == 2 -> set
         {R2_SPW} = {SURVIVING_SPWS}; go to R4 (run Round 2 once on
         {SURVIVING_SPWS}, then return to R5).
       * Fails AND {ROUNDS_RUN} >= {MAX_ROUNDS} -> hard stop (report global
         and per_spw[] numbers and `surviving_spws: none`; never run a 3rd
         round and never destructively flag whole SPWs).

R6.  Done (T.done). Emit the postcal handoff with:
     - before/after target flag fractions (overall, per-field, and per-SPW)
       and deltas,
     - {ROUNDS_RUN} (0, 1, or 2), timedevscale/freqdevscale per round, and
       flag backup version names ({FLAG_VER_1}, {FLAG_VER_2}),
     - before/after ms_spw_amp_severity metrics (full continuum scope and
       {SURVIVING_SPWS} subset, including spw_noise_density_ratio and
       spw_rms_ratio as secondary smoothness diagnostics),
     - dropped continuum SPW IDs and per-SPW reasons (or 'none'),
     - explicit `surviving_spws: <whole-SPW CASA syntax, or "" only if input
       spw was "" and all SPWs survived, or "none" on hard stop when no clean
       surviving continuum SPWs remain -- NEVER the word all>`.
```

Side rules:
- **Never amplitude-clip targets** (`CORRECTED_DATA` has no a-priori sky model;
  clipping clips real sky emission).
- **Never run `freqdev` `rflag` or drop `surviving_spws` on spectral-line /
  maser SPWs or rest-frequency line windows** (exempt them via `{ORIG_INPUT_SPW}`).
- **Never destructively flag whole SPWs in `postcal`** -- exclude unusable
  continuum SPWs via `{SURVIVING_SPWS}` selection only.
- **Hard cap `<= 2` `rflag` rounds** total across any `postcal` run + retry.
  Never spin 3+ rounds on persistently RFI-saturated or
  atmospheric-absorption-dominated SPWs.
- **Tool authority:** never import or run `casatasks` or `casatools` directly
  in bash (not even read-only or diagnostics). Run every generated script via
  `run-step.sh --wait 240` until `status=done` (`rc=0`).

---

## Thresholds

| Name | Limit |
|---|---|
| `T.scope` | `field` non-empty, every name exists in `ms_field_list`, has no calibrator role in `field_role` (`["target"]` or `null`), and has `calibrator_match` and `pol_calibrator` `null` or omitted on slimmed mosaic entries; continuum SPWs only (`spw={ORIG_INPUT_SPW}`, whole-SPW ID/range syntax, exempting spectral-line / maser SPWs); `datacolumn='corrected'` (`'CORRECTED_DATA'` for `ms_spw_amp_severity`); no amplitude clipping; no destructive whole-SPW flagging |
| `T.spectrum` | Global `chan_diff_std_over_mad < 1.5` AND `max_spw_chan_diff_std_over_mad < 1.8` AND `chan_diff_gt10sigma_frac < 0.001` (`< 0.1%`), all three non-null (`COMPLETE`) except on a 1-channel continuum SPW (`n_channels == 1`) where `chan_diff_*` is structurally `UNAVAILABLE`. Secondary smoothness diagnostic only (NOT a hard gate): `spw_noise_density_ratio` (`chan_diff_rms * sqrt(chan_width_hz)`) and `spw_rms_ratio`. Caveat: mixed channel widths across pooled SPWs inflate global `chan_diff_std_over_mad` (inspect per-SPW `chan_diff_std_over_mad` and `chan_diff_noise_density`; separate SPW groups if widths differ markedly), and a bright off-axis continuum source on long baselines (adjacent-channel fringe shift `2*pi*B*theta*Delta_nu/c ~ 1 rad`) can elevate `chan_diff_*` without RFI (verify before dropping clean SPWs when `rflag` does not reduce `chan_diff_*`) |
| `T.rflag` | Round 1: `timedevscale=5.0, freqdevscale=5.0` (or retry-supplied thresholds). Round 2 (optional, only if cleanable continuum SPWs still fail `T.spectrum`): `timedevscale=4.0, freqdevscale=4.0`. Hard cap: `<= {MAX_ROUNDS}` (`<= 2`) rounds total |
| `T.drop_spw` | Exclude a continuum SPW from `{SURVIVING_SPWS}` (by selection only, never destructive flagging) when: (a) `unflagged_fraction < 0.05` (`> 95%` flagged), OR (b) `n_channels >= 2` and `chan_diff_std_over_mad == null` while `(chan_diff_std == null or chan_diff_std > 0)` (no usable unflagged adjacent channel pairs), OR (c) discontinuous uniform noise / atmospheric absorption outlier among candidate continuum SPWs not already dropped by (a) or (b): use `chan_diff_noise_density` when positive and finite for **all** candidate SPWs, else fall back to `chan_diff_rms` **uniformly across all** candidate SPWs with positive finite `chan_diff_rms` (never mix `Jy * Hz^0.5` and `Jy`); requires `n_valid >= 2` candidate SPWs; let `ref = min` when `n_valid == 2`, else `ref = median` when `n_valid >= 3`; drop SPW if `val >= 3.0 * ref` AND (for `n_valid >= 3`) `val >= 2.0 *` nearest non-outlier (`< 3.0 * ref`) frequency-neighbor SPW's value (for `n_valid == 2`, `val >= 3.0 * min` already enforces a `>= 3x` jump over its sole neighbor; protects smooth physical `T_sys(nu)` gradients while catching single-SPW and multi-SPW saturation blocks), OR (d) `(chan_diff_std_over_mad >= 1.8 OR chan_diff_gt10sigma_frac >= 0.001)` when EITHER `{ROUNDS_RUN} >= {MAX_ROUNDS}` (after the final allowed round, i.e. after Round 2 or after Round 1 when `{MAX_ROUNDS} == 1`) OR (`{ROUNDS_RUN} == 1 < {MAX_ROUNDS}` AND `estimated_discardable_frac >= 0.50`). Never drop spectral-line / maser SPWs |
| `T.flag_warn` | Warn prominently (citing `{FLAG_VER_1}`) if after-rflag `total_flag_fraction >= 0.90` OR any SPW in `per_spw[]` that passed per-SPW `T.spectrum` in `R2` (`chan_diff_std_over_mad < 1.8` and `chan_diff_gt10sigma_frac < 0.001`) has `flag_fraction_after - flag_fraction_before > 0.50` |
| `T.done` | All executed `rflag` scripts `rc=0`; `0 <= {ROUNDS_RUN} <= {MAX_ROUNDS}` (`0` allowed only when `R2` already passed `T.spectrum` and `{FORCE_RFLAG} == False`); `>= 1` surviving continuum SPW; `{SURVIVING_SPWS}` in whole-SPW ID/range CASA syntax (never `'all'`, never `''` when a subset was dropped or `{ORIG_INPUT_SPW}` was non-empty); `T.spectrum` passes on `{SURVIVING_SPWS}` |

---

## Placeholder reference

Before every `ms_apply_rflag` call, write a one-line provenance check
(`parameter | tool_name -> exact_returned_value | value_to_pass`) for `field`,
`spw`, `datacolumn`, `timedevscale`, and `freqdevscale`.

| Placeholder | Source tool / arg | What to extract |
|---|---|---|
| `{VIS}` | provided | full calibrated MS path (`CORRECTED_DATA` populated on targets) |
| `{WORKDIR}` | provided | working directory for generated scripts and `stage_log.jsonl` |
| `{TARGET_FIELD}` | `field:` arg, verified via `ms_field_list` | comma-separated target field names (never numeric IDs, never calibrators, never mosaic `group_name`) |
| `{ORIG_INPUT_SPW}` | `spw:` arg (optional, immutable) | original continuum SPW selection stripped of any `:chan` suffix, normalizing wildcard `'*'` (including stripped `'*:chan'`) to `''` (whole-SPW ID/range CASA syntax `'2,3,4,5'` or `'0~15'`; no `:` or `*`), or `''` when all SPWs are continuum; never overwritten during `R1`--`R6` |
| `{R1_SPW}` | `R1` / `R5` -> `R3` | continuum SPW selection for Round 1 `ms_apply_rflag` (initialized to `{ORIG_INPUT_SPW}`, updated to `{SURVIVING_SPWS}` only if `R5` routes `{ROUNDS_RUN} == 0` -> `R3`) |
| `{FORCE_RFLAG}` | `force_rflag:` or retry arg | `True` when caller requests Round 1 regardless of `R2` `T.spectrum` (e.g. time-domain burst); default `False` |
| `{MAX_ROUNDS}` | `max_rounds:` arg (optional) | `1` or `2` (default `2`; never `> 2`) |
| `{R1_TIME}`, `{R1_FREQ}` | `T.rflag` or retry arg | Round 1 `timedevscale`, `freqdevscale` (default `5.0`, `5.0`) |
| `{R2_SPW}` | `R3` / `R5` triage of `per_spw[]` | failing cleanable continuum SPW IDs for Round 2 (whole-SPW ID/range syntax, or `{ORIG_INPUT_SPW}`) |
| `{ROUNDS_RUN}` | `R2` / `R3` / `R4` counter | number of `ms_apply_rflag` rounds executed (`0`, `1`, or `2`) |
| `{FLAG_BEFORE_OVERALL}` | `R2` `ms_flag_summary` | `total_flag_fraction` on `{TARGET_FIELD}` / `{ORIG_INPUT_SPW}` before flagging |
| `{FLAG_AFTER_OVERALL}` | `R5` `ms_flag_summary` | `total_flag_fraction` on `{TARGET_FIELD}` / `{ORIG_INPUT_SPW}` after flagging |
| `{FLAG_VER_1}`, `{FLAG_VER_2}` | `Read({VIS}.flagversions/FLAG_VERSION_LIST)` | new auto-saved flagmanager version name written by each `apply_rflag` script (or `'none'`) |
| `{SURVIVING_SPWS}` | `R5` triage of `per_spw[]` | clean surviving continuum SPW selection (whole-SPW ID/range CASA syntax; `''` ONLY when `{ORIG_INPUT_SPW} == ''` and all SPWs pass; `'none'` ONLY on hard stop when no clean surviving continuum SPWs remain; never `'all'`) |

---

## Step 1 -- Validate target fields and continuum SPW scope (R1)

```python
ms_field_list(ms_path={VIS})
```

Verify every name in `{TARGET_FIELD}` exists in `fields[].name` with no
calibrator role (`field_role` is `["target"]` or `null`, and
`calibrator_match` / `pol_calibrator` are `null` or omitted on slimmed mosaic
entries). Set immutable `{ORIG_INPUT_SPW}` from `spw:` stripped of any `:chan`
suffix (normalizing wildcard `'*'` to `''`; whole-SPW ID/range syntax only, or
`''` if all SPWs are continuum), initialize `{R1_SPW} = {ORIG_INPUT_SPW}`, `{FORCE_RFLAG}` from `force_rflag:` / retry args, and
`{MAX_ROUNDS}` from `max_rounds:` (`<= 2`).

---

## Step 2 -- Measure baseline flags and spectrum before rflag (R2)

```python
ms_flag_summary(
    ms_path = {VIS},
    field   = {TARGET_FIELD},
    spw     = {ORIG_INPUT_SPW},
)

ms_spw_amp_severity(
    ms_path    = {VIS},
    datacolumn = 'CORRECTED_DATA',
    field      = {TARGET_FIELD},
    spw        = {ORIG_INPUT_SPW},
    workdir    = {WORKDIR},
)
```

Record `total_flag_fraction`, `per_field[].flag_fraction`, and
`per_spw[].flag_fraction` from `ms_flag_summary`, plus global and `per_spw[]`
metrics from `ms_spw_amp_severity`. Passing `workdir={WORKDIR}` with
`datacolumn='CORRECTED_DATA'` records a non-mutating `spw_amp_severity` marker
in `{WORKDIR}/stage_log.jsonl`.

---

## Step 3 -- Bounded rflag on continuum target CORRECTED_DATA (R3, R4)

Round 1 (`timedevscale={R1_TIME}`, `freqdevscale={R1_FREQ}`; default `5.0 / 5.0`):

```python
ms_apply_rflag(
    ms_path      = {VIS},
    workdir      = {WORKDIR},
    field        = {TARGET_FIELD},
    spw          = {R1_SPW},
    datacolumn   = 'corrected',
    timedevscale = {R1_TIME},
    freqdevscale = {R1_FREQ},
    execute      = False,
)
```

Run the generated script via `run-step.sh --wait 240` until `status=done`
(`rc=0`). Then `Read({VIS}.flagversions/FLAG_VERSION_LIST)` to record the newly
saved `{FLAG_VER_1}` version name. Re-measure immediately:

```python
ms_spw_amp_severity(
    ms_path    = {VIS},
    datacolumn = 'CORRECTED_DATA',
    field      = {TARGET_FIELD},
    spw        = {ORIG_INPUT_SPW},
    workdir    = {WORKDIR},
)
```

Round 2 (optional, ONLY when `R3` or `R5` routes to `R4` and `{ROUNDS_RUN} <
{MAX_ROUNDS}`; hard cap `<= 2` rounds total): call `ms_apply_rflag` with
`spw={R2_SPW}`, `timedevscale=4.0`, `freqdevscale=4.0`, `execute=False`, run
via `run-step.sh`, `Read({VIS}.flagversions/FLAG_VERSION_LIST)` for
`{FLAG_VER_2}`, and re-run `ms_spw_amp_severity` with `spw={ORIG_INPUT_SPW}`
and `workdir={WORKDIR}`.

---

## Step 4 -- After-flag summary and surviving SPW verification (R5)

When `{ROUNDS_RUN} > 0`:

```python
ms_flag_summary(
    ms_path = {VIS},
    field   = {TARGET_FIELD},
    spw     = {ORIG_INPUT_SPW},
)
```

Compare `total_flag_fraction`, `per_field[].flag_fraction`, and
`per_spw[].flag_fraction` against `R2` (`T.flag_warn`). Inspect `per_spw[]`
from the latest `ms_spw_amp_severity` call (`spw_id`, `n_channels`,
`centre_freq_ghz`, `unflagged_fraction`, `estimated_discardable_frac`,
`chan_diff_std_over_mad`, `chan_diff_gt10sigma_frac`, `chan_diff_noise_density`,
`chan_diff_rms`, `chan_diff_std`) and apply `T.drop_spw` to build
`{SURVIVING_SPWS}`.

When `{SURVIVING_SPWS} != {ORIG_INPUT_SPW}` (and `{SURVIVING_SPWS} != 'none'`),
run one final verification call on the surviving subset:

```python
ms_spw_amp_severity(
    ms_path    = {VIS},
    datacolumn = 'CORRECTED_DATA',
    field      = {TARGET_FIELD},
    spw        = {SURVIVING_SPWS},
    workdir    = {WORKDIR},
)
```

---

## Next stage

When `R6` completes, hand off `{SURVIVING_SPWS}` to target imaging
(`11-imaging.md`), and pass the same `spw={SURVIVING_SPWS}` to selfcal
(`12-selfcal.md`) and IQUV continuum imaging.

---

## Interactive calibrator residual clipping & manual channel triage

(Excluded from `bundles/postcal.md`. Use only in interactive sessions when
primary calibrators still carry heavy RFI requiring re-calibration or when
manual channel/baseline inspection is requested.)

### Allowed amplitude flagging by field type

| Field type | Has a model? | Allowed amplitude flagging |
|---|---|---|
| Primary flux / polarization calibrators (3C147, 3C138, 3C286, 3C48 ...) | Yes -- `ms_setjy` / `ms_setjy_polcal` (verify with `ms_verify_model`) | Residual clip (`CORRECTED - MODEL`) via `ms_postcal_flag(datacolumn='residual')` at `N * thermal_floor` |
| Phase calibrator | No (`MODEL` is 1 Jy default) | None; `tfcrop` / `rflag` only |
| Science target | No | None; bounded continuum `rflag` + `{SURVIVING_SPWS}` selection (`R1`--`R6`) |

`ms_postcal_flag` enforces this: any `clip_sigma` / `clipmax` requires
`datacolumn='residual'` and a real `MODEL_DATA` on every selected field.

### Residual clip on primary calibrators

Calibrate the primaries robustly before clipping residuals (per-integration
phase + per-scan amplitude, not per-integration amplitude+phase, to avoid
flagging-starved runaway). Provide known-clean windows in `floor_spw` so an
RFI-dominated SPW's inflated MAD does not defeat the clip:

```python
ms_postcal_flag(
    ms_path    = calibrators.ms,
    field      = '<flux cal>,<pol angle cal>',
    datacolumn = 'residual',
    clip_sigma = 7.0,
    floor_spw  = '<clean SpWs>',
    keep_spw   = '<all candidate SpWs>',
    workdir    = {WORKDIR},
    execute    = False,
)
```

Iterate from the base flags (`applymode='calonly'` during interim rounds,
restoring the pre-clip flag version before each clip) and stop when per-SPW
flag fractions change by `< ~1%`. Then re-run the full solve chain
(`07-calibration-execution.md` / `09-polcal-execution.md`) and apply with
`applymode='calflag'`. Read per-channel primary flags: narrow spikes on a low
floor are channel-localized RFI; flat plateaus across every channel are
time/antenna loss (do not transfer as channel flags); `>= 90%` across every
channel means no usable bandpass.

### Manual per-channel / half-SPW inspection and per-SPW Stokes Q/U/V check

- To inspect per-channel statistics on targets or primaries without leaving
  the MCP tool layer, call `ms_spw_amp_severity(..., workdir=workdir)` with
  defaults (`include_per_chan=False`, `max_per_chan_records=128`), which
  offloads per-channel arrays to `<workdir>/sidecars/<ms>.spw_amp_severity.json`
  and returns `detail_path`, then `Read` `detail_path` (never write a custom
  `casatools`/`casatasks` Python script in bash). Starting reference cuts against the median `robust_sigma` of the
  cleanest SPWs (the floor): single channel `> 3 * floor`, half-SPW median
  `> 1.5 * floor` (note a hotter band-edge receiver can mimic elevated sigma
  across an entire SPW). Re-run `statwt` if manual channel cuts are applied.
- For time-domain burst inspection, use `ms_vis_amp_time_stats`. For
  per-field `CORRECTED - MODEL` residuals, use `ms_residual_stats`.
- If straight stripes appear in per-SPW dirty/lightly-cleaned Stokes Q, U, V
  images (where Q/U/V noise is free of Stokes I dirty-beam sidelobes),
  localize the offending baselines/times from stripe orientation rather than
  cutting more channels.

---

## Why (background, no rules)

- **Why adjacent-channel differences (`chan_diff_*`) instead of raw `|V|`.**
  Adjacent-channel complex differencing `|V(ch) - V(ch-1)| / sqrt(2)` on
  parallel hands cancels smooth on-axis continuum sky emission on all baselines
  (including bright extended sources where raw `|V|` is heavy-tailed), leaving
  thermal noise (`std / (1.4826 * MAD) ~ 1.0`) plus narrow-band or burst RFI.
  `chan_diff_std_over_mad` is invariant to one common noise scale only: uneven
  noise across pooled SPWs or times raises it modestly (~1.2 for a 2x spread),
  pooling SPWs with mixed channel widths (`Delta_nu`) scales per-channel noise
  as `1 / sqrt(Delta_nu)` and can push global `chan_diff_std_over_mad >= 1.5`
  even on pure Gaussian thermal noise (check per-SPW `chan_diff_std_over_mad`
  and bandwidth-normalized `chan_diff_noise_density`), and a single uniformly
  `8x`-hotter atmospheric-absorption SPW raises the pooled global ratio above
  `1.5` even though that SPW is locally Gaussian within itself (handled by
  `T.drop_spw` noise-density outlier exclusion). Furthermore, a bright off-axis
  continuum source at angular offset `theta` on baseline `B` introduces a
  channel-to-channel fringe phase rotation `Delta_phi = 2 * pi * B * theta *
  Delta_nu / c` (reaching `~1-2 rad` on long baselines such as VLA A-config
  L-band at `10'` with `2 MHz` channels), which does not cancel in
  `V(ch) - V(ch-1)` and can elevate `chan_diff_*` without RFI; verify before
  dropping clean SPWs if `rflag` does not reduce `chan_diff_*`.
- **Why `spw_noise_density_ratio` is a secondary smoothness diagnostic.**
  `chan_diff_noise_density = chan_diff_rms * sqrt(chan_width_hz)` normalizes
  mixed channel widths across SPWs. A smooth `T_sys(nu)` / atmospheric /
  sky-temperature gradient across frequency is physical; only a discontinuous
  single-SPW jump relative to both the band median and its nearest frequency
  neighbor signals an unusable atmospheric or saturated RFI window.
- **Why spectral-line / maser SPWs are exempt.** Genuine narrow astronomical
  emission or absorption lines have steep channel-to-channel sky derivatives
  that trigger `chan_diff_*` and would be destroyed by `freqdev` `rflag` or
  dropped from `surviving_spws`.
- **Why no amplitude clipping on targets.** Target `MODEL_DATA` has no a-priori
  sky model before imaging; clipping `|CORRECTED_DATA|` clips real sky
  structure.
- **Why selection (`surviving_spws`) instead of destructive whole-SPW flagging
  and why `<= 2` rounds.** Persistently RFI-saturated or atmospheric-absorption
  SPWs never converge under repeated `rflag` rounds; spinning 3--5 rounds
  wastes runtime and erodes clean channels, while selecting `{SURVIVING_SPWS}`
  is reversible and preserves the original flags if the user later inspects
  excluded windows.
