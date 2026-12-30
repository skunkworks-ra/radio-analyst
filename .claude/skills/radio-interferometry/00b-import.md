# 00b -- Raw ASDM/SDM Import and Continuum SPW Split

## Purpose

Inspect a raw ASDM/SDM directory before conversion, convert it into a verified
CASA Measurement Set with saved online flag commands, and split out continuum
science SPWs when mixed spectral-line or setup/pointing SPWs are present.
"Import algorithm" decides every step. "Thresholds" holds every limit, once.
The Step sections after them are recipes: how to call each tool.

---

## Import algorithm

Threshold names (`T.x`) are rows of "Thresholds" below. Placeholders (`{X}`)
are rows of "Placeholder reference" below.

```
M1.  Validate inputs:
     - Require sdm_path= and workdir=. If either is missing -> hard stop.
     - Set {MS_NAME} = explicit ms_name= if given, else '' (defaults to
       <asdm_stem>.ms inside {WORKDIR}, where asdm_stem strips any final
       suffix such as .asdm or .NNN on dotted VLA archive names).
     - Set {USER_SPW} = explicit spw= if given (whole-SPW CASA syntax), else ''.
     - Set {SPW_MODE} = explicit spw_mode= ('continuum' or 'all'), default
       'continuum'.

M2.  Triage raw ASDM XML before converting (Step 1):
     - Call ms_sdm_summary(sdm_path={SDM_PATH}) (pure XML, no CASA; unwraps a
       single-SDM parent directory automatically).
     - Record {RESOLVED_SDM} = sdm_dir, {TELESCOPE} = telescope,
       {ARRAY_CONFIG} = array_config, {BAND} = band_inferred,
       {CORR_PRODUCTS} = correlation_products (list[list[str]] per Polarization
       row), {FULL_STOKES} = ('yes' if any cross-hand such as RL/LR or XY/YX
       appears in any inner list of {CORR_PRODUCTS} else 'no'), per-SPW
       spectral_windows[].spectral_mode_inferred classes, fields[],
       scan_intent_counts, and target_max_elevation_deg.
     - Check T.triage: if n_scans == 0 OR n_spw == 0 OR fields[] is empty ->
       hard stop (empty or corrupt SDM). Note any warning if no calibrator
       intent appears or target_max_elevation_deg is very low, and proceed.

M3.  Convert ASDM to CASA MS (Step 2):
     - Retry check: if {WORKDIR}/stage_log.jsonl already records completed
       import_asdm products ({RAW_MS} and {ONLINE_FLAGS}) that pass M4
       ms_verify_import (T.import), skip M3 and go to M5 (importasdm sets
       overwrite=False).
     - Otherwise call ms_import_asdm(asdm_path={RESOLVED_SDM},
       workdir={WORKDIR}, ms_name={MS_NAME}, execute=False) -> run generated
       import_asdm.py via run-step.sh --wait 240 until status=done (rc=0)
       (large SDMs can take 10--30 min; keep re-attaching while
       status=running).
     - Note: ms_import_asdm(..., execute=False) returns null (UNAVAILABLE) for
       ms_path and online_flag_file. Extract exact {RAW_MS} and {ONLINE_FLAGS}
       after run-step.sh finishes from run-step.sh stdout ('Import complete:' /
       'Online flags saved:') or {WORKDIR}/stage_log.jsonl import_asdm product
       entries (never guess <sdm_dir>.ms).

M4.  Verify imported MS and online flag file (Step 3):
     - Call ms_verify_import(ms_path={RAW_MS}, online_flag_file={ONLINE_FLAGS}).
     - Check T.import: require ms_valid == True AND flag_file_exists == True
       AND ready_for_preflag == True (flag_file_n_commands > 0). If any fails
       -> hard stop (do not proceed on a broken import or empty flag file).

M5.  Inspect SPWs and split continuum SPWs when needed (Step 4):
     - Call ms_spectral_window_list(ms_path={RAW_MS}).
     - Classify every SPW in spectral_windows[] using total_bw_hz,
       channel_width_hz, correlations, and ms_sdm_summary
       spectral_windows[].spectral_mode_inferred (do NOT assume
       suggested.science_spw_string is continuum-only; it is ALMA-only and
       includes spectral-line science windows). Identify the continuum science
       SPW IDs ({RAW_CONT_SPWS}, whole-SPW syntax) vs spectral-line and
       dummy/setup/pointing SPWs (e.g. different band, 2-corr [RR,LL] alongside
       4-corr science SPWs, or null correlations).
     - Decide whether to split (T.split):
       * If {USER_SPW} is non-empty -> set {KEEP_SPWS} = {USER_SPW}. If it
         selects every SPW in spectral_windows[] -> no split ({DOWNSTREAM_MS} =
         {RAW_MS}; set {CONTINUUM_SPWS} = '' if all SPWs are continuum else
         {RAW_CONT_SPWS}). Else split {KEEP_SPWS}.
       * Else if {SPW_MODE} == 'all' -> no split ({DOWNSTREAM_MS} = {RAW_MS};
         set {CONTINUUM_SPWS} = '' if all SPWs in {RAW_MS} are continuum, else
         {RAW_CONT_SPWS} in {RAW_MS} SPW numbering so downstream continuum
         stages exempt line/setup SPWs).
       * Else ({SPW_MODE} == 'continuum'):
         - If zero continuum science SPWs exist -> hard stop (nothing to split
           for continuum science; emit continuum_spws: "none").
         - If all SPWs in {RAW_MS} are homogeneous continuum science SPWs -> no
           split ({DOWNSTREAM_MS} = {RAW_MS}, {CONTINUUM_SPWS} = '').
         - Else (mixed line + continuum or setup/pointing SPWs present) -> set
           {KEEP_SPWS} = {RAW_CONT_SPWS} and split.
     - When splitting:
       1. Check {ONLINE_FLAGS} for any non-comment 'spw=' tokens across the
          entire file (Read first ~20 lines with limit=20 + bash
          `grep -v '^[[:space:]]*#' <file> | grep -ciE '\bspw[[:space:]]*=' || true`;
          never Read a multi-MB flag file in full, never edit {ONLINE_FLAGS}).
          If count > 0 -> hard stop and warn that CASA split renumbers SPWs
          from 0 so spw= tokens in {ONLINE_FLAGS} must be remapped before
          applying to continuum.ms.
       2. If an incomplete {WORKDIR}/continuum.ms already exists from a failed
          retry, move it into {WORKDIR}/rejected/ (ms_casa_task refuses to
          overwrite an existing outputvis).
       3. Call ms_casa_task(task='split', params={'vis': {RAW_MS},
          'outputvis': '{WORKDIR}/continuum.ms', 'spw': {KEEP_SPWS},
          'datacolumn': 'data', 'keepflags': True}, workdir={WORKDIR},
          execute=False) -> run via run-step.sh --wait 240 until status=done
          (rc=0).
       4. Call ms_spectral_window_list(ms_path='{WORKDIR}/continuum.ms') ->
          confirm n_spw > 0 matching the kept SPW count (T.split). Set
          {DOWNSTREAM_MS} = '{WORKDIR}/continuum.ms'. Set {CONTINUUM_SPWS}
          strictly in {DOWNSTREAM_MS}'s renumbered 0-based SPW coordinates:
          '' when every SPW in continuum.ms is continuum (normal continuum
          split), or explicit renumbered continuum SPW IDs when {USER_SPW}
          intentionally kept both continuum and non-continuum SPWs. NEVER emit
          pre-split {KEEP_SPWS} IDs or the literal word 'all' in
          continuum_spws:.

M6.  Done (T.done). Report the SDM summary ({TELESCOPE}, {ARRAY_CONFIG},
     {BAND}, {FULL_STOKES}, SPW counts), {RAW_MS}, {ONLINE_FLAGS}
     (flag_file_n_commands), split status (pre-split {KEEP_SPWS} / dropped
     SPWs), and exact downstream {DOWNSTREAM_MS}, {ONLINE_FLAGS}, and
     {CONTINUUM_SPWS} (in {DOWNSTREAM_MS} numbering: '' if all continuum,
     explicit whole-SPW IDs if mixed, never 'all').
```

Side rules:
- **`ms_casa_task` is granted ONLY for `split` in `M5`.** Never use
  `ms_casa_task` for `importasdm`, `flagdata`, or any other task.
- **Never edit `.flagonline.txt`.** Pass `{ONLINE_FLAGS}` unchanged to Stage 2
  (`precal`).
- **Tool authority:** never import or run `casatasks` or `casatools` directly
  in bash (not even read-only or diagnostics). Run every generated script via
  `run-step.sh --wait 240` until `status=done` (`rc=0`).

---

## Thresholds

| Name | Limit |
|---|---|
| `T.triage` | `ms_sdm_summary`: `n_scans > 0`, `n_spw > 0`, and `fields` non-empty; else hard stop |
| `T.import` | `ms_verify_import`: `ms_valid == True`, `flag_file_exists == True`, and `ready_for_preflag == True` (`flag_file_n_commands > 0`); else hard stop |
| `T.split` | `spw_mode='continuum'` with zero continuum science SPWs -> hard stop (`continuum_spws: "none"`). Before splitting into `{WORKDIR}/continuum.ms`: non-comment `spw=` count in `{ONLINE_FLAGS}` (`grep -v '^[[:space:]]*#' <file> \| grep -ciE '\bspw[[:space:]]*=' \|\| true`) must be `0` (else hard stop for SPW remapping). After split: `ms_spectral_window_list('{WORKDIR}/continuum.ms')` has `n_spw > 0` matching kept SPW count |
| `T.done` | Verified `{DOWNSTREAM_MS}` (`continuum.ms` if split, else `{RAW_MS}`) + `{ONLINE_FLAGS}` (`flag_file_n_commands > 0`), `{CONTINUUM_SPWS}` in `{DOWNSTREAM_MS}` SPW numbering (`""` if all continuum, explicit whole-SPW IDs if mixed, never `'all'`), and `{FULL_STOKES}` (`yes`/`no`) reported |

---

## Placeholder reference

Before every `ms_import_asdm` or `ms_casa_task(task='split')` call, write a
one-line provenance check (`parameter | tool_name -> exact_returned_value | value_to_pass`)
for `asdm_path`, `vis`, `outputvis`, and `spw`.

| Placeholder | Source tool / arg | What to extract |
|---|---|---|
| `{SDM_PATH}` | `sdm_path=` arg | raw ASDM/SDM path (or single-SDM wrapper directory) |
| `{RESOLVED_SDM}` | `ms_sdm_summary` | `sdm_dir` (exact inner SDM directory passed to `ms_import_asdm`) |
| `{TELESCOPE}`, `{ARRAY_CONFIG}`, `{BAND}`, `{CORR_PRODUCTS}` | `ms_sdm_summary` | `telescope`, `array_config`, `band_inferred`, `correlation_products` (`list[list[str]]`) |
| `{FULL_STOKES}` | `ms_sdm_summary` | `'yes'` if cross-hands (`RL`/`LR` or `XY`/`YX`) appear in any inner list of `correlation_products`, else `'no'` |
| `{WORKDIR}` | `workdir=` arg | output directory for MS, scripts, and `stage_log.jsonl` |
| `{MS_NAME}` | `ms_name=` arg | optional output MS filename (default `''` -> `<asdm_stem>.ms`) |
| `{USER_SPW}`, `{SPW_MODE}` | `spw=`, `spw_mode=` args | optional whole-SPW filter; `'continuum'` (default) or `'all'` |
| `{RAW_MS}`, `{ONLINE_FLAGS}` | `run-step.sh` stdout / `Read({WORKDIR}/stage_log.jsonl)` | exact `import_asdm` output `.ms` and `.flagonline.txt` paths (remember `ms_import_asdm(execute=False)` returns `null`) |
| `{RAW_CONT_SPWS}`, `{KEEP_SPWS}` | `ms_spectral_window_list({RAW_MS})` + `ms_sdm_summary` | pre-split continuum science SPW IDs / SPW selection passed to `split` |
| `{DOWNSTREAM_MS}` | `M5` | `{WORKDIR}/continuum.ms` if split, else `{RAW_MS}` |
| `{CONTINUUM_SPWS}` | `M5` | continuum SPW selection strictly in `{DOWNSTREAM_MS}` SPW numbering: `""` if all SPWs in `{DOWNSTREAM_MS}` are continuum, explicit whole-SPW IDs/ranges if `{DOWNSTREAM_MS}` is mixed, `"none"` only on hard stop (never `'all'`) |

---

## Step 1 -- Triage raw ASDM XML (M2)

```python
ms_sdm_summary(sdm_path={SDM_PATH})
```

---

## Step 2 -- Convert ASDM to CASA MS (M3)

```python
ms_import_asdm(
    asdm_path = {RESOLVED_SDM},
    workdir   = {WORKDIR},
    ms_name   = {MS_NAME},  # omit if not supplied
    execute   = False,
)  # -> run via run-step.sh --wait 240 until status=done (rc=0)
```

Fixed parameters inside `ms_import_asdm` (not configurable): `ocorr_mode='co'`,
`savecmds=True`, `applyflags=False`, `asis='ExecBlock'`. Read exact `{RAW_MS}`
and `{ONLINE_FLAGS}` from `run-step.sh` stdout (`Import complete:` /
`Online flags saved:`) or `{WORKDIR}/stage_log.jsonl` `import_asdm` entries.

---

## Step 3 -- Verify imported MS and online flags (M4)

```python
ms_verify_import(
    ms_path          = {RAW_MS},
    online_flag_file = {ONLINE_FLAGS},
)
```

---

## Step 4 -- Inspect SPWs and split continuum MS if needed (M5)

```python
ms_spectral_window_list(ms_path={RAW_MS})
```

If `M5` requires splitting continuum SPWs (and
`grep -v '^[[:space:]]*#' {ONLINE_FLAGS} | grep -ciE '\bspw[[:space:]]*=' || true`
is `0`):

```python
ms_casa_task(
    task    = 'split',
    params  = {
        'vis':        {RAW_MS},
        'outputvis':  '{WORKDIR}/continuum.ms',
        'spw':        {KEEP_SPWS},
        'datacolumn': 'data',
        'keepflags':  True,
    },
    workdir = {WORKDIR},
    execute = False,
)  # -> run via run-step.sh --wait 240 until status=done (rc=0)

ms_spectral_window_list(ms_path='{WORKDIR}/continuum.ms')
```

---

## Next stage

Hand `{DOWNSTREAM_MS}` as `ms_path`, `{ONLINE_FLAGS}` as `online_flags`, and
`{CONTINUUM_SPWS}` (in `{DOWNSTREAM_MS}` SPW numbering) to Stage 1 (`inspect`)
and Stage 2 (`10-precal-workflow.md`).

---

## Why (background, no rules)

- **Why triage XML before `importasdm`:** reading the SDM XML takes seconds
  with zero CASA dependency; catching a wrong band, missing cross-hands, or
  corrupt SDM before converting saves 10--30 minutes and tens of GB of disk.
- **Why `applyflags=False` and `savecmds=True`:** keeping online flags in
  `.flagonline.txt` lets `ms_apply_preflag` apply every pre-calibration flag in
  one auditable pass with a clean `before_preflag` backup.
- **Why `asis='ExecBlock'`:** preserves `ASDM_EXECBLOCK.configName` (array
  configuration), which standard MS columns do not store.
- **Why check `.flagonline.txt` for `spw=` before splitting and emit
  `{CONTINUUM_SPWS}` in `{DOWNSTREAM_MS}` numbering:** CASA `split` renumbers
  surviving SPWs starting at `0`. Typical VLA online flags select by `antenna`
  / `timerange` only (safe to reuse unchanged), whereas any `spw=` token would
  target the wrong SPW after renumbering; likewise, downstream CASA tools reject
  `'all'` and pre-split out-of-range SPW IDs.
