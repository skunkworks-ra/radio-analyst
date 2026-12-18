"""
util/stage_bundles.py -- Build-time stage skill bundle generator.

Generates static, single-file stage excerpts under
`.claude/skills/radio-interferometry/bundles/{precal,calibrate,polcal,image,image_iquv,postcal,selfcal}.md`
so neither the orchestrator nor standalone stage commands slice skill markdown
at runtime with `awk` or load ungranted tool cues into stage prompts.

Run via:
    pixi run gen-stage-bundles
    python -m ms_inspect.util.stage_bundles [--check]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

BUNDLE_NAMES: tuple[str, ...] = (
    "import",
    "precal",
    "calibrate",
    "polcal",
    "image",
    "image_iquv",
    "postcal",
    "selfcal",
)

BUNDLE_COMMAND_MAP: dict[str, str] = {
    "import": "import",
    "precal": "precal",
    "calibrate": "calibrate",
    "polcal": "polcal",
    "image": "image",
    "image_iquv": "image",
    "postcal": "postcal",
    "selfcal": "selfcal",
}

_COMMON_SKILL_HEADINGS: tuple[str, ...] = (
    "## Core operating principle",
    "## Running generated scripts",
)

_SECTION_SPECS: dict[str, tuple[str, tuple[str, ...]]] = {
    "precal": (
        "10-precal-workflow.md",
        (
            "## Precal algorithm",
            "## Thresholds",
            "## Placeholder reference",
            "## Step 1 ",
            "## Step 2 ",
            "## Step 3 ",
            "## Step 4 ",
            "## Step 5 ",
            "## Step 6 ",
            "## Step 7 ",
        ),
    ),
    "calibrate": (
        "07-calibration-execution.md",
        (
            "## Calibrate algorithm",
            "## Thresholds",
            "## Placeholder reference",
            "## Step 1 ",
            "## Step 2 ",
            "## Step 3 ",
            "## Step 4 ",
            "## Step 4b ",
            "## Step 5 ",
            "## Step 6 ",
            "## Step 7 ",
        ),
    ),
    "polcal": (
        "09-polcal-execution.md",
        (
            "## Purpose",
            "## Reading the conditions",
            "## Tool API reference",
            "## Step 2 ",
            "## Step 3 ",
            "## Step 4 ",
            "## Step 5 ",
            "## Calibration table naming convention",
            "## Placeholder reference",
            "## Decision summary",
        ),
    ),
    "image": (
        "11-imaging.md",
        (
            "## Imaging algorithm",
            "## Thresholds",
            "## Placeholder reference",
            "## Step 0 ",
            "## Step 0.5 ",
            "## Step 1 ",
            "## Step 2 ",
            "## Step 3 ",
            "## Step 4 ",
            "## Step 5 ",
            "## Step 6 ",
            "## Step 7 ",
            "## Step 8 ",
            "## Step 9 ",
        ),
    ),
    "image_iquv": (
        "11-imaging.md",
        (
            "## Placeholder reference",
            "## Step 0 ",
            "## Step 3 ",
            "## Step 4 ",
            "## Step 5 ",
            "## Step 6 ",
            "## Step 7 ",
            "## Polarization frequency cubes",
        ),
    ),
    "selfcal": (
        "12-selfcal.md",
        (
            "## Prerequisites",
            "## Step 0 ",
            "## Step 1 ",
            "## Step 2 ",
            "## Step 3 ",
            "## Step 4 ",
            "## Step 5 ",
        ),
    ),
}

_POLCAL_MODEL_NOTE = """\
## Step 1 -- Verify the polarisation calibrator model

Precal sets the polarisation angle calibrator model (`ms_setjy_polcal`,
`usescratch=True`) up front before the initial bandpass. Confirm it here with
`ms_verify_model(ms_path=calibrators.ms, field=<all cals>, polcal_fields=<angle cal>)`
before solving cross-hand delay; run `ms_setjy_polcal` in polcal only when
precal ran without polarisation in scope (and then redo calibration)."""

_IMPORT_BODY = """\
## Stage 0 -- Raw ASDM/SDM ingestion & continuum SPW selection

1. Run `ms_sdm_summary(sdm_path)` first (pure XML, no CASA): verify telescope,
   configuration, band, full-Stokes correlation products, continuum vs
   spectral-line SPW classification, calibrator sources/intents, and scan
   balance before starting a multi-GB conversion.
2. Generate `import_asdm.py` with `ms_import_asdm(asdm_path=sdm_path,
   workdir=workdir, execute=False)` (fixed `ocorr_mode='co'`, `savecmds=True`,
   `applyflags=False`, `asis='ExecBlock'`), then run it via `run-step.sh`
   (`--wait 240`), re-running on `status=running` until `status=done` (`rc=0`).
3. Verify the converted MS and `.flagonline.txt` with
   `ms_verify_import(ms_path, online_flag_file)`: `ms_valid`,
   `flag_file_exists`, and `ready_for_preflag` must all be True (STOP if not).
4. Inspect `ms_spectral_window_list(ms_path)`. When mixed spectral-line +
   continuum SPWs or dummy/setup SPWs (e.g. 2-corr `[RR,LL]` pointing scans
   alongside 4-corr science SPWs) exist and the reduction goal is continuum
   science, split out the continuum science SPWs into `<workdir>/continuum.ms`
   with `ms_casa_task(task='split', params={'vis': ms_path, 'outputvis':
   '<workdir>/continuum.ms', 'spw': '<continuum_spw_ids>', 'datacolumn': 'data',
   'keepflags': True}, workdir=workdir, execute=False)` -> run via `run-step.sh`.
   Check `.flagonline.txt` with Read to confirm online flags have no `spw=`
   tokens before reusing it on the SPW-renumbered `continuum.ms`."""

_POSTCAL_BODY = """\
## Post-calibration continuum target rflag (`CORRECTED_DATA` only, `<= 2` rounds, no clip)

- **Scope strictly to continuum SPWs (`specmode='mfs'`) on science target fields:**
  scope to verified target field names (`field=<target fields>`, from
  `ms_field_list`) and **continuum SPWs only**. Explicitly **exempt
  spectral-line / maser SPWs and rest-frequency line windows** from automatic
  `freqdev` `rflag` and `surviving_spws` dropping (genuine astronomical line
  derivatives trigger `chan_diff_*`). Never run an amplitude clip on target
  fields (no a-priori sky model in `MODEL_DATA`), and never run destructive
  whole-SPW flagging in `postcal`.
- **Measure before flagging:** run BOTH `ms_flag_summary(ms_path,
  field=<target fields>)` AND `ms_spw_amp_severity(ms_path,
  datacolumn='CORRECTED_DATA', field=<target fields>, workdir=workdir)` BEFORE
  flagging.
- **Hard cap of `<= 2` `rflag` rounds:** run round 1 via
  `ms_apply_rflag(ms_path, workdir, field=<target fields>,
  spw=<continuum_spws>, datacolumn='corrected', execute=False)` (pass `spw=""`
  when all SPWs are continuum, or the explicit continuum SPW list when
  spectral-line / maser SPWs are present; default `5.0 / 5.0` thresholds, or
  retry-specified thresholds) -> run via `run-step.sh`, then re-run
  `ms_spw_amp_severity`. Run at most ONE stricter round 2 (`spw=<continuum_spws>`,
  `timedevscale=4.0, freqdevscale=4.0`) only if cleanable RFI outliers remain on
  candidate continuum SPWs. Never spin 3+ rounds on persistently RFI-saturated
  or atmospheric-absorption-dominated SPWs.
- **Per-SPW triage & surviving SPW verification (continuum SPWs only):**
  inspect `per_spw` from `ms_spw_amp_severity` (`centre_freq_ghz`,
  `unflagged_fraction`, `chan_diff_std_over_mad`, `chan_diff_gt10sigma_frac`,
  `chan_diff_noise_density`, `chan_diff_rms`). Identify persistently
  RFI-saturated, atmospheric-absorption-dominated, or >95%-flagged continuum
  SPWs (never auto-drop spectral-line / maser SPWs), build `<surviving_spws>`
  in valid CASA SPW syntax (e.g. `2,3,4,5`, `0~15`, or `""` when all SPWs are
  clean -- NEVER the word `all`, which `parse_spw_selection` and CASA
  `MSSelection` reject), and verify them with `ms_spw_amp_severity(ms_path,
  datacolumn='CORRECTED_DATA', field=<target fields>, spw=<surviving_spws>,
  workdir=workdir)`.
- **noise-scale-invariant continuum spectrum cleanliness gate:** adjacent-channel
  complex difference stats cancel smooth continuum sky emission on all
  baselines. Gate continuum cleanliness strictly on the noise-scale-invariant
  within-SPW Gaussianity metrics: `chan_diff_std_over_mad < 1.5`,
  `max_spw_chan_diff_std_over_mad < 1.8`, and `chan_diff_gt10sigma_frac < 0.001`.
  Treat bandwidth-normalized `spw_noise_density_ratio` (from
  `chan_diff_noise_density = chan_diff_rms * sqrt(chan_width_hz)`) /
  `spw_rms_ratio` strictly as a secondary smoothness diagnostic (discontinuous
  single-SPW jump vs smooth `T_sys(nu)` / atmospheric / sky-temperature
  gradient), not a hard gate.
- Report before/after flag fractions, before/after `ms_spw_amp_severity`
  spectrum metrics (full-band and on `spw=<surviving_spws>`), thresholds /
  rounds used (`<= 2`), flag version name, and an explicit `surviving_spws:`
  line in `STAGE HANDOFF: postcal`."""

_TOOL_REG_RE = re.compile(r'@mcp\.tool\(\s*name="(ms_\w+)"')
_PLUGIN_GRANT_RE = re.compile(r"^mcp__plugin_[\w-]+?_ms-\w+__(ms_\w+)$")
_MS_TOKEN_RE = re.compile(r"\b(ms_[a-z0-9_]+)\b")


def default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _normalize_typography(text: str) -> str:
    return text.replace("\u2014", "--").replace("\u2013", "-")


def _split_h2_sections(markdown_text: str) -> list[tuple[str, str]]:
    """Return `(heading_line, section_text)` pairs for every top-level `## ` block."""
    sections: list[tuple[str, str]] = []
    current_heading: str | None = None
    buf: list[str] = []
    in_fence = False

    for line in markdown_text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("```"):
            in_fence = not in_fence
        if not in_fence and line.startswith("## "):
            if current_heading is not None:
                sections.append((current_heading, _trim_section(buf)))
            current_heading = line
            buf = [line]
        elif current_heading is not None:
            buf.append(line)

    if current_heading is not None:
        sections.append((current_heading, _trim_section(buf)))
    return sections


def _trim_section(lines: list[str]) -> str:
    out = list(lines)
    while out and not out[-1].strip():
        out.pop()
    if out and out[-1].strip() == "---":
        out.pop()
        while out and not out[-1].strip():
            out.pop()
    return "\n".join(out)


def _heading_key(heading: str) -> str:
    norm = _normalize_typography(heading)
    norm = re.sub(r"\s+--\s+", " ", norm)
    norm = re.sub(r"\s+", " ", norm)
    return norm


def slice_sections(markdown_text: str, prefixes: tuple[str, ...]) -> str:
    """Extract `## ` sections matching `prefixes` in source order; raise if any prefix is missing."""
    sections = _split_h2_sections(markdown_text)
    norm_prefixes = [_heading_key(p) for p in prefixes]
    matched_prefixes: set[int] = set()
    kept: list[str] = []

    for heading, body in sections:
        hkey = _heading_key(heading)
        for idx, pkey in enumerate(norm_prefixes):
            if hkey.startswith(pkey) or _normalize_typography(heading).startswith(
                _normalize_typography(prefixes[idx])
            ):
                matched_prefixes.add(idx)
                kept.append(body)
                break

    missing = [prefixes[i] for i in range(len(prefixes)) if i not in matched_prefixes]
    if missing:
        raise ValueError(f"Missing expected section headings: {missing}")
    return "\n\n---\n\n".join(kept)


def build_stage_bundles(repo_root: Path | None = None) -> dict[str, str]:
    """Build all static stage skill bundles as `{bundle_name: markdown_content}`."""
    root = repo_root or default_repo_root()
    ri_dir = root / ".claude" / "skills" / "radio-interferometry"
    skill_md = (ri_dir / "SKILL.md").read_text(encoding="utf-8")
    common_block = slice_sections(skill_md, _COMMON_SKILL_HEADINGS)

    bundles: dict[str, str] = {}
    for name in BUNDLE_NAMES:
        header = (
            f"<!-- Generated by python -m ms_inspect.util.stage_bundles ({name}) "
            "-- do not edit by hand -->\n\n"
            f"# Stage Skill Bundle: {name}"
        )
        if name == "import":
            body = _IMPORT_BODY
        elif name == "postcal":
            body = _POSTCAL_BODY
        else:
            src_file, prefixes = _SECTION_SPECS[name]
            src_text = (ri_dir / src_file).read_text(encoding="utf-8")
            body = slice_sections(src_text, prefixes)
            if name == "polcal":
                marker = "## Step 2 "
                norm_body = _normalize_typography(body)
                idx = norm_body.find(marker)
                if idx == -1:
                    raise ValueError("polcal bundle missing '## Step 2 ' insertion point")
                body = (
                    norm_body[:idx].rstrip()
                    + "\n\n---\n\n"
                    + _POLCAL_MODEL_NOTE
                    + "\n\n---\n\n"
                    + norm_body[idx:]
                )
        full = f"{header}\n\n{common_block}\n\n---\n\n{body}\n"
        bundles[name] = _normalize_typography(full)
    return bundles


def registered_mcp_tools(repo_root: Path | None = None) -> set[str]:
    root = repo_root or default_repo_root()
    servers = (
        root / "src" / "ms_inspect" / "server.py",
        root / "src" / "ms_modify" / "server.py",
        root / "src" / "ms_create" / "server.py",
    )
    out: set[str] = set()
    for srv in servers:
        out.update(_TOOL_REG_RE.findall(srv.read_text(encoding="utf-8")))
    return out


def command_granted_mcp_tools(command_path: Path) -> set[str]:
    text = command_path.read_text(encoding="utf-8")
    fm = yaml.safe_load(text.split("---\n", 2)[1])
    raw = fm.get("allowed-tools", "")
    entries = [t.strip() for t in (raw if isinstance(raw, list) else raw.split(",")) if t.strip()]
    granted: set[str] = set()
    for entry in entries:
        m = _PLUGIN_GRANT_RE.match(entry)
        if m:
            granted.add(m.group(1))
    return granted


# Deferred sibling skill files that a stage bundle directs its stage agent to Read on demand.
_DEFERRED_STAGE_FILES: dict[str, tuple[str, ...]] = {
    "calibrate": ("07b-gaincal-recovery.md", "08-pband-specifics.md"),
}


def verify_bundle_tool_grants(bundles: dict[str, str], repo_root: Path | None = None) -> list[str]:
    """Return any violations where a bundle (or its deferred files) names an ungranted MCP tool."""
    root = repo_root or default_repo_root()
    skill_dir = root / ".claude" / "skills" / "radio-interferometry"
    all_tools = registered_mcp_tools(root)
    problems: list[str] = []
    for name, content in bundles.items():
        cmd_name = BUNDLE_COMMAND_MAP[name]
        cmd_path = root / ".claude" / "commands" / f"{cmd_name}.md"
        granted = command_granted_mcp_tools(cmd_path)
        mentioned = {tok for tok in _MS_TOKEN_RE.findall(content) if tok in all_tools}
        ungranted = sorted(mentioned - granted)
        if ungranted:
            problems.append(
                f"bundles/{name}.md mentions ungranted MCP tools for {cmd_name}: {ungranted}"
            )
        for rel in _DEFERRED_STAGE_FILES.get(name, ()):
            dep = skill_dir / rel
            if not dep.is_file():
                continue
            dep_mentioned = {
                tok
                for tok in _MS_TOKEN_RE.findall(dep.read_text(encoding="utf-8"))
                if tok in all_tools
            }
            dep_ungranted = sorted(dep_mentioned - granted)
            if dep_ungranted:
                problems.append(
                    f"{rel} (deferred from {name}) mentions ungranted MCP tools for {cmd_name}: "
                    f"{dep_ungranted}"
                )
    return problems


def write_stage_bundles(repo_root: Path | None = None) -> list[Path]:
    root = repo_root or default_repo_root()
    out_dir = root / ".claude" / "skills" / "radio-interferometry" / "bundles"
    out_dir.mkdir(parents=True, exist_ok=True)
    bundles = build_stage_bundles(root)
    written: list[Path] = []
    for name, content in bundles.items():
        p = out_dir / f"{name}.md"
        p.write_text(content, encoding="utf-8")
        written.append(p)
    return written


def check_stage_bundles(repo_root: Path | None = None) -> list[str]:
    root = repo_root or default_repo_root()
    out_dir = root / ".claude" / "skills" / "radio-interferometry" / "bundles"
    bundles = build_stage_bundles(root)
    problems: list[str] = []
    for name, expected in bundles.items():
        p = out_dir / f"{name}.md"
        if not p.is_file():
            problems.append(f"Missing bundle file: {p}")
            continue
        actual = p.read_text(encoding="utf-8")
        if actual != expected:
            problems.append(f"Out-of-sync bundle file: {p} (re-run `pixi run gen-stage-bundles`)")
        if "\u2014" in actual or "\u2013" in actual:
            problems.append(f"Bundle contains em/en dash: {p}")
    problems.extend(verify_bundle_tool_grants(bundles, root))
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build or verify static stage skill bundles.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify on-disk bundles match source files and stage grants without writing.",
    )
    args = parser.parse_args(argv)

    root = default_repo_root()
    if args.check:
        problems = check_stage_bundles(root)
        if problems:
            for item in problems:
                print(item, file=sys.stderr)
            return 1
        print(f"OK: {len(BUNDLE_NAMES)} stage bundles verified.")
        return 0

    written = write_stage_bundles(root)
    for p in written:
        print(f"wrote {p.relative_to(root)} ({p.stat().st_size} B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
