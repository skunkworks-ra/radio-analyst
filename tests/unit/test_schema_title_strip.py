"""Unit tests for stripping Pydantic-generated JSON Schema title metadata."""

from __future__ import annotations

import asyncio
import json

from ms_create import server as create_srv
from ms_inspect import server as inspect_srv
from ms_inspect.util.dispatch import _strip_schema_titles_node
from ms_modify import server as modify_srv


def _find_title_keys(node, path: str = "") -> list[str]:
    hits: list[str] = []
    if isinstance(node, dict):
        if "title" in node:
            hits.append(f"{path}.title")
        for key, val in node.items():
            if key == "properties" and isinstance(val, dict):
                for prop_name, prop_schema in val.items():
                    hits.extend(_find_title_keys(prop_schema, f"{path}.properties.{prop_name}"))
            else:
                hits.extend(_find_title_keys(val, f"{path}.{key}"))
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            hits.extend(_find_title_keys(item, f"{path}[{idx}]"))
    return hits


def test_strip_preserves_property_named_title() -> None:
    schema = {
        "title": "ReportArgs",
        "type": "object",
        "properties": {
            "title": {"title": "Title", "type": "string", "description": "Report title."},
            "ms_path": {"title": "Ms Path", "type": "string"},
        },
        "$defs": {
            "Inner": {
                "title": "Inner",
                "type": "object",
                "properties": {"title": {"title": "Title", "type": "string"}},
            }
        },
    }
    removed = _strip_schema_titles_node(schema)
    assert removed == 5
    assert "title" in schema["properties"]
    assert schema["properties"]["title"] == {"type": "string", "description": "Report title."}
    assert "title" in schema["$defs"]["Inner"]["properties"]
    assert _find_title_keys(schema) == []


def test_all_registered_mcp_tools_have_no_schema_titles_and_keep_annotations() -> None:
    total_tools = 0
    total_bytes = 0
    for srv in (inspect_srv, modify_srv, create_srv):
        tools = asyncio.run(srv.mcp.list_tools())
        assert tools
        for tool in tools:
            total_tools += 1
            hits = _find_title_keys(tool.inputSchema, tool.name)
            assert hits == [], f"Unexpected schema title keys on {tool.name}: {hits}"
            assert tool.annotations is not None
            total_bytes += len(
                json.dumps(tool.model_dump(mode="json", exclude_none=True), separators=(",", ":"))
            )
    assert total_tools == 64
    inspect_tools = {t.name: t for t in asyncio.run(inspect_srv.mcp.list_tools())}
    assert inspect_tools["ms_observation_info"].annotations.title
    # Baseline with titles was ~108.3 KB; stripping titles removes ~12.4 KB.
    assert total_bytes < 97_000, f"Expected stripped schema bytes < 97 KB, got {total_bytes}"
