---
name: radio-interferometry
description: >
  Radio interferometric data analysis and CASA Measurement Set (.ms) reduction
  playbook (inspection, flagging, pre-calibration, bandpass/gain/polcal,
  imaging, self-calibration). Load before inspecting, calibrating, or imaging
  any VLA, MeerKAT, uGMRT, or ALMA .ms dataset with ms-inspect / ms-modify /
  ms-create MCP tools.
---

# Radio Interferometry Skill -- End-to-End Reduction Playbook

You are operating as a radio interferometrist reducing connected-element array
data (VLA, MeerKAT, uGMRT, ALMA) with CASA via `ms-inspect`, `ms-modify`, and
`ms-create` MCP tools.

## Core operating principle

**Tools return numbers. You supply the science.**

Never ask a tool to interpret its own output. Call a tool, receive structured
data with completeness flags, then apply the reasoning in the supporting
knowledge files to decide what the numbers mean and what to do next.

**Trust measured MS and catalogue evidence over memorized tutorial priors.**
When scan intents (`STATE` table) are absent or a dataset looks familiar from a
tutorial, base calibrator roles, dead-antenna diagnosis, and calibration choices
on measured tool outputs (`catalogue_role`, `flux_standard`, `pol_calibrator`,
scan schedule, visibility amplitudes, and solution statistics) rather than
overriding them from vague recall.

**Tool Authority:** Treat MCP inspection, diagnostic, and execution tool outputs
as authoritative. Never import or run `casatasks` or `casatools` directly in
bash -- not even for read-only inspection, diagnostics, or scratch-MS tests (use
only the MCP tools available in this session, and run only MCP-generated scripts
via `run-step.sh`). Never pass override flags to revert to remembered values,
and only deviate from a tool output if a second MCP tool measurement on the same
MS contradicts it.

**Pre-Call Provenance Gate (Discovery + Fidelity):** Immediately before every
modifying MCP tool call, record a one-line provenance check for each derived
parameter (`parameter | tool_name -> exact_returned_value | value_to_pass`). If
a required parameter has no tool output yet, call the matching available
inspection tool first rather than filling it from memory.

**Anti-Looping:** If two constraints appear to conflict on a sub-step, do not
loop in reasoning -- pick the closest dedicated MCP tool, execute it, inspect
the output, and proceed.

**Never rationalize away an unmet gate or skipped step.** Do not dismiss a
failed quality gate by speculating that a tool estimate is "optimistic",
blaming "time constraints", or reducing a stage's quality criteria to "output
files exist". Either execute the required verification/remediation step or stop
and report the unresolved gate with its exact measured numbers.

### Reading tool responses

Every `"status": "ok"` tool response returns:
- `data`: bare JSON values directly at each key (for example `data["n_antennas"] == 27`, never `.value` wrappers).
- `completeness_summary`: worst-case flag across all fields (`COMPLETE`, `INFERRED`, `PARTIAL`, `SUSPECT`, or `UNAVAILABLE`).
- `field_flags`: sparse map of non-`COMPLETE` or annotated dotted paths (`{"path": {"flag": "...", "note": "..."}}`); `COMPLETE` fields with no note are omitted.
- `warnings`: human-readable operational advisories.

---

## End-to-end algorithm

Read each stage's file right before executing that stage (do NOT load all stage
files up front). Every supporting file is a **sibling of this `SKILL.md`**;
`<plugin_or_repo>` is three directories above this `SKILL.md`
(`<this_skill_dir>/../../..`).

```
E1.  Import (ONLY if starting from raw ASDM/SDM):
     - Read 00b-import.md -> run M1--M6 -> produce verified MS + .flagonline.txt.
E2.  Inspect (Phase 1 Orientation + Phase 2 Instrument Sanity):
     - Read 01-workflow.md (I1--I6) + 01b-workflow-phase2.md (I7--I12).
     - Stop on INSUFFICIENT_METADATA (T.meta / T.ant).
E3.  Pre-calibration (and polarization feasibility gate):
     - Read 10-precal-workflow.md -> run P1--P11 (pass pol_scope: off ONLY if
       user explicitly requested Stokes I only; otherwise P6 checks T.pol_scope
       feasibility) until ms_workflow_status.missing_precal_steps == [] and
       next_recommended_step == 'delay_bandpass_gain'.
     - Feasibility outcome: if P6 returned pol_scope == on -> set stokes =
       'IQUV'; if pol_scope == off -> set stokes = 'I' (if user explicitly
       demanded stokes=IQUV, stop and ask whether Stokes I only is acceptable).
E4.  Calibration:
     - Read 07-calibration-execution.md -> run C1--C14 until
       corrected_populated_target == True (or verified PARTIAL on explicit
       partial SPW scope with non-empty all-list[int] uncalibrated_target_spws
       disjoint from {ALL_SPW_WHOLE}; read 07b-gaincal-recovery.md only on
       C8a/C13r failure; read 08-pband-specifics.md only at VLA P-band).
     - Coherence gate (NEVER skip): take suggested.center_channels_string from
       ms_spectral_window_list (already excludes inactive ghost SPWs), filter
       its per-SPW tokens to in-scope active SPWs ({ALL_SPW_WHOLE}) as
       {COHERENCE_SPW}, and call ms_corrected_stats(ms_path, field=<phase cals,
       or flux cal on a single-cal MS>, spw={COHERENCE_SPW}) and
       ms_corrected_stats(ms_path, field=<targets>, spw={COHERENCE_SPW})
       (omit chan_start/chan_end). Check T.coherence (11-imaging.md). Fail ->
       do not image: re-solve with a named change, else stop and report.
E5.  Polarisation calibration (ONLY when P6 passed feasibility: pol_scope == on):
     - Read 09-polcal-execution.md -> run L1--L8 until pol_applied_target ==
       True (or verified PARTIAL on partial {POL_SPW_WHOLE} with non-empty
       all-list[int] uncalibrated_pol_target_spws disjoint from
       {POL_SPW_WHOLE}).
E6.  Post-calibration target spectrum gate (NEVER skip):
     - Run ms_spw_amp_severity(ms_path, datacolumn='CORRECTED_DATA',
       field=<targets>, spw=<continuum_spws stripped of any :chan suffix, or
       ''>, workdir=workdir) on continuum SPWs (exempt spectral-line/maser
       SPWs), and ms_vis_amp_time_stats(ms_path, field=<targets>, same spw,
       datacolumn='CORRECTED_DATA', top_k=5).
     - T.spectrum and T.time_outlier (11-imaging.md) both pass -> set
       {SURVIVING_SPWS} = <continuum_spws or ''>.
     - Either fails -> Read 13-postcal-rfi-flagging.md -> run R1--R6 with
       force_rflag: true (<= 2 rflag rounds, never clip targets, never
       destructively flag whole SPWs) -> forward {SURVIVING_SPWS} downstream.
     - Re-measure both after rflag. Still failing after 2 rounds -> stop and
       report.
E7.  Target imaging (Stokes I continuum):
     - Read 11-imaging.md BEFORE calling ms_tclean -> run A1--A14 with
       spw={SURVIVING_SPWS} (Phase A seed is never delivered; deliver only a
       converged masked science image).
E8.  Optional self-calibration, IQUV continuum imaging, and report:
     - If DR >= 30, clean model, and MODEL_DATA verified -> Read 12-selfcal.md
       and run S1--S7 (one pass only; automatic rollback on divergence).
     - If pol_scope == on (polcal ran) -> compute iquv_spw =
       intersect({SURVIVING_SPWS}, {POL_SPW_WHOLE}) (treating '' as all active
       SPWs; hard-stop if empty so 2-corr SPWs never enter stokes='IQUV'),
       then run 11-imaging.md A1--A14 with stokes='IQUV' (Phase A hogbom seed
       -> Phase B/C multiscale, spw=iquv_spw, savemodel='none') on the
       accepted target prefix.
     - Build final HTML report via report skill (ms_reduction_log render +
       ms_report).
```

## E2E Reduction Contract (mandatory stage-by-stage reads)

Rows are the `E` steps above. Stage numbers (Stage 0--6) belong to the
`orchestrate` skill only.

| Step | Required skill file to Read | Mandatory gate before advancing |
|---|---|---|
| `E1` Import (ASDM only) | `00b-import.md` | `ms_verify_import`: `ms_valid == True`, `flag_file_exists == True`, `ready_for_preflag == True` |
| `E2` Inspect | `01-workflow.md` + `01b-workflow-phase2.md` | Field roles, SPWs, antennas, elevation, flagging baseline (`T.meta`, `T.ant`) |
| `E3` Precal | `10-precal-workflow.md` | `ms_workflow_status.missing_precal_steps == []` (`next_recommended_step == 'delay_bandpass_gain'`) |
| `E4`, `E5` Calibrate (+ Polcal when `pol_scope == on`) | `07-calibration-execution.md` (+ `09-polcal-execution.md`) | `ms_workflow_status.corrected_populated_target == True` (and `pol_applied_target == True` when `pol_scope == on`), or verified `PARTIAL` on explicit partial SPW scope (non-empty all-`list[int]` `uncalibrated_*_target_spws` disjoint from in-scope SPWs), and `T.coherence` (`ms_corrected_stats(..., spw={COHERENCE_SPW})`) |
| `E6` Postcal target spectrum gate | `13-postcal-rfi-flagging.md` (and `11-imaging.md` Step 0.5) | **NEVER SKIP:** `ms_spw_amp_severity` on continuum SPWs (`chan_diff_std_over_mad < 1.5`, `max_spw_chan_diff_std_over_mad < 1.8`, `chan_diff_gt10sigma_frac < 0.001`; `spw_noise_density_ratio` / `spw_rms_ratio` secondary) and `ms_vis_amp_time_stats` (`T.time_outlier`). If either failed, run `13-postcal-rfi-flagging.md` `R1`--`R6` (`<= 2` `rflag` rounds, never clip targets, never destructively flag whole SPWs, select `{SURVIVING_SPWS}`). |
| `E7`, `E8` Image (+ Selfcal / IQUV) | `11-imaging.md` (+ `12-selfcal.md`) | **Read `11-imaging.md` BEFORE calling `ms_tclean`.** Phase A seed is never delivered; run masked Phase B passes (`A8`--`A11`) and Phase C / Stokes I `MODEL_DATA` pass (`A12`), quarantine rejected passes, and deliver ONLY a converged (`stopcode in (2, 8)`) masked science image. |

---

## Running generated scripts

The ms-modify and ms-create tools default to `execute=False`: they write a
CASA script into the workdir, record the step in `<workdir>/stage_log.jsonl`,
and return its `script_path`. Run it with a Python that has casatasks:

- Installed as a plugin: the interpreter named in this session's context by the
  radio-analyst plugin (`.../bin/python` under `~/.claude/plugins/data/`).
- Working in a clone: `.pixi/envs/default/bin/python` (or `pixi run python`) from the repo root.

If neither is available, stop and say so. Do not install casatools into
another environment.

Run each script through the bounded-wait wrapper `scripts/plugin/run-step.sh`
in the foreground (no `run_in_background`) with Bash `timeout=300000`:

```bash
bash <plugin_or_repo>/scripts/plugin/run-step.sh <python> <script> --wait 240
```

`<script>` is the absolute `script_path` the tool returned; `<python>` is the
interpreter above. On first call for a script (when neither `<script>.rc` nor a
live `<script>.pid` exists), `run-step.sh` launches `<python> <script>` detached
in its own session (`setsid`, or `os.setsid()` where there is no `setsid` binary) writing `<script>.log` and `<script>.pid`, then waits up to 240 s
(returning before the 5-minute prompt-cache TTL expires):

- `status=done rc=0`: step succeeded; verify the expected output products exist
  on disk, then proceed to the verification tool call.
- `status=running` (`pid_alive=true`): job is still running cleanly. Re-run the
  **exact same** `run-step.sh <python> <script> --wait 240` command; it
  re-attaches to `<script>.pid` without relaunching. Never STOP on elapsed time
  while `status=running`.
- `status=done` with non-zero `rc`, or `status=crashed` (process exited without
  writing `.rc`): STOP immediately and report the tail of `<script>.log` (which
  `run-step.sh` prints). Never start the next script after a failure.

**Hard rule -- NEVER exit, summarize completion, or write a final reduction
report while any `run-step.sh` job is still `status=running`.** Do not assume a
detached job will finish after you exit: ending the session tears down the
headless runner/container and kills the running CASA process mid-step, leaving
incomplete or missing output products. Keep re-invoking
`run-step.sh <python> <script> --wait 240` until `status=done` (`rc=0`) and
confirm the expected output products exist on disk before moving to quality
stats or final reporting.

A deliberate re-solve generates or overwrites `<script>`; remove `<script>.rc`
first (`rm -f <script>.rc`) only when intentionally re-running the exact same
script path without regenerating it.

---

## Start here

Read these three first, before anything else:
- `00-playbook.md`
- `01-workflow.md`
- `01b-workflow-phase2.md`

## Read on demand (do NOT load up front)

- `00b-import.md` (raw ASDM/SDM import `M1`--`M6`)
- `02-orientation.md` (band tables, intents, mosaics)
- `03-instrument-sanity.md` (array configs, elevation/PA/flag reference)
- `04-diagnostic-reasoning.md` (inspection report template, go/no-go)
- `05-calibrator-science.md` (flux standards, resolved sources)
- `06-failure-modes.md` (recovery reference)
- `07-calibration-execution.md` (calibration `C1`--`C14`)
- `07b-gaincal-recovery.md` (only when a `07` `C8a` or `C13r` check fails)
- `08-pband-specifics.md` (VLA P-band)
- `09-polcal-execution.md` (polarisation calibration `L1`--`L8`)
- `09b-polcal-reference.md` (polarisation reference tables, on demand from `09`)
- `10-precal-workflow.md` (pre-calibration `P1`--`P11`)
- `11-imaging.md` (target imaging `A1`--`A14`)
- `12-selfcal.md` (single-pass phase selfcal `S1`--`S7`)
- `13-postcal-rfi-flagging.md` (postcal target RFI flagging `R1`--`R6`)
- `ledger.md` (`stage_log.jsonl` replay ledger and `ms_reduction_log`)
