---
name: ms-simulator
description: >
  Simulate arbitrary CASA Measurement Sets from conversational input.
  Auto-invoked when user asks to simulate, generate, or create synthetic
  visibility data for VLA/MeerKAT/uGMRT or custom arrays.
allowed-tools: Bash,
               Read,
               Write,
               Edit,
               mcp__plugin_radio-analyst_ms-inspect__ms_observation_info,
               mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_scan_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_scan_intent_summary,
               mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_correlator_config,
               mcp__plugin_radio-analyst_ms-inspect__ms_antenna_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_baseline_lengths
---

# MS Simulator Skill

Translate a natural-language observation description into a complete, validated CASA Measurement Set using `casatools.simulator` (`sm`).

## Simulation algorithm

```
SIM1  Parse request; extract telescope/array, config, band/SPWs, sources, duration, corruption, output path.
        Ask at most 1 concise question ONLY if a required field is genuinely ambiguous
        (see 01-conversation-protocol.md); fill all unspecified fields from defaults.
SIM2  Estimate output size: bytes = N_bl * N_chan * N_pol * N_time * 16.
        If bytes > T.size_warn_gb -> warn user and offer coarser dump time / fewer channels / shorter track.
        Present compact parameter summary and wait for confirmation
        (skip confirmation ONLY if user explicitly asked to run immediately).
SIM3  Resolve array geometry, feed basis, and observatory location (02-antenna-configs.md):
        - Shipped CASA configs live at ctsys.resolve("alma/simmos") (NOT casatools.casadata.datapath).
        - Normalize # coordsys= header (XYZ -> "global", LOC* -> "local", LONG* -> "longlat").
        - Match feed & polarization basis: VLA/uGMRT -> "perfect R L" + RR/LL; MeerKAT -> "perfect X Y" + XX/YY.
SIM4  Build MS frame (Stage 1, 05-execution.md):
        - Open NEW MS with sm.open(ms=msname) (ONLY here -- sm.open wipes any existing MS).
        - Call sm.setconfig, sm.setfeed, sm.setspwindow (once per SPW), sm.setfield (once per field).
        - Call sm.setlimits(shadowlimit=0.001, elevationlimit="8deg") and sm.setauto(autocorrwt=0.0)
          so shadowing/elevation cutoffs apply and cross-correlations only are written.
        - Set scan timing with sm.settimes:
            * Single source or sources within T.ra_sep_hr of each other -> usehourangle=True.
            * Sources separated by > T.ra_sep_hr in RA -> usehourangle=False with per-source transit offsets.
        - Call sm.observe per scan with state_obs_mode set (so scan intents populate STATE).
        - Close sm.close().
SIM5  Build sky model (Stage 2, 03-spectral-source.md):
        - Point/Gaussian sources -> componentlist (cl.addcomponent -> cl.rename).
        - Extended emission / cubes / pixel injection -> image (ia.fromshape / ia.modify / ia.putchunk).
SIM6  Predict noiseless visibilities (Stage 3, 03-spectral-source.md):
        - Component list / standard image -> sm.openfromms(msname) -> sm.predict(...) -> sm.close().
          sm.predict writes directly to DATA (leaves MODEL_DATA at 1+0j). Do NOT overwrite DATA from MODEL_DATA.
        - DFT point accuracy (ft, usescratch=True) or mosaic/heterogeneous (tclean, savemodel="modelcolumn"):
          these write MODEL_DATA only -> MUST copy MODEL_DATA -> DATA via tb.putcol before corruption.
SIM7  Inject optional bandpass, thermal noise, & calibration errors (Stages 4-5, 04-corruption-noise.md):
        - If bandpass ripple is requested -> inject antenna/channel complex gains directly on DATA via
          casatools.table BEFORE adding thermal noise (sm.setbandpass is disabled in CASA 6.7).
        - Reopen with sm.openfromms(msname).
        - Configure sm.setnoise (quantity strings for tsys-atm: pwv="5.0mm", altitude="2124.0m") plus any
          requested sm.setgain / sm.setleakage / sm.settrop, then call sm.corrupt() ONCE and sm.close().
        - For heterogeneous dishes without tsys-atm, inject per-baseline D_ref^2/(D1*D2) noise + matching
          SIGMA/WEIGHT via per-DATA_DESC_ID casatools.table (tb.query, mirroring DATA -> CORRECTED_DATA
          when present).
SIM8  Execute script and validate output MS (Stage 6, 05-execution.md):
        - Run script using the plugin CASA Python interpreter injected by SessionStart (or pixi run python
          inside a repo clone); check exit code and output path.
        - Validate with ms_observation_info, ms_field_list, ms_spectral_window_list, ms_correlator_config,
          ms_scan_list, ms_scan_intent_summary, ms_antenna_list, ms_baseline_lengths.
        - Report path, size, row/scan/SPW/antenna counts, and whether all fields are well-formed.
```

## The six-stage pipeline

| Stage | What happens | Key calls |
|---|---|---|
| 1. MS frame | Empty MS with antennas, feeds, SPWs, fields, limits, scan schedule | `sm.open`, `setconfig`, `setfeed`, `setspwindow`, `setfield`, `setlimits`, `setauto`, `settimes`, `observe` |
| 2. Sky model | Component list and/or image cube | `cl.addcomponent`, `ia.fromshape` |
| 3. Predict | Fill `DATA` (via `sm.predict`) or `MODEL_DATA -> DATA` (via `ft`/`tclean`) | `sm.openfromms` + `sm.predict`, or `ft` / `tclean` + `tb.putcol` |
| 4. Noise | Thermal noise in `DATA` | `sm.openfromms`, `sm.setnoise`, `sm.corrupt` |
| 5. Errors | Optional gain drift, leakage, troposphere, or table-level bandpass | `sm.setgain`, `sm.setleakage`, `sm.settrop`, `sm.corrupt` (table edit for bandpass) |
| 6. Validate | Confirm MS metadata, scans, SPWs, antennas, baselines | `ms-inspect` Phase 1 tools + `ms_antenna_list` / `ms_baseline_lengths` |

## Thresholds

| Name | Value | Meaning |
|---|---|---|
| `T.size_warn_gb` | `1.0 GB` | Warn before generating if estimated `N_bl * N_chan * N_pol * N_time * 16` exceeds `1 GB` |
| `T.ra_sep_hr` | `1.0 h` | Switch from `usehourangle=True` to `usehourangle=False` with per-source transit offsets when field RAs differ by `> 1 h` |
| `T.max_ask_turns` | `1` | Ask at most one concise clarifying question before defaulting remaining parameters |

## Supporting knowledge files

Each file below is a **sibling of this `SKILL.md`** in the same directory. Resolve each name against this file's directory, not the working directory and not `.claude/skills/` (when installed as a plugin, this skill lives in a cache directory):

- `01-conversation-protocol.md` -- parameter extraction, defaults, pushback table, confirmation summary.
- `02-antenna-configs.md` -- CASA `simmos` config loader, VLA/MeerKAT/uGMRT tables, custom & heterogeneous arrays.
- `03-spectral-source.md` -- SPW/polarization tables, sky models, visibility prediction (`sm.predict` vs `ft` vs `tclean`), calibrator fluxes.
- `04-corruption-noise.md` -- `simplenoise`, `tsys-atm`, heterogeneous noise, calibration corruptions, realism presets.
- `05-execution.md` -- self-contained script skeleton, multi-source scheduling, execution, validation, and verified CASA pitfalls.
