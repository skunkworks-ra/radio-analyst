"""
Drift guard: the plugin's tool pre-approvals must name tools that exist.

Installed as a plugin, an MCP tool is named
`mcp__plugin_<plugin>_<server>__<tool>`. The `allowed-tools` frontmatter of the
commands and skills used to list bare names (`ms_observation_info`), which match
nothing, so no MCP tool was pre-approved and every call prompted. These tests
pin the full form against what each server actually registers, so a renamed or
moved tool, a renamed server, or a renamed plugin fails here instead of
silently turning pre-approval off again.

Also checked: every path the plugin wiring (plugin.json, hooks/hooks.json)
hands to Claude Code exists, the clone's project .mcp.json agrees with the
plugin's servers without depending on ${CLAUDE_PLUGIN_ROOT}, and nothing is
shipped under a top-level bin/ (which a plugin puts on the Bash tool's PATH).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_NAME = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text())["name"]

SERVER_MODULES = {
    "ms-inspect": REPO_ROOT / "src" / "ms_inspect" / "server.py",
    "ms-modify": REPO_ROOT / "src" / "ms_modify" / "server.py",
    "ms-create": REPO_ROOT / "src" / "ms_create" / "server.py",
}

FRONTMATTER_FILES = sorted((REPO_ROOT / ".claude" / "commands").glob("*.md")) + sorted(
    (REPO_ROOT / ".claude" / "skills").glob("*/SKILL.md")
)

_TOOL_RE = re.compile(r'@mcp\.tool\(\s*name="(ms_\w+)"')
_PLUGIN_TOOL_RE = re.compile(r"^mcp__plugin_(?P<plugin>[\w-]+?)_(?P<server>ms-\w+)__(?P<tool>\w+)$")


def _registered_tools() -> dict[str, set[str]]:
    return {s: set(_TOOL_RE.findall(p.read_text())) for s, p in SERVER_MODULES.items()}


def _allowed_tools(path: Path) -> list[str]:
    text = path.read_text()
    assert text.startswith("---\n"), f"{path} has no frontmatter"
    frontmatter = yaml.safe_load(text.split("---\n", 2)[1])
    raw = frontmatter.get("allowed-tools", "")
    if isinstance(raw, list):
        return [t.strip() for t in raw]
    return [t.strip() for t in raw.split(",") if t.strip()]


def test_servers_register_tools():
    # Guards the regex itself: an empty set would make every check below vacuous.
    for server, tools in _registered_tools().items():
        assert tools, f"no @mcp.tool registrations found for {server}"


@pytest.mark.parametrize("path", FRONTMATTER_FILES, ids=lambda p: p.parent.name + "/" + p.name)
def test_allowed_tools_use_plugin_names_of_registered_tools(path: Path):
    registered = _registered_tools()
    problems = []
    for entry in _allowed_tools(path):
        if entry.startswith("ms_"):
            problems.append(f"{entry}: bare tool name matches nothing once installed as a plugin")
            continue
        if not entry.startswith("mcp__"):
            continue  # built-in tool (Bash, Read, WebFetch, ...)
        m = _PLUGIN_TOOL_RE.match(entry)
        if m is None:
            problems.append(f"{entry}: not of the form mcp__plugin_<plugin>_<server>__<tool>")
        elif m["plugin"] != PLUGIN_NAME:
            problems.append(f"{entry}: plugin is {PLUGIN_NAME!r}")
        elif m["server"] not in registered:
            problems.append(f"{entry}: unknown server {m['server']!r}")
        elif m["tool"] not in registered[m["server"]]:
            problems.append(f"{entry}: {m['server']} registers no tool {m['tool']!r}")
    assert not problems, "\n".join(problems)


def _plugin_root_paths(obj) -> list[str]:
    """Every string under obj that starts with ${CLAUDE_PLUGIN_ROOT}/."""
    if isinstance(obj, dict):
        return [p for v in obj.values() for p in _plugin_root_paths(v)]
    if isinstance(obj, list):
        return [p for v in obj for p in _plugin_root_paths(v)]
    if isinstance(obj, str) and obj.startswith("${CLAUDE_PLUGIN_ROOT}/"):
        return [obj]
    return []


@pytest.mark.parametrize("config", [".claude-plugin/plugin.json", "hooks/hooks.json"])
def test_plugin_wiring_paths_exist(config: str):
    paths = _plugin_root_paths(json.loads((REPO_ROOT / config).read_text()))
    assert paths, f"{config} references no ${{CLAUDE_PLUGIN_ROOT}} paths"
    for p in paths:
        assert (REPO_ROOT / p.removeprefix("${CLAUDE_PLUGIN_ROOT}/")).is_file(), p


def _server_scripts(servers: dict, prefix: str) -> dict[str, str]:
    return {name: cfg["args"][0].removeprefix(prefix) for name, cfg in servers.items()}


def test_plugin_and_project_mcp_configs_agree():
    # The plugin declares its servers in plugin.json with ${CLAUDE_PLUGIN_ROOT};
    # those replace the same-named servers Claude Code also reads from the
    # plugin's .mcp.json. The root .mcp.json is what a clone loads as project
    # config, where ${CLAUDE_PLUGIN_ROOT} is undefined (every server failed
    # with CONNECTION_CLOSED), so it must use repo-relative paths. Claude Code
    # does not honour ${CLAUDE_PLUGIN_ROOT:-.} for plugin servers, so one file
    # cannot serve both.
    plugin = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text())["mcpServers"]
    project = json.loads((REPO_ROOT / ".mcp.json").read_text())["mcpServers"]
    assert set(plugin) == set(project) == set(SERVER_MODULES)
    assert "CLAUDE_PLUGIN_ROOT" not in (REPO_ROOT / ".mcp.json").read_text()
    for script in _server_scripts(project, "").values():
        assert (REPO_ROOT / script).is_file(), script
    assert _server_scripts(plugin, "${CLAUDE_PLUGIN_ROOT}/") == _server_scripts(project, "")


def test_no_top_level_bin_dir():
    assert not (REPO_ROOT / "bin").exists(), (
        "a plugin's top-level bin/ is put on the Bash tool's PATH, and claude.ai "
        "and Cowork refuse to install a plugin that has one"
    )


def test_plugin_version_matches_package():
    # plugin.json is pinned: `claude plugin update` ignores new commits until the
    # version is bumped. A release bumps plugin.json, pyproject.toml and the three
    # __version__ strings together.
    manifest = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text())
    pyproject = (REPO_ROOT / "pyproject.toml").read_text()
    want = re.search(r'^version = "([^"]+)"', pyproject, re.M).group(1)
    assert manifest["version"] == want
    for pkg in ("ms_inspect", "ms_modify", "ms_create"):
        init = (REPO_ROOT / "src" / pkg / "__init__.py").read_text()
        assert f'__version__ = "{want}"' in init, pkg


def test_ci_tool_manifest_covers_every_registered_tool():
    # scripts/ci/tool_manifest.json drives the per-tool CI probe matrix; a tool
    # registered on a server but missing here is never probed.
    manifest = json.loads((REPO_ROOT / "scripts" / "ci" / "tool_manifest.json").read_text())
    probed = {server: set(tools) for server, tools in manifest["tools"].items()}
    assert probed == _registered_tools()


@pytest.mark.parametrize("doc", ["docs/CONTRIBUTING.md", "design_docs/DESIGN.md"])
def test_tool_inventories_list_every_registered_tool(doc: str):
    # docs/CONTRIBUTING.md "Adding a new tool", step 8: update the inventory in both files.
    text = (REPO_ROOT / doc).read_text()
    missing = sorted(t for ts in _registered_tools().values() for t in ts if f"`{t}`" not in text)
    assert not missing, f"{doc} does not list {missing}"


def test_every_skill_has_name_and_description_frontmatter():
    """OpenCode requires both `name` and `description` in SKILL.md frontmatter to register a skill."""
    skills_root = REPO_ROOT / ".claude" / "skills"
    skill_files = sorted(skills_root.glob("*/SKILL.md"))
    assert skill_files
    for sf in skill_files:
        fm = _frontmatter(sf)
        assert fm.get("name") == sf.parent.name, (sf, fm.get("name"))
        assert isinstance(fm.get("description"), str) and fm["description"].strip(), sf


def test_documented_tool_counts_match_registrations():
    counts = {server: len(tools) for server, tools in _registered_tools().items()}
    assert counts == {"ms-inspect": 39, "ms-modify": 20, "ms-create": 5}
    claude_path = REPO_ROOT / "CLAUDE.md"
    assert len(claude_path.read_bytes()) <= 4096
    claude_md = claude_path.read_text()
    readme = (REPO_ROOT / "README.md").read_text()
    design = (REPO_ROOT / "design_docs" / "DESIGN.md").read_text()
    for server, n in counts.items():
        assert re.search(rf"\*\*{server}\*\* -- .*\({n} tools", claude_md), (server, n)
        assert re.search(rf"\*\*{server}\*\*: .*\({n} tools", readme), (server, n)
    assert f"**Total `ms_inspect`: {counts['ms-inspect']} tools.**" in design


def test_opencode_commands_match_claude_commands():
    # .opencode/commands/radio-analyst-<name>.md are copies, not links (the plugin
    # directory's validator refuses symlinks). Edit .claude/commands/<name>.md and
    # copy it over; this fails until both match.
    src = REPO_ROOT / ".claude" / "commands"
    dst = REPO_ROOT / ".opencode" / "commands"
    for cmd in sorted(src.glob("*.md")):
        copy = dst / f"radio-analyst-{cmd.name}"
        assert copy.is_file() and not copy.is_symlink(), copy
        assert copy.read_text() == cmd.read_text(), f"{copy} differs from {cmd}"


# ---------------------------------------------------------------------------
# Stage agents (agents/*-stage.md) and the orchestrate skill. A stage agent runs
# its command through the Skill tool, so its `tools:` must be exactly that
# command's allowed-tools plus Skill: the command stays the single source of the
# stage's tool grants.
# ---------------------------------------------------------------------------

STAGES = ("import", "inspect", "precal", "calibrate", "polcal", "image", "selfcal", "postcal")
_ORCH_TOOL_RE = re.compile(r"^mcp__plugin_radio-analyst_(ms-\w+)__(\w+)$")


def _frontmatter(path: Path) -> dict:
    return yaml.safe_load(path.read_text().split("---\n", 2)[1])


def _tools(raw) -> list[str]:
    return [t.strip() for t in (raw if isinstance(raw, list) else raw.split(",")) if t.strip()]


@pytest.mark.parametrize("stage", STAGES)
def test_stage_agent_tools_are_its_command_grants_plus_skill(stage):
    agent = _frontmatter(REPO_ROOT / "agents" / f"{stage}-stage.md")
    command = _frontmatter(REPO_ROOT / ".claude" / "commands" / f"{stage}.md")
    assert agent["name"] == f"{stage}-stage"
    assert agent["model"] == "haiku"
    assert _tools(agent["tools"]) == _tools(command["allowed-tools"]) + ["Skill"]


@pytest.mark.parametrize("stage", STAGES)
def test_stage_agent_runs_its_own_command(stage):
    body = (REPO_ROOT / "agents" / f"{stage}-stage.md").read_text()
    assert f"skill `radio-analyst:{stage}`" in body


def test_orchestrator_grants_registered_read_only_tools_and_calls_each_stage():
    path = REPO_ROOT / ".claude" / "skills" / "orchestrate" / "SKILL.md"
    fm = _frontmatter(path)
    registered = _registered_tools()
    allowed = _tools(fm["allowed-tools"])
    assert "Write" not in allowed
    assert "Bash" not in allowed
    assert "mcp__plugin_radio-analyst_ms-modify__ms_casa_task" not in allowed
    assert "mcp__plugin_radio-analyst_ms-inspect__ms_radiometer_estimate" in allowed
    assert "mcp__plugin_radio-analyst_ms-inspect__ms_vis_amp_time_stats" in allowed
    for t in allowed:
        m = _ORCH_TOOL_RE.match(t)
        if not m:
            assert t in ("Agent", "Read"), t
            continue
        server, tool = m.groups()
        assert server == "ms-inspect" or t.endswith(
            ("__ms_report", "__ms_record_stage_decision")
        ), f"orchestrator must not hold write tools: {t}"
        assert tool in registered[server], t
    body = path.read_text()
    for stage in STAGES:
        assert f"`radio-analyst:{stage}-stage`" in body
    assert body.count("Retry cap: 5") == 1


def test_orchestrator_stage_bundles_synced_and_grant_clean():
    from ms_inspect.util.stage_bundles import check_stage_bundles

    problems = check_stage_bundles(REPO_ROOT)
    assert not problems, "\n".join(problems)

    bundles_dir = REPO_ROOT / ".claude" / "skills" / "radio-interferometry" / "bundles"
    body = (REPO_ROOT / ".claude" / "skills" / "orchestrate" / "SKILL.md").read_text()
    referenced = set(re.findall(r"\{ri\}/bundles/([\w-]+\.md)", body))
    assert referenced == {
        "import.md",
        "precal.md",
        "calibrate.md",
        "polcal.md",
        "image.md",
        "postcal.md",
        "selfcal.md",
    }
    for name in referenced:
        assert (bundles_dir / name).is_file(), name
    # Stage 6 is an IQUV continuum image (bundles/image.md); the cube bundle
    # stays generated for a standalone cube request.
    assert (bundles_dir / "image_cube.md").is_file()

    assert (bundles_dir / "image.md").read_text() != (bundles_dir / "image_cube.md").read_text()
    cal_bundle = (bundles_dir / "calibrate.md").read_text()
    assert "07b-gaincal-recovery.md" in cal_bundle
    assert "## Recovery Tree 1" not in cal_bundle


@pytest.mark.parametrize("stage", STAGES)
def test_opencode_stage_agent_inlines_its_command(stage):
    # opencode has no Skill-loads-a-command step: the runner inlines the
    # "@.claude/commands/<stage>.md" line, so the command stays the single source.
    path = REPO_ROOT / ".opencode" / "agents" / f"{stage}-stage.md"
    fm = _frontmatter(path)
    assert fm["mode"] == "subagent"
    assert path.read_text().count(f"@.claude/commands/{stage}.md") == 1


@pytest.mark.parametrize(
    "stage", ("import", "precal", "calibrate", "polcal", "image", "selfcal", "postcal")
)
def test_excerpts_travel_as_file_paths(stage):
    # The orchestrator sends `SKILL EXCERPT FILE: <path>` lines; the stage command
    # Reads them and its agent passes every other line as args.
    orch = (REPO_ROOT / ".claude" / "skills" / "orchestrate" / "SKILL.md").read_text()
    assert "SKILL EXCERPT FILE: <path>" in orch and "SKILL EXCERPTS" not in orch
    command = (REPO_ROOT / ".claude" / "commands" / f"{stage}.md").read_text()
    assert "If your task prompt contains `SKILL EXCERPT FILE:` lines, Read each named file" in (
        command.replace("\n", " ")
    )
    for agent in (REPO_ROOT / "agents", REPO_ROOT / ".opencode" / "agents"):
        body = (agent / f"{stage}-stage.md").read_text()
        assert "except the `SKILL EXCERPT FILE:` lines" in body.replace("\n", " ")
        assert "SKILL EXCERPTS" not in body


def test_http_transport_startup_across_all_three_servers(monkeypatch, tmp_path):
    """CR-12: HTTP transport passes host/port via FastMCP settings, never mcp.run(host=..., port=...)."""
    from unittest.mock import MagicMock

    import ms_create.server as create_srv
    import ms_inspect.server as inspect_srv
    import ms_modify.server as modify_srv

    monkeypatch.setenv("RADIO_MCP_DIR", str(tmp_path))
    monkeypatch.setenv("RADIO_MCP_TRANSPORT", "http")
    monkeypatch.setenv("RADIO_MCP_HOST", "127.0.0.1")

    for srv, default_port in ((inspect_srv, 8000), (modify_srv, 8001), (create_srv, 8002)):
        monkeypatch.setenv("RADIO_MCP_PORT", str(default_port))
        run_mock = MagicMock()
        monkeypatch.setattr(srv.mcp, "run", run_mock)
        srv.main()
        run_mock.assert_called_once_with(transport="streamable-http")
        assert srv.mcp.settings.host == "127.0.0.1"
        assert srv.mcp.settings.port == default_port


def test_section3_command_and_skill_argument_and_grant_fixes():
    """Wave 1 Section 3: verify permission grants, required arguments, and line citations."""
    precal = (REPO_ROOT / ".claude" / "commands" / "precal.md").read_text()
    assert "applycal_field=bp_field" in precal

    calibrate = (REPO_ROOT / ".claude" / "commands" / "calibrate.md").read_text()
    assert "ms_verify_priorcals({CAL_MS}, workdir)" in calibrate
    assert "ms_verify_priorcals(workdir)" not in calibrate

    cal_skill = (
        REPO_ROOT / ".claude" / "skills" / "radio-interferometry" / "07-calibration-execution.md"
    ).read_text()
    step4_block = cal_skill.split("## Step 4 ", 1)[1].split("## Step 4b", 1)[0]
    assert "target_fields" in step4_block

    selfcal_tools = _tools(
        _frontmatter(REPO_ROOT / ".claude" / "commands" / "selfcal.md")["allowed-tools"]
    )
    assert "mcp__plugin_radio-analyst_ms-inspect__ms_spectral_window_list" in selfcal_tools
    assert "mcp__plugin_radio-analyst_ms-inspect__ms_refant" in selfcal_tools

    img_skill = (
        REPO_ROOT / ".claude" / "skills" / "radio-interferometry" / "11-imaging.md"
    ).read_text()
    iquv_block = img_skill.split("## Polarization frequency cubes", 1)[1]
    assert "savemodel" in iquv_block and "'none'" in iquv_block
    assert "ms_residual_stats" not in img_skill

    img_cmd = (REPO_ROOT / ".claude" / "commands" / "image.md").read_text()
    assert "ms_residual_stats" not in img_cmd

    orch = (REPO_ROOT / ".claude" / "skills" / "orchestrate" / "SKILL.md").read_text()
    assert "T.priorcals" in orch
    assert "T.improve" in orch


def test_all_tools_suppress_output_schema():
    """Wave 5: every @mcp.tool returns bare ToolResult (CallToolResult) so outputSchema is None."""
    import asyncio

    import ms_create.server as create_srv
    import ms_inspect.server as inspect_srv
    import ms_modify.server as modify_srv

    async def _list_all():
        return (
            await inspect_srv.mcp.list_tools(),
            await modify_srv.mcp.list_tools(),
            await create_srv.mcp.list_tools(),
        )

    ins_tools, mod_tools, crt_tools = asyncio.run(_list_all())
    assert len(ins_tools) == 39
    assert len(mod_tools) == 20
    assert len(crt_tools) == 5
    for srv_name, tools in (
        ("ms-inspect", ins_tools),
        ("ms-modify", mod_tools),
        ("ms-create", crt_tools),
    ):
        for tool in tools:
            assert tool.outputSchema is None, f"{srv_name}:{tool.name} leaked outputSchema"


@pytest.mark.parametrize("stage", STAGES)
def test_opencode_stage_agents_enforce_per_stage_mcp_whitelists(stage: str):
    """Wave 5: .opencode/agents/*-stage.md mirror per-stage MCP whitelists with edit/write disabled."""
    oc_fm = _frontmatter(REPO_ROOT / ".opencode" / "agents" / f"{stage}-stage.md")
    cmd_fm = _frontmatter(REPO_ROOT / ".claude" / "commands" / f"{stage}.md")
    cmd_tools = _tools(cmd_fm["allowed-tools"])

    want_mcp = sorted(
        f"{m.group(1)}_{m.group(2)}" for t in cmd_tools if (m := _ORCH_TOOL_RE.match(t)) is not None
    )
    want_bash = "Bash" in cmd_tools
    want_read = "Read" in cmd_tools

    tools_map = oc_fm["tools"]
    perm_map = oc_fm["permission"]
    assert tools_map["edit"] is False
    assert tools_map["write"] is False
    assert tools_map["bash"] is want_bash
    assert tools_map["read"] is want_read
    assert tools_map["ms-inspect_*"] is False
    assert tools_map["ms-modify_*"] is False
    assert tools_map["ms-create_*"] is False

    enabled_mcp = sorted(
        k
        for k, v in tools_map.items()
        if k.startswith(("ms-inspect_", "ms-modify_", "ms-create_"))
        and not k.endswith("_*")
        and v is True
    )
    assert enabled_mcp == want_mcp

    assert perm_map["edit"] == "deny"
    assert perm_map["webfetch"] == "deny"
    assert perm_map["bash"] == ("allow" if want_bash else "deny")
    assert perm_map["ms-inspect_*"] == "deny"
    assert perm_map["ms-modify_*"] == "deny"
    assert perm_map["ms-create_*"] == "deny"
    allowed_perm_mcp = sorted(
        k
        for k, v in perm_map.items()
        if k.startswith(("ms-inspect_", "ms-modify_", "ms-create_"))
        and not k.endswith("_*")
        and v == "allow"
    )
    assert allowed_perm_mcp == want_mcp


def test_opencode_json_timeout_is_600s():
    cfg = json.loads((REPO_ROOT / "opencode.json").read_text())
    assert set(cfg["mcp"]) == set(SERVER_MODULES)
    for srv, entry in cfg["mcp"].items():
        assert entry["timeout"] == 600000, srv


def test_orchestrator_agents_sync_with_skill_grants():
    """Root orchestrate agents (Claude Code + OpenCode) enforce the exact 19-tool MCP whitelist."""
    expected_agent_files = sorted([f"{s}-stage.md" for s in STAGES] + ["orchestrate.md"])
    assert sorted(p.name for p in (REPO_ROOT / "agents").glob("*.md")) == expected_agent_files
    assert (
        sorted(p.name for p in (REPO_ROOT / ".opencode" / "agents").glob("*.md"))
        == expected_agent_files
    )

    skill_fm = _frontmatter(REPO_ROOT / ".claude" / "skills" / "orchestrate" / "SKILL.md")
    skill_tools = _tools(skill_fm["allowed-tools"])

    # 1. Claude Code agents/orchestrate.md
    cc_fm = _frontmatter(REPO_ROOT / "agents" / "orchestrate.md")
    assert cc_fm["name"] == "orchestrate"
    assert cc_fm["model"] == "inherit"
    assert _tools(cc_fm["tools"]) == skill_tools + ["Skill"]

    # 2. OpenCode .opencode/commands/radio-analyst-orchestrate.md binds agent: orchestrate
    oc_cmd_fm = _frontmatter(REPO_ROOT / ".opencode" / "commands" / "radio-analyst-orchestrate.md")
    assert oc_cmd_fm.get("agent") == "orchestrate"

    # 3. OpenCode .opencode/agents/orchestrate.md primary agent whitelist
    oc_fm = _frontmatter(REPO_ROOT / ".opencode" / "agents" / "orchestrate.md")
    assert oc_fm["mode"] == "primary"
    assert "model" not in oc_fm, "primary orchestrate agent must inherit CLI --model"

    want_mcp = sorted(
        f"{m.group(1)}_{m.group(2)}"
        for t in skill_tools
        if (m := _ORCH_TOOL_RE.match(t)) is not None
    )
    assert len(want_mcp) == 19
    assert sum(1 for t in want_mcp if t.startswith("ms-inspect_")) == 17
    assert "ms-inspect_ms_antenna_list" in want_mcp
    assert [t for t in want_mcp if not t.startswith("ms-inspect_")] == [
        "ms-create_ms_record_stage_decision",
        "ms-create_ms_report",
    ]

    tools_map = oc_fm["tools"]
    perm_map = oc_fm["permission"]
    for denied_tool in ("edit", "write", "webfetch", "bash", "glob", "grep"):
        assert tools_map[denied_tool] is False, denied_tool
    assert tools_map["read"] is True
    assert tools_map["task"] is True
    assert tools_map["ms-inspect_*"] is False
    assert tools_map["ms-modify_*"] is False
    assert tools_map["ms-create_*"] is False

    enabled_mcp = sorted(
        k
        for k, v in tools_map.items()
        if k.startswith(("ms-inspect_", "ms-modify_", "ms-create_"))
        and not k.endswith("_*")
        and v is True
    )
    assert enabled_mcp == want_mcp

    for denied_perm in ("edit", "webfetch", "bash", "glob", "grep"):
        assert perm_map[denied_perm] == "deny", denied_perm
    assert perm_map["read"] == "allow"
    assert perm_map["task"] == "allow"
    assert perm_map["ms-inspect_*"] == "deny"
    assert perm_map["ms-modify_*"] == "deny"
    assert perm_map["ms-create_*"] == "deny"

    allowed_perm_mcp = sorted(
        k
        for k, v in perm_map.items()
        if k.startswith(("ms-inspect_", "ms-modify_", "ms-create_"))
        and not k.endswith("_*")
        and v == "allow"
    )
    assert allowed_perm_mcp == want_mcp


def test_opencode_hooks_plugin_matches_claude_hooks_json():
    """OpenCode .opencode/plugins/hooks.js wires the same 3 hook scripts as hooks/hooks.json."""
    claude_hooks = json.loads((REPO_ROOT / "hooks" / "hooks.json").read_text())["hooks"]
    want_scripts = {
        Path(h["args"][0]).name
        for event_entries in claude_hooks.values()
        for group in event_entries
        for h in group["hooks"]
    }
    assert want_scripts == {"ensure-env.sh", "audit_hook.sh", "session_end.sh"}

    oc_hook = REPO_ROOT / ".opencode" / "plugins" / "hooks.js"
    assert oc_hook.is_file()
    txt = oc_hook.read_text()
    for script_name in want_scripts:
        assert f"scripts/plugin/{script_name}" in txt, script_name
    assert 'event?.type !== "session.idle"' in txt
    assert "info.parentID" in txt


def test_harness_files_synced():
    from ms_inspect.util.harness_files import check_harness_files

    problems = check_harness_files(REPO_ROOT)
    assert not problems, "\n".join(problems)
