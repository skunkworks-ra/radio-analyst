# 01 -- Phase 1 Inspection Workflow (Orientation)

## Purpose

Answer **"What is in this dataset?"** before running Phase 2 instrument sanity
(`01b-workflow-phase2.md`). Complete `I1`--`I6` in order; never skip ahead if
Phase 1 metadata gates fail. Tool responses return bare values under `data` and
non-`COMPLETE` flags under `field_flags` (never `.value` / `.flag` wrappers).
Note that `field_flags` collapses identical list-item flags into grouped paths
(`fields[*]`, `fields[a..b]`, `fields[i,j]`, or `fields[i]`): always check all
matching patterns for index `i` before assuming a field is `COMPLETE`.

---

## Phase 1 algorithm

```
I1.  Observation metadata (Step 1.1):
     - Call ms_observation_info(ms_path).
     - Check T.meta: if status == 'error' (error_type == 'INSUFFICIENT_METADATA',
       empty OBSERVATION or blank/unknown TELESCOPE_NAME) OR telescope_name is
       blank/unknown OR telescope_name is UNAVAILABLE in field_flags -> STOP
       (no band, PB, or array config possible).
     - Note total_duration_s / total_duration_human (snapshot < 1 h, standard
       4--12 h, deep/concat > 12 h) and history_entries (0 entries on an
       allegedly calibrated MS is a red flag).

I2.  Field roles, mosaics, and calibrator resolution (Step 1.2):
     - Call ms_field_list(ms_path, workdir=workdir).
     - Read each field's field_role and check any matching field_flags entry
       (fields[i], fields[*], fields[a..b], or fields[i,j]):
       * No matching field_flags entry (COMPLETE) -> role from MS scan intents.
       * INFERRED -> no MS intents; role is catalogue-inferred only (MUST
         cross-check against scan time shares in I4).
       * UNAVAILABLE (field_role is None) -> neither intents nor catalogue match;
         report unidentified field for user/time-share review.
       * Role disagreement warning (intents vs catalogue) -> field_role follows
         intents, catalogue_role keeps catalogue; report BOTH (never silently
         override MS intents with catalogue priors).
     - Verify minimum calibration complement (T.roles): >= 1 flux/bandpass cal,
       >= 1 phase cal per target (within ~15 deg on sky for VLA), >= 1 target.
     - Flag multi-pointing mosaics (multiple fields sharing source_id or
       mosaic_groups[] present).
     - Check calibrator resolution, baseline warnings, & coordinates per field:
       * resolved_source == True -> if COMPLETE (bundled catalogue) consult
         05-calibrator-science.md; if INFERRED (VLA cal list) record warning's
         uvrange.
       * Warning 'do not use this field as a calibrator' (grade X or < 70%
         antennas with 4 baselines) -> report field unusable.
       * Warning naming antennas with < 4 baselines inside uvrange -> record
         every named antenna (gets no solution on that field at those scan
         times; feeds {UV_EXCLUDED_ANTS} in precal P8a.4 and calibrate C2a).
       * Warning 'graded X ... configuration unknown' -> report 'usable only
         outside X configs' so calibration confirms config.
       * Matching field_flags entry for resolved_source == 'UNAVAILABLE' ->
         report 'resolved status unverified' (not 'unresolved').
       * Matching field_flags entry for ra_j2000_deg == 'SUSPECT' -> broken
         UVFITS coordinates (elevation/PA unavailable for affected fields).

I3.  Scan cadence and gaps (Step 1.3):
     - Call ms_scan_list(ms_path, workdir=workdir) (pass workdir because scans[]
       holding integration_s offloads to detail_path when n_scans > 20).
     - Check calibrator/target alternation (bookend or mid-track flux cal,
       phase-cal <-> target bracketing), scan number gaps (warn explicitly),
       and integration_s against T.cadence.

I4.  Time budget and intent cross-check (Step 1.4):
     - Call ms_scan_intent_summary(ms_path).
     - Check by_intent[].fraction against T.roles (flag calibrator-only / test
       tracks or any INFERRED role whose time share contradicts its role, e.g.
       90% on a field inferred as flux cal).
     - If intent_completeness == 'UNAVAILABLE', cross-check field-name
       breakdown against I2 field roles.

I5.  Spectral windows and frequency coverage (Step 1.5):
     - Call ms_spectral_window_list(ms_path).
     - Confirm spectral_windows[].band_name matches science goal, count n_spw,
       flag any 1-channel frequency-averaged SPWs (n_channels == 1 -> scalar
       bandpass only), and check spectral_windows[].channel_width_hz against
       T.spw for spectral-line work.

I6.  Correlator polarization setup (Step 1.6):
     - Call ms_correlator_config(ms_path).
     - Record polarization_basis (circular vs linear), check full_stokes
       against T.pol (if False, only parallel hands RR+LL / XX+YY exist --
       full polcal/IQUV impossible), and cross-check dump_time_s against I3
       integration_s.
     - Proceed to Phase 2 (01b-workflow-phase2.md I7--I12).
```

---

## Thresholds

| Name | Rule / Reference Range |
|---|---|
| `T.meta` | `ms_observation_info`: `status == 'ok'` (not `INSUFFICIENT_METADATA`) and `telescope_name` non-blank and not `UNAVAILABLE` in `field_flags`; else STOP |
| `T.roles` | Minimum viable calibration: `>= 1` flux/bandpass cal, `>= 1` phase cal per target (VLA `<= ~15 deg`), `>= 1` science target. Typical time shares (`by_intent[].fraction`): flux/BP `5--15%`, phase cal `10--20%`, target `65--80%` |
| `T.cadence` | Typical `integration_s`: VLA `1--10 s` (`50 ms` fast), MeerKAT `2--8 s`, uGMRT `2--8 s`. Warn on phase-cal `integration_s > 60 s` (decorrelation risk) or scan number gaps |
| `T.spw` | Spectral line work requires `>= 3--5` channels across line width (flag `< 1 kHz` as unusual); `spectral_windows[].n_channels == 1` means frequency-averaged (scalar bandpass only) |
| `T.pol` | `full_stokes == False` -> parallel hands only (Stokes I / V feasible; full polcal & linear Q/U impossible) |

---

## Phase 1 tool sequence (Steps 1.1--1.6)

| Step | Tool call | Key fields to inspect |
|---|---|---|
| Step 1.1 (`I1`) | `ms_observation_info(ms_path)` | `status`/`error_type`, `telescope_name`, `field_flags['telescope_name']`, `total_duration_s` / `total_duration_human`, `history_entries` |
| Step 1.2 (`I2`) | `ms_field_list(ms_path, workdir=workdir)` | `fields[].field_role`, `catalogue_role`, `intent_coverage_fraction`, `mosaic_groups`, `resolved_source`, `ra_j2000_deg`, grouped `field_flags`, `warnings` (incl. `< 4`-baseline antennas) |
| Step 1.3 (`I3`) | `ms_scan_list(ms_path, workdir=workdir)` | scan sequence/alternation, gaps, `scans[].integration_s` (inline or via `detail_path` when `n_scans > 20`) |
| Step 1.4 (`I4`) | `ms_scan_intent_summary(ms_path)` | `by_intent[].fraction` (or per-field breakdown), `intent_completeness` |
| Step 1.5 (`I5`) | `ms_spectral_window_list(ms_path)` | `n_spw`, `spectral_windows[].{band_name, total_bw_hz, channel_width_hz, n_channels}` |
| Step 1.6 (`I6`) | `ms_correlator_config(ms_path)` | `polarization_basis`, `full_stokes`, `dump_time_s` |

---

## Next stage

Proceed immediately to Phase 2 Instrument Sanity (`01b-workflow-phase2.md` `I7`--`I12`),
beginning with `ms_antenna_list` (`I7` / Step 2.1 stop conditions).
