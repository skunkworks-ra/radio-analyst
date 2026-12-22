# 01b -- Phase 2 Inspection Workflow (Instrument Sanity)

## Purpose

Answer **"Is this dataset trustworthy enough to calibrate?"** after Phase 1
orientation (`01-workflow.md` `I1`--`I6`) is clean. Execute `I7`--`I12` in order;
pass `workdir=workdir` (when available) so offloaded detail sidecars are written
to disk instead of dropped. Tool responses return bare values under `data` and
non-`COMPLETE` flags under `field_flags` (never `.value` / `.flag` wrappers).

---

## Phase 2 algorithm

```
I7.  Antenna table integrity (Step 2.1):
     - Call ms_antenna_list(ms_path, workdir=workdir) (antennas[] is offloaded
       to detail_path).
     - Check T.ant:
       * status == 'error' (error_type == 'INSUFFICIENT_METADATA': orphaned
         antenna IDs, or purely numeric antenna names with unusable ECEF
         positions) -> STOP (cannot proceed).
       * Purely numeric antenna names with valid ECEF positions (status == 'ok'
         with warning) -> warn and proceed.
     - Check warnings, field_flags['antennas[...].x_m'] (SUSPECT), or
       detail_path for any antenna at position (0, 0, 0) (geometrically invalid
       baselines), and compare n_antennas against expected array complement
       (VLA 27, MeerKAT 64 / MeerKAT+ 80, uGMRT 30).

I8.  Baseline geometry, resolution, and LAS (Step 2.2):
     - Call ms_baseline_lengths(ms_path, workdir=workdir) (per_spw_derived[]
       holding per-SPW resolution_arcsec and las_arcsec is offloaded to
       detail_path; resolution_arcsec_range is inline).
     - Record resolution_arcsec_range (approx lambda/B_max), per-SPW las_arcsec
       from detail_path (lambda/B_min; extended emission larger than LAS
       resolves out), and classify array configuration from max_baseline_m
       (T.config; state inferred VLA config in report).

I9.  Elevation vs time (Step 2.3):
     - Call ms_elevation_vs_time(ms_path, workdir=workdir) (fields_summary[]
       is inline; per-scan fields[].scans[] with el_start_deg, el_mid_deg,
       el_end_deg, el_min_deg is offloaded to detail_path).
     - Classify fields/scans against T.el (< 10 deg unusable; 10--20 deg
       recommend flagging via flagcmd or manual flagging BEFORE calibration;
       20--30 deg acceptable; > 30 deg normal).
     - From detail_path fields[].scans[], note rising vs setting target scans
       and whether the target transits.

I10. Parallactic angle coverage (Step 2.4):
     - Call ms_parallactic_angle_vs_time(ms_path).
     - Check T.pa: fields[].validation_status == 'PENDING' -> NEVER use
       pa_feed_start_deg / pa_feed_end_deg / pa_feed_range_deg for D-term
       solves; use fields[].pa_sky_range_deg for coverage assessment only.
     - Record fields[].pa_sky_range_deg for every field (do NOT grade it here;
       09-polcal-execution.md T.pa_coverage governs Df+QU on polarized /
       unknown-pol calibrators, while zero-pol Df and Xf need no PA spread).
     - If fields[].mount_type is equatorial -> note constant PA (alt-az D-term
       spread criterion does not apply).

I11. Antenna shadowing (Step 2.5):
     - Call ms_shadowing_report(ms_path).
     - Check T.shadow:
       * 'method' in field_flags (flag == 'UNAVAILABLE' or 'INFERRED') ->
         report 'shadowing not measured by flagdata' (NOT 'no shadowing'; see
         06-failure-modes.md).
       * 'method' absent from field_flags (COMPLETE) -> real measurement; flag
         any shadowing on flux/bandpass calibrator scans as high priority and
         note compact-array low-elevation shadowed_antennas (cross-match
         flag_cmd_shadow_entries[].time with ms_elevation_vs_time for scans).
       * field_flags['tolerance_m']['flag'] == 'SUSPECT' -> non-default
         tolerance did not take effect; interpret fractions as tolerance=0.

I12. Pre-existing antenna flag fractions (Step 2.6):
     - Call ms_antenna_flag_fraction(ms_path).
     - Classify every antenna's per_antenna[].flag_fraction against T.ant_flag
       (> 0.80 effectively dead, > 0.30 significant loss, < 0.05 benign).
     - Cross-check flag_cmd_summary (n_total, n_unapplied, by_reason) and
       per_antenna[].flag_cmd (n_attributed, by_reason): high unapplied online
       commands with low data flag fraction is expected BEFORE preflag (import
       uses applyflags=False) and a defect AFTER preflag (inspect
       preflag_cmds.txt; never apply online flags off the tools).
     - Note if heavily flagged antennas are core antennas (compressing short
       baselines and reducing effective LAS).
     - Proceed to go/no-go summary (04-diagnostic-reasoning.md) or Stage 2
       precal (10-precal-workflow.md).
```

---

## Thresholds

| Name | Limit / Reference |
|---|---|
| `T.ant` | `status == 'ok'` (not `INSUFFICIENT_METADATA`: zero orphaned IDs, and no numeric-only names with unusable ECEF positions); warn-and-proceed if numeric names have valid ECEF positions; flag any `(0, 0, 0)` position |
| `T.config` | VLA `B_max`: D `<= 1 km`, C `<= 3.4 km`, B `<= 11.1 km`, A `<= 36.4 km`. Expected complements: VLA `27`, MeerKAT `64` (`80` MeerKAT+), uGMRT `30` |
| `T.el` | `< 10 deg` unusable; `10--20 deg` recommend `flagcmd` / manual flagging before calibration; `20--30 deg` acceptable; `> 30 deg` normal |
| `T.pa` | `fields[].validation_status == 'PENDING'` -> `fields[].pa_sky_range_deg` only (never `pa_feed_*_deg`). For `Df+QU` feasibility (`09-polcal-execution.md` `T.pa_coverage`): `>= 60 deg` well conditioned, `30--60 deg` usable (caveat), `< 30 deg` infeasible / degenerate |
| `T.shadow` | Trust `shadowing_detected` only when `'method'` is absent from `field_flags` (`COMPLETE`); `'method'` in `field_flags` (`UNAVAILABLE` or `INFERRED`) = unmeasured; `tolerance_m` `SUSPECT` = tolerance `0` answer |
| `T.ant_flag` | `per_antenna[].flag_fraction`: `> 0.80` effectively dead (exclude from calibration); `> 0.30` significant data loss (investigate); `< 0.05` benign |

---

## Phase 2 tool sequence (Steps 2.1--2.6)

| Step | Tool call | Key fields to inspect |
|---|---|---|
| Step 2.1 (`I7`) | `ms_antenna_list(ms_path, workdir=workdir)` | `status`/`error_type`, `n_antennas`, `warnings`, `field_flags['antennas[...].x_m']`, `detail_path` (`antennas[]`) |
| Step 2.2 (`I8`) | `ms_baseline_lengths(ms_path, workdir=workdir)` | `max_baseline_m`, `min_baseline_m`, `resolution_arcsec_range`, `detail_path` (`per_spw_derived[].{resolution_arcsec, las_arcsec}`) |
| Step 2.3 (`I9`) | `ms_elevation_vs_time(ms_path, workdir=workdir)` | `fields_summary[].{el_min_deg, el_max_deg, n_scans_below_threshold}`, `warnings`, `detail_path` (`fields[].scans[].{el_start_deg, el_mid_deg, el_end_deg, el_min_deg}`) |
| Step 2.4 (`I10`) | `ms_parallactic_angle_vs_time(ms_path)` | `fields[].{pa_sky_range_deg, mount_type, validation_status}` |
| Step 2.5 (`I11`) | `ms_shadowing_report(ms_path)` | `shadowing_detected`, `shadow_flag_fraction`, `shadowed_antennas`, `flag_cmd_shadow_entries`, `field_flags['method']`, `field_flags['tolerance_m']` |
| Step 2.6 (`I12`) | `ms_antenna_flag_fraction(ms_path)` | `per_antenna[].{flag_fraction, flag_cmd}`, `flag_cmd_summary.{n_total, n_unapplied, by_reason}` |
