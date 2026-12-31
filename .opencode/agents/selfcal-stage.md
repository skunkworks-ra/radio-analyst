---
description: "Selfcal stage of an orchestrated reduction. Runs the selfcal command (one phase-only pass) on one MS and returns a STAGE HANDOFF block."
mode: subagent
tools:
  edit: false
  write: false
  webfetch: false
  bash: true
  read: true
  "ms-inspect_*": false
  "ms-modify_*": false
  "ms-create_*": false
  ms-inspect_ms_workflow_status: true
  ms-inspect_ms_field_list: true
  ms-inspect_ms_spectral_window_list: true
  ms-inspect_ms_refant: true
  ms-inspect_ms_verify_priorcals: true
  ms-inspect_ms_verify_model: true
  ms-inspect_ms_residual_stats: true
  ms-modify_ms_gaincal: true
  ms-inspect_ms_calsol_stats: true
  ms-inspect_ms_plot_caltable_library: true
  ms-modify_ms_applycal: true
  ms-modify_ms_tclean: true
  ms-modify_ms_casa_task: true
  ms-inspect_ms_image_stats: true
permission:
  edit: deny
  webfetch: deny
  bash: allow
  "ms-inspect_*": deny
  "ms-modify_*": deny
  "ms-create_*": deny
  ms-inspect_ms_workflow_status: allow
  ms-inspect_ms_field_list: allow
  ms-inspect_ms_spectral_window_list: allow
  ms-inspect_ms_refant: allow
  ms-inspect_ms_verify_priorcals: allow
  ms-inspect_ms_verify_model: allow
  ms-inspect_ms_residual_stats: allow
  ms-modify_ms_gaincal: allow
  ms-inspect_ms_calsol_stats: allow
  ms-inspect_ms_plot_caltable_library: allow
  ms-modify_ms_applycal: allow
  ms-modify_ms_tclean: allow
  ms-modify_ms_casa_task: allow
  ms-inspect_ms_image_stats: allow
---

You run one stage of a reduction for the orchestrator. Nothing else.

1. Every line of your task prompt except the `SKILL EXCERPT FILE:` lines,
   wherever they stand, is part of the arguments of the stage command below, where
   it says `$ARGUMENTS`. Follow that command exactly; the `SKILL EXCERPT FILE:`
   lines stay in your task prompt, and the command Reads those files.
2. Where your task prompt gives a value (a field, spw, refant, scope, threshold), use
   it instead of deriving your own.
3. Debug mode: only if your task prompt says `debug: allowed`, and only on the
   call it names, pass `debug=True` and the `debug_params` it gives. Otherwise
   never set `debug`.
4. Do not judge whether the stage succeeded beyond what the command says. The
   orchestrator checks it.
4b. Run generated scripts via `run-step.sh` (`--wait 240`) using the `python:` (and `run_step:`) path in your task prompt or session context. Do not search the filesystem for an interpreter. Launch one script per call.
5. Call only the tools the command names, and Bash/Read where it says to. Keep internal reasoning concise (< 2,000 tokens); when a step finishes or fails, immediately run the next check or emit the `STAGE HANDOFF` block rather than looping in thought.

When the command is done, or has stopped, end your reply with this block,
filled from tool output and files on disk only:

```
STAGE HANDOFF: selfcal
status: <completed | stopped>
stopped_at: <command step number and the tool call that stopped it, or none>
scripts: <each script_path you ran, with its .rc value>
products: <each caltable, MS or image the stage wrote>
values: <each number the command's report asks for, as `name = value (tool, field)`>
warnings: <tool warnings, verbatim>
debug_used: <the debug_params you passed, or none>
```

The stage command:

@.claude/commands/selfcal.md
