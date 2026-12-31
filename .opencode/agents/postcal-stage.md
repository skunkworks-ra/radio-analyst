---
description: "Postcal stage of an orchestrated reduction. Runs rflag only on the target's CORRECTED data and returns a STAGE HANDOFF block."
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
  ms-inspect_ms_field_list: true
  ms-inspect_ms_flag_summary: true
  ms-inspect_ms_spw_amp_severity: true
  ms-modify_ms_apply_rflag: true
permission:
  edit: deny
  webfetch: deny
  bash: allow
  "ms-inspect_*": deny
  "ms-modify_*": deny
  "ms-create_*": deny
  ms-inspect_ms_field_list: allow
  ms-inspect_ms_flag_summary: allow
  ms-inspect_ms_spw_amp_severity: allow
  ms-modify_ms_apply_rflag: allow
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
STAGE HANDOFF: postcal
status: <completed | stopped>
stopped_at: <command step number and the tool call that stopped it, or none>
scripts: <each script_path you ran, with its .rc value>
products: <each caltable, MS or image the stage wrote>
values: <each number the command's report asks for, as `name = value (tool, field)`>
warnings: <tool warnings, verbatim>
debug_used: <the debug_params you passed, or none>
surviving_spws: <whole-SPW ID/range CASA syntax for surviving continuum SPWs (e.g. 2,3,4,5 or 0~15, no : or *); "" ONLY when input spw was "" and every SPW survived; "none" ONLY on hard stop when no clean surviving continuum SPWs remain; never auto-drop spectral-line/maser SPWs and NEVER write the word all>
```

The stage command:

@.claude/commands/postcal.md
