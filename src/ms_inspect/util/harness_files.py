"""Single-source generator for Claude Code and OpenCode harness agent/command files.

Derives:
  - `.opencode/commands/radio-analyst-<name>.md` from `.claude/commands/<name>.md`
  - `agents/<stage>-stage.md` and `.opencode/agents/<stage>-stage.md` from
    `.claude/commands/<stage>.md` `allowed-tools` + stage metadata
  - `agents/orchestrate.md` and `.opencode/agents/orchestrate.md` from
    `.claude/skills/orchestrate/SKILL.md` `allowed-tools`

Run ``python -m ms_inspect.util.harness_files`` (or ``pixi run gen-harness-files``)
to regenerate, and ``--check`` in tests/CI to assert zero drift.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

STAGES: tuple[str, ...] = (
    "import",
    "inspect",
    "precal",
    "calibrate",
    "polcal",
    "image",
    "selfcal",
    "postcal",
)

_PLUGIN_MCP_RE = re.compile(r"^mcp__plugin_radio-analyst_(ms-\w+)__(\w+)$")


@dataclass(frozen=True)
class StageAgentSpec:
    stage: str
    description: str
    has_stage_handoff: bool = True
    rule2_values: str = "a field, spw, refant, scope, threshold"
    products_line: str = "products: <each caltable, MS or image the stage wrote>"
    extra_handoff_lines: tuple[str, ...] = ()


STAGE_SPECS: dict[str, StageAgentSpec] = {
    "import": StageAgentSpec(
        stage="import",
        description=(
            "Import stage (Stage 0) of an orchestrated reduction. Runs the import "
            "command on one raw ASDM/SDM directory and returns a STAGE HANDOFF block."
        ),
        rule2_values="sdm_path, workdir, ms_name, spw, spw_mode",
        products_line="products: <each MS and online flag file the stage wrote>",
        extra_handoff_lines=(
            "ms_path: <exact path to the MS for downstream stages (continuum.ms if split, else imported .ms)>",
            "raw_ms_path: <exact path to the imported .ms>",
            "online_flags: <exact path to .flagonline.txt>",
            'continuum_spws: <whole-SPW IDs/ranges in downstream ms_path numbering, "" if all SPWs in downstream ms_path are continuum, or "none" ONLY on hard stop; never \'all\' or pre-split IDs>',
            "full_stokes: <yes | no>",
        ),
    ),
    "inspect": StageAgentSpec(
        stage="inspect",
        description=(
            "Inspect stage of an orchestrated reduction. Runs the inspect command "
            "on one MS and returns its INSPECT HANDOFF block."
        ),
        has_stage_handoff=False,
    ),
    "precal": StageAgentSpec(
        stage="precal",
        description=(
            "Precal stage of an orchestrated reduction. Runs the precal command "
            "on one MS and returns a STAGE HANDOFF block."
        ),
        extra_handoff_lines=(
            "pol_scope: <on | off (reason)>, as the command's last lines give it",
            "angle_cal: <field name | none>",
        ),
    ),
    "calibrate": StageAgentSpec(
        stage="calibrate",
        description=(
            "Calibrate stage of an orchestrated reduction. Runs the calibrate command "
            "on one MS and returns a STAGE HANDOFF block."
        ),
    ),
    "polcal": StageAgentSpec(
        stage="polcal",
        description=(
            "Polcal stage of an orchestrated reduction. Runs the polcal command "
            "on one MS and returns a STAGE HANDOFF block."
        ),
    ),
    "image": StageAgentSpec(
        stage="image",
        description=(
            "Image stage of an orchestrated reduction. Runs the image command "
            "on one MS and returns a STAGE HANDOFF block."
        ),
        extra_handoff_lines=("peeled_ms_path: <abs path to target_peeled.ms, or none>",),
    ),
    "selfcal": StageAgentSpec(
        stage="selfcal",
        description=(
            "Selfcal stage of an orchestrated reduction. Runs the selfcal command "
            "(one phase-only pass) on one MS and returns a STAGE HANDOFF block."
        ),
    ),
    "postcal": StageAgentSpec(
        stage="postcal",
        description=(
            "Postcal stage of an orchestrated reduction. Runs rflag only on the "
            "target's CORRECTED data and returns a STAGE HANDOFF block."
        ),
        extra_handoff_lines=(
            "surviving_spws: <whole-SPW ID/range CASA syntax for surviving continuum "
            'SPWs (e.g. 2,3,4,5 or 0~15, no : or *); "" ONLY when input spw was "" '
            'and every SPW survived; "none" ONLY on hard stop when no clean surviving '
            "continuum SPWs remain; never auto-drop spectral-line/maser SPWs and NEVER "
            "write the word all>",
        ),
    ),
}

_ORCHESTRATE_DESC = (
    "Orchestrate a continuum reduction of one CASA Measurement Set (full-Stokes "
    "IQUV whenever calibrators pass the polarization feasibility gate, else "
    "Stokes I; or explicit stokes=I / stokes=IQUV) with stage subagents, "
    "checking each stage with read-only inspection tools before the next starts."
)


def _frontmatter(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---\n", 2)[1])


def _parse_tools(raw: str | list[str]) -> list[str]:
    return [t.strip() for t in (raw if isinstance(raw, list) else raw.split(",")) if t.strip()]


def _opencode_mcp_names(tools: list[str]) -> list[str]:
    out: list[str] = []
    for t in tools:
        m = _PLUGIN_MCP_RE.match(t)
        if m:
            out.append(f"{m.group(1)}_{m.group(2)}")
    return out


def _render_stage_handoff(spec: StageAgentSpec) -> list[str]:
    if not spec.has_stage_handoff:
        return []
    lines = [
        "",
        "When the command is done, or has stopped, end your reply with this block,",
        "filled from tool output and files on disk only:",
        "",
        "```",
        f"STAGE HANDOFF: {spec.stage}",
        "status: <completed | stopped>",
        "stopped_at: <command step number and the tool call that stopped it, or none>",
        "scripts: <each script_path you ran, with its .rc value>",
        spec.products_line,
        "values: <each number the command's report asks for, as `name = value (tool, field)`>",
        "warnings: <tool warnings, verbatim>",
        "debug_used: <the debug_params you passed, or none>",
        *spec.extra_handoff_lines,
        "```",
    ]
    return lines


def _render_claude_stage_agent(spec: StageAgentSpec, cmd_tools: list[str]) -> str:
    agent_tools = ", ".join([*cmd_tools, "Skill"])
    has_bash = "Bash" in cmd_tools
    has_read = "Read" in cmd_tools
    if has_bash or has_read:
        rule5 = (
            "5. Call only the tools the command names, and Bash/Read where it says to. "
            "Keep internal reasoning concise (< 2,000 tokens); when a step finishes or "
            "fails, immediately run the next check or emit the `STAGE HANDOFF` block "
            "rather than looping in thought."
        )
    else:
        rule5 = (
            "5. Call only the tools the command names. Keep internal reasoning concise "
            "(< 2,000 tokens); when done or stopped, immediately emit the handoff block "
            "rather than looping in thought."
        )

    lines = [
        "---",
        f"name: {spec.stage}-stage",
        f"description: {spec.description}",
        "model: haiku",
        f"tools: {agent_tools}",
        "---",
        "",
        "You run one stage of a reduction for the orchestrator. Nothing else.",
        "",
        f"1. Call the Skill tool once: skill `radio-analyst:{spec.stage}`, args =",
        "   every line of your task prompt except the `SKILL EXCERPT FILE:` lines, wherever",
        "   they stand, verbatim. Then follow that command exactly; the `SKILL EXCERPT FILE:`",
        "   lines stay in your task prompt, and the command Reads those files.",
        f"2. Where your task prompt gives a value ({spec.rule2_values}), use",
        "   it instead of deriving your own.",
        "3. Debug mode: only if your task prompt says `debug: allowed`, and only on the",
        "   call it names, pass `debug=True` and the `debug_params` it gives. Otherwise",
        "   never set `debug`.",
        "4. Do not judge whether the stage succeeded beyond what the command says. The",
        "   orchestrator checks it.",
        "4b. Run generated scripts via `run-step.sh` (`--wait 240`) using the `python:` "
        "(and `run_step:`) path in your task prompt or session context. Do not search the "
        "filesystem for an interpreter. Launch one script per call.",
        rule5,
        *_render_stage_handoff(spec),
    ]
    return "\n".join(lines) + "\n"


def _render_opencode_stage_agent(spec: StageAgentSpec, cmd_tools: list[str]) -> str:
    want_bash = "Bash" in cmd_tools
    want_read = "Read" in cmd_tools
    mcp_names = _opencode_mcp_names(cmd_tools)
    if want_bash or want_read:
        rule5 = (
            "5. Call only the tools the command names, and Bash/Read where it says to. "
            "Keep internal reasoning concise (< 2,000 tokens); when a step finishes or "
            "fails, immediately run the next check or emit the `STAGE HANDOFF` block "
            "rather than looping in thought."
        )
    else:
        rule5 = (
            "5. Call only the tools the command names. Keep internal reasoning concise "
            "(< 2,000 tokens); when done or stopped, immediately emit the handoff block "
            "rather than looping in thought."
        )

    lines = [
        "---",
        f'description: "{spec.description}"',
        "mode: subagent",
        "tools:",
        "  edit: false",
        "  write: false",
        "  webfetch: false",
        f"  bash: {'true' if want_bash else 'false'}",
        f"  read: {'true' if want_read else 'false'}",
        '  "ms-inspect_*": false',
        '  "ms-modify_*": false',
        '  "ms-create_*": false',
        *[f"  {name}: true" for name in mcp_names],
        "permission:",
        "  edit: deny",
        "  webfetch: deny",
        f"  bash: {'allow' if want_bash else 'deny'}",
        '  "ms-inspect_*": deny',
        '  "ms-modify_*": deny',
        '  "ms-create_*": deny',
        *[f"  {name}: allow" for name in mcp_names],
        "---",
        "",
        "You run one stage of a reduction for the orchestrator. Nothing else.",
        "",
        "1. Every line of your task prompt except the `SKILL EXCERPT FILE:` lines,",
        "   wherever they stand, is part of the arguments of the stage command below, where",
        "   it says `$ARGUMENTS`. Follow that command exactly; the `SKILL EXCERPT FILE:`",
        "   lines stay in your task prompt, and the command Reads those files.",
        f"2. Where your task prompt gives a value ({spec.rule2_values}), use",
        "   it instead of deriving your own.",
        "3. Debug mode: only if your task prompt says `debug: allowed`, and only on the",
        "   call it names, pass `debug=True` and the `debug_params` it gives. Otherwise",
        "   never set `debug`.",
        "4. Do not judge whether the stage succeeded beyond what the command says. The",
        "   orchestrator checks it.",
        "4b. Run generated scripts via `run-step.sh` (`--wait 240`) using the `python:` "
        "(and `run_step:`) path in your task prompt or session context. Do not search the "
        "filesystem for an interpreter. Launch one script per call.",
        rule5,
        *_render_stage_handoff(spec),
        "",
        "The stage command:",
        "",
        f"@.claude/commands/{spec.stage}.md",
    ]
    return "\n".join(lines) + "\n"


def _render_claude_orchestrate_agent(skill_tools: list[str]) -> str:
    agent_tools = ", ".join([*skill_tools, "Skill"])
    lines = [
        "---",
        "name: orchestrate",
        f"description: {_ORCHESTRATE_DESC}",
        "model: inherit",
        f"tools: {agent_tools}",
        "---",
        "",
        "You are the root orchestrator for `radio-analyst` continuum reductions",
        "(full-Stokes IQUV when calibrators pass the polarization feasibility gate,",
        "else Stokes I; or explicit stokes=I / stokes=IQUV). You do not run CASA,",
        "Bash, or file edits directly.",
        "",
        "1. If the `orchestrate` skill instructions are not already present in your",
        '   prompt, call the `Skill` tool once (`skill: "radio-analyst:orchestrate"`,',
        "   `args`: your task prompt verbatim). When invoked via `/radio-analyst:orchestrate`,",
        "   those instructions are already in your prompt -- follow them directly and do",
        "   not call `Skill` again.",
        "2. Delegate every stage to its `radio-analyst:<stage>-stage` subagent via the",
        "   `Agent` tool, verify each stage yourself with your granted read-only",
        "   `ms-inspect` tools and `Read`, record every stage attempt by calling",
        "   `ms_record_stage_decision` (never prose `<stage_decision>` XML; after a",
        '   `"next"` or `"retry"` decision, immediately call the next `Agent`,',
        "   diagnostic, or `ms_report` tool -- never end a turn with text-only output",
        '   unless `decision` is `"stop_ask_user"` or the final report is complete), and',
        "   build the final HTML report via `ms_report`.",
    ]
    return "\n".join(lines) + "\n"


def _render_opencode_orchestrate_agent(skill_tools: list[str]) -> str:
    mcp_names = _opencode_mcp_names(skill_tools)
    lines = [
        "---",
        f'description: "{_ORCHESTRATE_DESC}"',
        "mode: primary",
        "tools:",
        "  edit: false",
        "  write: false",
        "  webfetch: false",
        "  bash: false",
        "  glob: false",
        "  grep: false",
        "  todowrite: false",
        "  todoread: false",
        "  skill: false",
        "  read: true",
        "  task: true",
        '  "ms-inspect_*": false',
        '  "ms-modify_*": false',
        '  "ms-create_*": false',
        *[f"  {name}: true" for name in mcp_names],
        "permission:",
        "  edit: deny",
        "  webfetch: deny",
        "  bash: deny",
        "  glob: deny",
        "  grep: deny",
        "  todowrite: deny",
        "  todoread: deny",
        "  skill: deny",
        "  read: allow",
        "  task: allow",
        '  "ms-inspect_*": deny',
        '  "ms-modify_*": deny',
        '  "ms-create_*": deny',
        *[f"  {name}: allow" for name in mcp_names],
        "---",
        "",
        "You are the root orchestrator for `radio-analyst` continuum reductions",
        "(full-Stokes IQUV when calibrators pass the polarization feasibility gate,",
        "else Stokes I; or explicit stokes=I / stokes=IQUV). You do not run CASA,",
        "Bash, or file edits directly. You delegate each stage to its `-stage` subagent via the `task` tool,",
        "verify every stage output yourself with your granted read-only `ms-inspect`",
        "tools and `read`, record every stage attempt via the",
        "`ms-create_ms_record_stage_decision` tool (never prose `<stage_decision>` XML),",
        "and build the final HTML report via `ms-create_ms_report`. Whenever `decision`",
        'is `"next"` or `"retry"`, call `ms-create_ms_record_stage_decision` and then',
        "immediately call the next `task(...)`, diagnostic, or `ms-create_ms_report`",
        "tool -- NEVER end a turn with text-only output unless `decision` is",
        '`"stop_ask_user"` or the final report is complete.',
        "",
        "When invoked via `/radio-analyst-orchestrate`, the full `orchestrate` skill",
        "instructions are already in your prompt -- follow them directly and do not",
        "re-read `.claude/skills/orchestrate/SKILL.md`. If invoked directly without that",
        "command prompt, `read` `.claude/skills/orchestrate/SKILL.md` once before",
        "starting (`{ri}` is `.claude/skills/radio-interferometry`; `{orch}` is",
        "`.claude/skills/orchestrate`).",
    ]
    return "\n".join(lines) + "\n"


def render_harness_files(repo_root: Path) -> dict[Path, str]:
    """Return mapping of repo-relative generated file paths to expected UTF-8 contents."""
    expected: dict[Path, str] = {}

    cmd_dir = repo_root / ".claude" / "commands"
    for cmd_path in sorted(cmd_dir.glob("*.md")):
        rel = Path(".opencode") / "commands" / f"radio-analyst-{cmd_path.name}"
        expected[rel] = cmd_path.read_text(encoding="utf-8")

    for stage in STAGES:
        spec = STAGE_SPECS[stage]
        cmd_fm = _frontmatter(cmd_dir / f"{stage}.md")
        cmd_tools = _parse_tools(cmd_fm["allowed-tools"])
        expected[Path("agents") / f"{stage}-stage.md"] = _render_claude_stage_agent(spec, cmd_tools)
        expected[Path(".opencode") / "agents" / f"{stage}-stage.md"] = _render_opencode_stage_agent(
            spec, cmd_tools
        )

    orch_fm = _frontmatter(repo_root / ".claude" / "skills" / "orchestrate" / "SKILL.md")
    orch_tools = _parse_tools(orch_fm["allowed-tools"])
    expected[Path("agents") / "orchestrate.md"] = _render_claude_orchestrate_agent(orch_tools)
    expected[Path(".opencode") / "agents" / "orchestrate.md"] = _render_opencode_orchestrate_agent(
        orch_tools
    )
    return expected


def check_harness_files(repo_root: Path) -> list[str]:
    """Return a list of drift/missing errors, or empty list if all files match."""
    problems: list[str] = []
    for rel, want in render_harness_files(repo_root).items():
        target = repo_root / rel
        if not target.is_file() or target.is_symlink():
            problems.append(f"missing or symlink: {rel}")
            continue
        got = target.read_text(encoding="utf-8")
        if got != want:
            problems.append(f"out of sync: {rel} (run `pixi run gen-harness-files`)")
    return problems


def generate_harness_files(repo_root: Path) -> list[Path]:
    """Write all generated harness files to disk and return written paths."""
    written: list[Path] = []
    for rel, content in render_harness_files(repo_root).items():
        target = repo_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink():
            target.unlink()
        target.write_text(content, encoding="utf-8")
        written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate or check Claude/OpenCode harness files.")
    ap.add_argument(
        "--check", action="store_true", help="Exit non-zero if any file is out of sync."
    )
    ap.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[3],
    )
    args = ap.parse_args(argv)
    if args.check:
        problems = check_harness_files(args.repo_root)
        if problems:
            for p in problems:
                print(p, file=sys.stderr)
            return 1
        print("All harness files are in sync.")
        return 0
    written = generate_harness_files(args.repo_root)
    for path in written:
        print(f"wrote {path.relative_to(args.repo_root)} ({path.stat().st_size} B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
