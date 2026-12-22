---
name: report
description: >
  Build the reduction report for the user: a short text summary in chat and an
  HTML report (report.html) in the workdir with the steps, decisions, caveats,
  replay script, plots and image. Invoke at the end of a reduction, or when the
  user asks for a report or wants to choose which steps to keep.
allowed-tools: mcp__plugin_radio-analyst_ms-create__ms_report,
               mcp__plugin_radio-analyst_ms-create__ms_reduction_log,
               mcp__plugin_radio-analyst_ms-inspect__ms_image_stats,
               Read
---

# Report: what was done, what it shows, what to keep

`ms_report` lays out what the workdir already holds. **Prerequisite:** NEVER
call `ms_report` while any `run-step.sh` job is still `status=running` -- wait
until `status=done` (`rc=0`) and verify the expected output products exist on
disk first. You write the three parts
only you can: the summary, the decisions, the caveats. Every number in them
comes from a tool output or a ledger entry, with the step it came from. Do not
measure anything new for the report.

## Steps

1. `ms_reduction_log(action='render', workdir=<workdir>)`, so the report carries
   the current replay script.
2. Write the three sections so a reviewer can scan them and find each choice
   in the code. One item per line, no paragraphs:
   - `## <stage>` lines as subheadings: import (if SDM), inspect, precal, calibrate, polcal (if IQUV), postcal (if run), image, selfcal (if run).
   - `- ` lines as items, one fact or one decision each.
   - Every parameter as `` `name = value` ``, e.g. `` `refant = eaNN` ``,
     `` `pblimit = -0.1` ``.
   - Every decision ends with its ledger step and its source:
     `[step 6, model choice]` when you chose the value, `[step 6, skill 10]`
     when a skill rule set it. The report links the tag to that step's row,
     where the parameters that differ from the tool default are highlighted
     with their script line.

   What goes in each section:
   - `summary`: the data, what was done stage by stage, the final image numbers
     (`residual_rms_jy` with its `rms_region`, peak, `residual_dynamic_range`,
     beam) from `ms_image_stats`.
   - `decisions`: each choice that changed the result (refant, flagging,
     solints, imaging parameters, selfcal yes or no) and the numbers it rests on.
   - `caveats`: what the result does not support, every check skipped and why,
     every step done off the tools.
3. `ms_report(workdir, summary, decisions, caveats, image_path=<final image>.image.pbcor)`.
4. Give the user the report path and the same three sections, shortened, in chat.

## Keeping or dropping steps

Each step in the report has a keep box. Unticking boxes builds a line like
`ms_reduction_log(action='render', keep_steps=[1, 2, 4])`. When the user gives
you that line, run it, then rebuild the report with `ms_report`. Warn them which
later steps use the products of a dropped step: those will fail on replay.

## Rebuilding

`ms_report` overwrites `report.html`. Call it again whenever the ledger changes.
