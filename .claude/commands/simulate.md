---
description: Simulate a CASA Measurement Set from a natural-language observation description.
allowed-tools: Bash,
               Read,
               Write,
               Edit,
               mcp__plugin_radio-analyst_ms-inspect__ms_observation_info,
               mcp__plugin_radio-analyst_ms-inspect__ms_field_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_correlator_config,
               mcp__plugin_radio-analyst_ms-inspect__ms_scan_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_scan_intent_summary,
               mcp__plugin_radio-analyst_ms-inspect__ms_antenna_list,
               mcp__plugin_radio-analyst_ms-inspect__ms_baseline_lengths
---

Simulate a CASA Measurement Set for: $ARGUMENTS

Load the `ms-simulator` skill (`radio-analyst:ms-simulator` when installed as a plugin) and execute `SIM1`--`SIM8` in order:

1. `SIM1`--`SIM2`: Parse parameters, fill defaults (`01-conversation-protocol.md`), check estimated size (`> 1 GB` warning), present the parameter summary, and wait for confirmation (unless the user asked to run immediately).
2. `SIM3`--`SIM7`: Resolve array/feed config (`02-antenna-configs.md`), sky model & prediction (`03-spectral-source.md`), noise & corruptions (`04-corruption-noise.md`), and generate the self-contained CASA `casatools.simulator` script (`05-execution.md`).
3. `SIM8`: Execute the script, validate the output MS with `ms-inspect` tools, and report path, size, structure, and validation status.
