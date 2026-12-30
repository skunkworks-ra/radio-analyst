"""
util/stage_bundles.py -- Build-time stage skill bundle generator.

Generates static, single-file stage excerpts under
`.claude/skills/radio-interferometry/bundles/{import,precal,calibrate,polcal,image,image_cube,postcal,selfcal}.md`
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
    "image_cube",
    "postcal",
    "selfcal",
)

BUNDLE_COMMAND_MAP: dict[str, str] = {
    "import": "import",
    "precal": "precal",
    "calibrate": "calibrate",
    "polcal": "polcal",
    "image": "image",
    "image_cube": "image",
    "postcal": "postcal",
    "selfcal": "selfcal",
}

# Bundles that are lightweight addenda loaded alongside a base bundle (so they
# omit _COMMON_SKILL_HEADINGS and carry an explicit base-bundle pointer).
_BUNDLE_ADDENDUM_OF: dict[str, str] = {
    "image_cube": "image",
}

_COMMON_SKILL_HEADINGS: tuple[str, ...] = (
    "## Core operating principle",
    "## Running generated scripts",
)

_SECTION_SPECS: dict[str, tuple[str, tuple[str, ...]]] = {
    "import": (
        "00b-import.md",
        (
            "## Import algorithm",
            "## Thresholds",
            "## Placeholder reference",
            "## Step 1 ",
            "## Step 2 ",
            "## Step 3 ",
            "## Step 4 ",
        ),
    ),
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
            "## Polcal algorithm",
            "## Thresholds",
            "## Placeholder reference",
            "## Step 1 ",
            "## Step 2 ",
            "## Step 3 ",
            "## Step 4 ",
            "## Step 5 ",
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
    "image_cube": (
        "11-imaging.md",
        ("## Polarization frequency cubes",),
    ),
    "postcal": (
        "13-postcal-rfi-flagging.md",
        (
            "## Postcal algorithm",
            "## Thresholds",
            "## Placeholder reference",
            "## Step 1 ",
            "## Step 2 ",
            "## Step 3 ",
            "## Step 4 ",
        ),
    ),
    "selfcal": (
        "12-selfcal.md",
        (
            "## Selfcal algorithm",
            "## Thresholds",
            "## Placeholder reference",
            "## Step 1 ",
            "## Step 2 ",
            "## Step 3 ",
            "## Step 4 ",
            "## Step 5 ",
        ),
    ),
}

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


def _prefix_matches(heading: str, hkey: str, prefix: str, pkey: str) -> bool:
    return hkey.startswith(pkey) or _normalize_typography(heading).startswith(
        _normalize_typography(prefix)
    )


def slice_sections(markdown_text: str, prefixes: tuple[str, ...]) -> str:
    """Extract `## ` sections matching `prefixes` 1-to-1 in source order.

    Raises ValueError if any prefix is missing, if a prefix matches more than
    one heading, or if more than one prefix matches the same heading.
    """
    sections = _split_h2_sections(markdown_text)
    norm_prefixes = [_heading_key(p) for p in prefixes]
    matched_headings: dict[int, str] = {}
    kept: list[str] = []

    for heading, body in sections:
        hkey = _heading_key(heading)
        matches = [
            idx
            for idx, (prefix, pkey) in enumerate(zip(prefixes, norm_prefixes, strict=True))
            if _prefix_matches(heading, hkey, prefix, pkey)
        ]
        if len(matches) > 1:
            matched_labels = [prefixes[i] for i in matches]
            raise ValueError(
                f"Section heading {heading!r} matched multiple prefixes: {matched_labels}"
            )
        if len(matches) == 1:
            idx = matches[0]
            if idx in matched_headings:
                raise ValueError(
                    f"Section prefix {prefixes[idx]!r} matched multiple headings: "
                    f"{[matched_headings[idx], heading]}"
                )
            matched_headings[idx] = heading
            kept.append(body)

    missing = [prefixes[i] for i in range(len(prefixes)) if i not in matched_headings]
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
        src_file, prefixes = _SECTION_SPECS[name]
        src_text = (ri_dir / src_file).read_text(encoding="utf-8")
        body = slice_sections(src_text, prefixes)
        base_bundle = _BUNDLE_ADDENDUM_OF.get(name)
        if base_bundle is not None:
            addendum_note = (
                f"> **Addendum to `bundles/{base_bundle}.md`:** Always load "
                f"`bundles/{base_bundle}.md` alongside this file. It provides the shared "
                "operating principles, `run-step.sh` execution rules, Imaging algorithm "
                "(`A1`--`A14`, including `A4` cube routing), `Thresholds`, `Placeholder "
                "reference`, and `Steps 0--9` (`cell`, `imsize`/`phasecenter`, `gridder` "
                "and cgroup RAM check, per-plane thermal noise scaling, `ms_tclean` "
                "pre-flight/recovery, and `ms_image_stats` quality checks). "
                f"This addendum supplies only the cube-specific section from `{src_file}`."
            )
            full = f"{header}\n\n{addendum_note}\n\n---\n\n{body}\n"
        else:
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
    "polcal": ("09b-polcal-reference.md",),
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
                problems.append(f"Missing deferred skill file for {name}: {dep}")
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
        if p.is_symlink():
            p.unlink()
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
        if not p.is_file() or p.is_symlink():
            problems.append(f"Missing or symlinked bundle file: {p}")
            continue
        actual = p.read_text(encoding="utf-8")
        if actual != expected:
            problems.append(f"Out-of-sync bundle file: {p} (re-run `pixi run gen-stage-bundles`)")
        if "\u2014" in actual or "\u2013" in actual:
            problems.append(f"Bundle contains em/en dash: {p}")
    if out_dir.is_dir():
        expected_names = {f"{name}.md" for name in BUNDLE_NAMES}
        for p in sorted(out_dir.glob("*.md")):
            if p.name not in expected_names:
                problems.append(f"Orphan bundle file not in BUNDLE_NAMES: {p}")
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
