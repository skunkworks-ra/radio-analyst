"""Unit tests for stage_bundles.py and harness_files.py invariants (no CASA required)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ms_inspect.util.harness_files import STAGE_SPECS, render_harness_files
from ms_inspect.util.stage_bundles import (
    BUNDLE_NAMES,
    check_stage_bundles,
    slice_sections,
    verify_bundle_tool_grants,
    write_stage_bundles,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# slice_sections 1-to-1 prefix matching
# ---------------------------------------------------------------------------


class TestSliceSections:
    def test_valid_one_to_one_with_prefix_neighbors(self):
        md = (
            "# Title\n\n"
            "## Step 0 — First\nbody 0\n\n"
            "## Step 0.5 — Half\nbody 0.5\n\n"
            "## Step 4 -- Main\nbody 4\n\n"
            "## Step 4b -- Recovery\nbody 4b\n"
        )
        out = slice_sections(md, ("## Step 0 ", "## Step 0.5 ", "## Step 4 ", "## Step 4b "))
        assert "body 0" in out
        assert "body 0.5" in out
        assert "body 4" in out
        assert "body 4b" in out

    def test_raises_when_prefix_matches_multiple_headings(self):
        md = "## Step 1 -- Alpha\nfoo\n\n## Step 10 -- Beta\nbar\n"
        with pytest.raises(ValueError, match="matched multiple headings"):
            slice_sections(md, ("## Step 1",))

    def test_raises_when_multiple_prefixes_match_same_heading(self):
        md = "## Step 1 -- Alpha\nfoo\n"
        with pytest.raises(ValueError, match="matched multiple prefixes"):
            slice_sections(md, ("## Step 1", "## Step 1 -- Alpha"))

    def test_raises_on_duplicate_identical_prefix(self):
        md = "## Step 1 -- Alpha\nfoo\n"
        with pytest.raises(ValueError, match="matched multiple prefixes"):
            slice_sections(md, ("## Step 1 ", "## Step 1 "))

    def test_raises_on_missing_prefix(self):
        md = "## Step 1 -- Alpha\nfoo\n"
        with pytest.raises(ValueError, match="Missing expected section headings"):
            slice_sections(md, ("## Step 1 ", "## Step 2 "))


# ---------------------------------------------------------------------------
# Deferred files, orphan bundles, and symlinked bundles
# ---------------------------------------------------------------------------


def _clone_bundle_fixture(tmp_path: Path) -> Path:
    """Create a minimal repo tree in tmp_path sharing real servers, commands, and skills."""
    for rel in (
        "src/ms_inspect/server.py",
        "src/ms_modify/server.py",
        "src/ms_create/server.py",
    ):
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / rel, dst)
    shutil.copytree(REPO_ROOT / ".claude" / "commands", tmp_path / ".claude" / "commands")
    shutil.copytree(
        REPO_ROOT / ".claude" / "skills" / "radio-interferometry",
        tmp_path / ".claude" / "skills" / "radio-interferometry",
    )
    write_stage_bundles(tmp_path)
    return tmp_path


class TestStageBundleInvariants:
    def test_missing_deferred_skill_file_fails_loudly(self, tmp_path: Path):
        root = _clone_bundle_fixture(tmp_path)
        deferred = root / ".claude" / "skills" / "radio-interferometry" / "07b-gaincal-recovery.md"
        deferred.unlink()

        problems = verify_bundle_tool_grants({"calibrate": "## Clean\n"}, root)
        assert any(
            "Missing deferred skill file for calibrate" in p and "07b-gaincal-recovery.md" in p
            for p in problems
        ), problems

    def test_ungranted_tool_in_deferred_file_is_caught(self, tmp_path: Path):
        root = _clone_bundle_fixture(tmp_path)
        deferred = root / ".claude" / "skills" / "radio-interferometry" / "09b-polcal-reference.md"
        # ms_tclean is not granted to polcal.md
        deferred.write_text(
            deferred.read_text(encoding="utf-8") + "\nCall `ms_tclean` here.\n",
            encoding="utf-8",
        )

        problems = verify_bundle_tool_grants({"polcal": "## Clean\n"}, root)
        assert any(
            "09b-polcal-reference.md (deferred from polcal)" in p and "ms_tclean" in p
            for p in problems
        ), problems

    def test_orphan_markdown_bundle_rejected_and_non_md_ignored(self, tmp_path: Path):
        root = _clone_bundle_fixture(tmp_path)
        bundles_dir = root / ".claude" / "skills" / "radio-interferometry" / "bundles"
        (bundles_dir / "notes.txt").write_text("ignored non-md\n", encoding="utf-8")
        assert check_stage_bundles(root) == []

        orphan = bundles_dir / "legacy_stage.md"
        orphan.write_text("# Orphan\n", encoding="utf-8")
        problems = check_stage_bundles(root)
        assert any("Orphan bundle file" in p and "legacy_stage.md" in p for p in problems), problems

    def test_symlinked_bundle_rejected_and_replaced_on_write(self, tmp_path: Path):
        root = _clone_bundle_fixture(tmp_path)
        bundles_dir = root / ".claude" / "skills" / "radio-interferometry" / "bundles"
        target = tmp_path / "external_image.md"
        image_bundle = bundles_dir / "image.md"
        target.write_text(image_bundle.read_text(encoding="utf-8"), encoding="utf-8")
        image_bundle.unlink()
        image_bundle.symlink_to(target)

        problems = check_stage_bundles(root)
        assert any("Missing or symlinked bundle file" in p for p in problems), problems

        write_stage_bundles(root)
        assert image_bundle.is_file() and not image_bundle.is_symlink()
        assert check_stage_bundles(root) == []

    def test_image_cube_is_clean_addendum_without_duplication_or_dangling_refs(self):
        bundles_dir = REPO_ROOT / ".claude" / "skills" / "radio-interferometry" / "bundles"
        cube_text = (bundles_dir / "image_cube.md").read_text(encoding="utf-8")

        assert set(p.stem for p in bundles_dir.glob("*.md")) == set(BUNDLE_NAMES)
        assert "Addendum to `bundles/image.md`" in cube_text
        assert "## Polarization frequency cubes (IQUV)" in cube_text
        for duplicated in (
            "## Core operating principle",
            "## Running generated scripts",
            "## Placeholder reference",
            "## Step 0 ",
            "## Step 3 ",
            "## Step 4 ",
            "## Step 5 ",
            "## Step 6 ",
            "## Step 7 ",
        ):
            assert duplicated not in cube_text
        for dangling in ("Step 9", "T.nsigma", "T.gates"):
            assert dangling not in cube_text
        assert "\u2014" not in cube_text and "\u2013" not in cube_text


# ---------------------------------------------------------------------------
# harness_files handoff templates and image.md tool grants
# ---------------------------------------------------------------------------


class TestHarnessHandoffSpecs:
    def test_import_and_image_handoff_lines_and_scan_list_removed(self):
        import_lines = "\n".join(STAGE_SPECS["import"].extra_handoff_lines)
        assert '"none" ONLY on hard stop' in import_lines
        assert "never 'all' or pre-split IDs" in import_lines

        assert STAGE_SPECS["image"].extra_handoff_lines == (
            "peeled_ms_path: <abs path to target_peeled.ms, or none>",
        )

        rendered = render_harness_files(REPO_ROOT)
        for rel in (
            Path("agents/import-stage.md"),
            Path(".opencode/agents/import-stage.md"),
        ):
            assert '"none" ONLY on hard stop' in rendered[rel]

        for rel in (
            Path("agents/image-stage.md"),
            Path(".opencode/agents/image-stage.md"),
        ):
            assert "peeled_ms_path: <abs path to target_peeled.ms, or none>" in rendered[rel]
            assert "ms_scan_list" not in rendered[rel]
