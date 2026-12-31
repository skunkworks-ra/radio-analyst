# 07b -- Gaincal Recovery Procedures

Read this only when `C8a` or `C13r` in `07-calibration-execution.md` routes you
to a Recovery Tree (or Escalation).

## Source classification

| Source type | Examples | Expected SNR | Typical `solint` | Notes |
|---|---|---|---|---|
| Bright flux cal | 3C286, 3C147, 3C48 | `> 10` (`< 5` bad) | `'inf'` (per scan) | Never `combine='scan'` |
| Phase calibrator | Secondary compact quasar | `> 3` acceptable | `'inf'` (per scan) | Standard calibrator |
| Weak calibrator | Faint `< 0.2 Jy` phase cal | `> 2` acceptable if coverage good | `'inf'` + `combine='scan'` | Loses time resolution |
| Resolved calibrator | Cas A, Cyg A, Tau A; 3C84 at P/L/Q | `> 5` expected | `'inf'` with `uvrange` | Sensitive to long baselines |

---

## Recovery Tree 1: Caltable Not Produced or Refant Amp Outlier

**Symptoms:** `gain.G` missing/empty, `n_antennas_lost >= {N_ANT}`,
`active_flagged_frac` is `null` or `== 1.0`, any `<f>` in `{CAL_FIELDS}` is
missing from `active_flagged_frac_by_field` or has `null` / `1.0`, or `{REFANT}`
in `outliers.amp_outliers_by_antenna` (`count >= 2`).

1. **Verify refant:** `ms_antenna_list(ms_path={CAL_MS})` -- confirm `{REFANT}`
   appears in the list; if not, switch to top 3 from `ms_refant` in order.
2. **Verify priors (`delay.K`, `bandpass.B`):**
   `ms_calsol_stats('{WORKDIR}/delay.K', workdir={WORKDIR})` and
   `ms_calsol_stats('{WORKDIR}/bandpass.B', workdir={WORKDIR})`. If either is
   missing or 100% flagged -> restart from `C4` (Step 2 delay).
3. **Check pre-solve flag fraction:**
   `ms_flag_summary(ms_path={CAL_MS}, field={FLUX_FIELD}, spw={ALL_SPW_WHOLE})`.
   - `> 0.50` flagged -> hard stop; escalate to pre-flagging review.
   - `0.30..0.50` -> try Retry A, then Retry B.
4. **Retry A -- alternate refants:** re-run `ms_gaincal` (Step 4) writing to
   `{WORKDIR}/gain.G` with 2nd then 3rd ranked `{REFANT}` from `C2e`. If any
   succeeds, adopt that `{REFANT}` for all remaining steps.
5. **Retry B -- relax thresholds:** keep top healthy `{REFANT}`, set
   `minsnr=2.0` and `minblperant=3` (from `{MINBLPERANT}`), write to
   `{WORKDIR}/gain.G`, and note `"degraded SNR, lower minblperant"`.
6. **Escalate:** if all three refants + Retry B fail, stop and report (see
   Escalation below).

---

## Recovery Tree 2: Low SNR

**Symptoms:** `median(non-null snr_mean) < 3.0` or
`outliers.low_snr_n_antennas > 0.20 * {N_ANT}`.

1. **Check expected SNR** against Source classification above.
2. **Test refant dependence:** retry `ms_gaincal` (Step 4) with 2nd and 3rd
   `C2e` refants. If SNR recovers, keep the better `{REFANT}`.
3. **Average more data per solution (never shorten `solint`):**
   Step 4 already uses `solint='inf'` (per scan). Compare variants empirically
   into scratch caltables (`gain_try1.G`, `gain_try2.G`):
   - `minsnr=2.0` at `solint='inf'`, `combine=''`;
   - `combine='scan'` at `solint='inf'` (weak calibrators only; **never** on
     the primary flux calibrator);
   - longer `solint` (only if an earlier override shortened `solint` below `'inf'`).
   Inspect each with `ms_calsol_stats`, pick the lowest `phase_rms_deg` /
   `amp_std` scatter at acceptable flagged fraction, and **re-solve the winning
   setting into `{WORKDIR}/gain.G`** so downstream `fluxscale` and checks read
   the winning table. Report all tested variants and why the winner won.
4. **Check bandpass quality:** `ms_calsol_stats('{WORKDIR}/bandpass.B',
   workdir={WORKDIR})`. If bandpass SNR `< 5` -> re-solve `C6` (Step 3), then
   re-run `C7`.
5. **Escalate:** if SNR stays `< 2.0` after refant + averaging retries, stop
   and report data quality as insufficient.

---

## Recovery Tree 3: Excessive Flag Jump at applycal (`>= 15` percentage points)

**Symptoms:** `C11`, `C12`, or `C13` raised a field's adjusted flag jump
(`after - before - {UV_JUMP}`) on `{FULL_MS}` by `>= 0.15`.

1. **Restore pre-applycal flags first (mandatory before any inspection or retry):**
   Run `C13r` steps 1--2 (`ms_casa_task` `flagmanager(mode='list')` then
   `flagmanager(mode='restore', versionname=<pre_7a_ver>, merge='replace')`
   on `{FULL_MS}`) so bad `calflag` flags are cleared before re-solving and
   re-applying the full `7a -> 7b -> 7c` batch.
2. **Locate flagged solutions:**
   `ms_calsol_stats('{WORKDIR}/gain.G', workdir={WORKDIR})` (and `delay.K` /
   `bandpass.B` / `{FINAL_GAIN_TABLE}`), then `ms_calsol_stats_detail` on the
   antennas it names. Optionally run `ms_applycal(..., spw={ALL_SPW_WHOLE},
   applymode='calonly', flagbackup=False)` on the affected field to inspect
   `CORRECTED_DATA` without re-writing flags.
3. **Check whether the source is resolved:**
   Inspect `ms_field_list({CAL_MS})` `resolved_source` / `warnings`.
   - Its warning gives a `uvrange` (e.g. `'<40klambda'`) and the solves did not
     use it -> re-solve `C3`--`C8` with `{BP_UVRANGE}` (`uvrange`,
     G0, K, B) and `{G_UVRANGE_BY_FIELD}` (`uvrange_by_field`, G) from `C2a`.
4. **Check per-antenna flag distribution on `{FULL_MS}`:**
   `ms_flag_summary(ms_path={FULL_MS}, field=<affected field>, spw={ALL_SPW_WHOLE})`.
   - Concentrated in 1--2 antennas -> flag the bad visibilities by hand with
     `ms_flag_data(..., execute=True)` (skip antennas already flagged under
     `C5`), switch `{REFANT}` if affected, re-solve affected + downstream tables,
     and re-apply with `applymode='calflag'`.
   - Spread across all antennas -> systematic RFI; stop and escalate to precal.
5. **Retry with higher SNR (if unresolved):** apply Tree 2 option 3 (writing
   winner to `{WORKDIR}/gain.G`), re-run `C9`--`C10`, and re-apply cleanly once.
6. **Escalate:** if the adjusted jump (`after - before - {UV_JUMP}`) stays
   `>= 0.15` after recovery -> restore the pre-applycal flag version again and
   hard stop.

---

## Recovery Tree 4: Low Coverage (`active_flagged_frac >= 0.50`)

**Symptoms:** `gain.G` exists, but `active_flagged_frac >= 0.50` (when
`{G_UVRANGE_BY_FIELD}` is empty), OR any `<f>` in `{CAL_FIELDS}` has
`active_flagged_frac_by_field[<f>] >= 0.50` or
`len(antennas_lost_by_field[<f>]) >= 0.50 * {N_ANT}`.

1. **Inspect missing antennas:** `ms_calsol_stats('{WORKDIR}/gain.G',
   workdir={WORKDIR})` (`flagged_frac`, `n_antennas_lost`, `antennas_lost`,
   `antennas_lost_by_field`, `active_flagged_frac_by_field`, `outliers`).
   Compare newly lost antennas per field against `{PRIOR_DEAD_ANTS_BY_FIELD}[<f>]`:
   - `1--3` newly lost antennas -> try Tree 1 Retry A (alternate refants) first;
     if coverage remains `< 50%`, continue below.
   - `0` newly lost antennas (spread across antennas) or `> 3` newly lost ->
     continue below (escalate if newly lost stays `> {MAX_NEW_LOST_ANTS}`).
2. **Relax `minblperant`:** retry `ms_gaincal` (Step 4) into `{WORKDIR}/gain.G`
   with `minblperant=3` (from `{MINBLPERANT}`). If `active_flagged_frac` and
   every `active_flagged_frac_by_field[<f>]` drop `< 0.50` (and `< 50%`
   antennas lost per field), keep and note.
3. **Average more data per solution:** run Tree 2 option 3, writing the winning
   setting to `{WORKDIR}/gain.G`.
4. **Check prior caltables:** `ms_calsol_stats('{WORKDIR}/bandpass.B',
   workdir={WORKDIR})`. If bandpass is corrupt -> restart from `C6` (Step 3).
5. **Escalate:** if `active_flagged_frac >= 0.50` (or any field
   `active_flagged_frac_by_field[<f>] >= 0.50` or `>= 50%` antennas lost)
   persists after all retries, stop and escalate to data-quality review.

---

## Escalation criteria (hard stop)

Stop and report if **any** hold:

| Condition | Action |
|---|---|
| All 3 refants fail to produce `gain.G` | Check MS structure (`ms_antenna_list`, `ms_field_list`) |
| SNR stays `< 2.0` after refant + averaging retries | Data quality too poor for science goal |
| Any applied field's adjusted flag jump (`after - before - {UV_JUMP}`) stays `>= 0.15` after restore + recovery | Strong RFI or hardware issue; escalate to precal + online flags |
| Coverage never reaches `50%` (`active_flagged_frac >= 0.50`, or any field `active_flagged_frac_by_field >= 0.50` / `>= 50%` antennas lost) | Verify field/scan selection with `ms_field_list` (`n_scans` / `scan_schedule`) |
| Refant missing from `ms_antenna_list` | MS antenna table corrupt or incomplete |

Report: refants tried in order, SNR / flagged fraction at each attempt, the
original `gain.G` stats (if produced), and recommended next action.
