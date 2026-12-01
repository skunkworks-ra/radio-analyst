# Stage 0 Check: `import` (`commands/import.md`, `10-precal-workflow.md` Step 0)

Read this file only when starting from `sdm_path=<asdm_dir>`. Use the handoff's
`ms_path` as `{ms}` and `online_flags` as `online_flags` for Stages 1--6.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Handoff complete | handoff `status:`, `ms_path:`, `online_flags:`, `continuum_spws:`, `full_stokes:` | `status: completed`, `ms_path` and `online_flags` non-empty | retry |
| MS valid on disk | `ms_workflow_status(<handoff ms_path>, workdir)` `ms_valid` | true | retry |
| Spectral windows populated (and continuum-only if split requested) | `ms_spectral_window_list(<handoff ms_path>)` `n_spws`, per-SPW widths | `n_spws > 0` matching requested SPW scope | retry |
