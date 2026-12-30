# Stage 0 Check: `import` (`00b-import.md` Import algorithm and Thresholds)

Read this file only when starting from `sdm_path=<asdm_dir>`. Use the handoff's
`ms_path` as `{ms}`, `online_flags` as `online_flags`, and `continuum_spws` (in
`{ms}`'s SPW numbering: `""` if all SPWs in `{ms}` are continuum, explicit
whole-SPW IDs if mixed, never `'all'`) downstream. When `import-stage` split
`continuum.ms`, do **not** re-forward pre-split user `spw:` to Stages 2--6
(those pre-split IDs no longer match renumbered `continuum.ms`).
If `import-stage` hit a terminal hard stop (`T.triage` empty SDM, `T.import`
zero online flags, `T.split` zero continuum science SPWs, or `T.split` `spw=`
tokens in `.flagonline.txt` blocking SPW-renumbered `split`), emit
`decision="stop_ask_user"` rather than retrying.

| Check | Tool, field | Pass | On fail |
|---|---|---|---|
| Handoff complete (`T.done`) | handoff `status:`, `ms_path:`, `online_flags:`, `continuum_spws:`, `full_stokes:` | `status: completed`, `ms_path` and `online_flags` non-empty, `continuum_spws` is `""` or whole-SPW CASA syntax (never `'all'` or pre-split IDs) | terminal hard stop (`status: stopped`) -> stop; missing/malformed handoff -> retry |
| MS valid on disk (`T.import`) | `ms_workflow_status(<handoff ms_path>, workdir)` `ms_valid` | true | retry |
| Spectral windows populated (`T.split`) | `ms_spectral_window_list(<handoff ms_path>)` `n_spw`, per-SPW `total_bw_hz` / `channel_width_hz` | `n_spw > 0` matching requested SPW scope | retry |
