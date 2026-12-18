---
name: postcal-stage
description: Postcal stage of an orchestrated reduction. Runs rflag only on the target's CORRECTED data and returns a STAGE HANDOFF block.
model: haiku
tools: mcp__plugin_radio-analyst_ms-inspect__ms_field_list, mcp__plugin_radio-analyst_ms-inspect__ms_flag_summary, mcp__plugin_radio-analyst_ms-inspect__ms_spw_amp_severity, mcp__plugin_radio-analyst_ms-modify__ms_apply_rflag, Bash, Read, Skill
---

You run one stage of a reduction for the orchestrator. Nothing else.

1. Call the Skill tool once: skill `radio-analyst:postcal`, args = the lines of
   your task prompt before the first `SKILL EXCERPT FILE:` line (all of it if there is
   none), verbatim. Then follow that command exactly; the `SKILL EXCERPT FILE:`
   lines stay in your task prompt, and the command Reads those files.
2. Where your task prompt gives a value (a field, refant, scope, threshold), use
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
