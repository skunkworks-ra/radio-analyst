"""
Unit tests for ms_create/reduction_log.py — JSONL working-calls ledger.

No CASA required.
"""

from __future__ import annotations

import json

import pytest

from ms_create.reduction_log import _RUN_REGISTRY, run


class TestRunRegistry:
    """The replay registry maps recorded tool names to modules. Every mapped
    module must be importable and expose run(), or render() silently emits a
    broken replay line instead of a runnable call."""

    def test_every_registry_module_imports_and_has_run(self):
        import importlib

        for tool, mod_name in _RUN_REGISTRY.items():
            mod = importlib.import_module(mod_name)
            assert hasattr(mod, "run"), f"{mod_name} (for {tool}) has no run()"

    def test_replayable_pipeline_tools_are_registered(self):
        # Core steps exercised in a real reduction must be replayable, not
        # emitted as MANUAL markers.
        for tool in (
            "ms_initial_bandpass",
            "ms_apply_initial_rflag",
            "ms_apply_rflag",
            "ms_flag_caltable",
        ):
            assert tool in _RUN_REGISTRY


class TestReductionLog:
    def test_append_then_list(self, tmp_path):
        wd = str(tmp_path)
        r1 = run(
            "append",
            wd,
            tool="ms_gaincal",
            params={"field": "3C286", "execute": True},
            rationale="initial phase",
        )
        assert r1["data"]["step_recorded"]["value"] == 1
        r2 = run(
            "append",
            wd,
            tool="ms_bandpass",
            params={"spw": "0", "execute": True},
            rationale="bandpass",
        )
        assert r2["data"]["n_records"]["value"] == 2
        lst = run("list", wd)
        steps = lst["data"]["steps"]
        assert [s["tool"] for s in steps] == ["ms_gaincal", "ms_bandpass"]
        assert steps[0]["rationale"] == "initial phase"

    def test_jsonl_on_disk(self, tmp_path):
        wd = str(tmp_path)
        run(
            "append",
            wd,
            tool="ms_setjy",
            params={"standard": "Perley-Butler 2017", "execute": True},
        )
        log = tmp_path / "reduction_log.jsonl"
        assert log.exists()
        rec = json.loads(log.read_text().splitlines()[0])
        assert rec["tool"] == "ms_setjy"
        assert rec["params"]["standard"] == "Perley-Butler 2017"
        assert rec["step"] == 1

    def test_render_emits_replay(self, tmp_path):
        wd = str(tmp_path)
        run(
            "append",
            wd,
            tool="ms_gaincal",
            params={"field": "3C286", "solint": "int", "execute": True},
            rationale="G0",
        )
        out = run("render", wd)
        assert out["data"]["n_records"]["value"] == 1
        assert len(out["data"]["recipe"]["value"]) == 1
        replay = tmp_path / "reduction_replay.py"
        assert replay.exists()
        text = replay.read_text()
        # Executable form: importlib.import_module('ms_modify.gaincal').run(...)
        assert "importlib.import_module('ms_modify.gaincal').run(" in text
        assert "field='3C286'" in text
        assert "G0" in text  # rationale comment

    def test_render_marks_unmapped_as_manual(self, tmp_path):
        # a ledger written before append refused unknown names still renders
        rec = {"step": 1, "tool": "setjy(manual,pol)", "params": {"polangle_deg": 33}}
        (tmp_path / "reduction_log.jsonl").write_text(json.dumps(rec) + "\n")
        run("render", str(tmp_path))
        text = (tmp_path / "reduction_replay.py").read_text()
        assert "MANUAL STEP" in text
        assert "importlib.import_module" not in text

    def test_list_empty(self, tmp_path):
        out = run("list", str(tmp_path))
        assert out["data"]["n_records"]["value"] == 0
        assert out["data"]["steps"] == []

    def test_unknown_action_raises(self, tmp_path):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError):
            run("frobnicate", str(tmp_path))

    def test_missing_workdir_raises(self, tmp_path):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError):
            run("list", str(tmp_path / "nope"))


class TestAppendRefusesWhatRenderCannotReplay:
    """Run 20261019T050652Z: free-text tool names ('ms_gaincal (G0)', 'ms_applycal x3')
    and prose execute values left 8 of 14 write steps MANUAL in the replay."""

    @pytest.mark.parametrize("tool", ["ms_gaincal (G0)", "ms_applycal x3", "ms_refant", ""])
    def test_unknown_or_read_tool_refused(self, tmp_path, tool):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError, match="not a replayable step"):
            run("append", str(tmp_path), tool=tool, params={"execute": True})
        assert not (tmp_path / "reduction_log.jsonl").exists()

    def test_prose_execute_refused(self, tmp_path):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError, match="literal true/false"):
            run("append", str(tmp_path), tool="ms_gaincal", params={"execute": "script then run"})

    @pytest.mark.parametrize("tool", ["ms_gaincal", "manual"])
    def test_script_required_unless_executed(self, tmp_path, tool):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError, match="script_path is required"):
            run("append", str(tmp_path), tool=tool, params={"execute": False})

    def test_manual_needs_script_even_when_executed(self, tmp_path):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError, match="script_path is required"):
            run("append", str(tmp_path), tool="manual", params={"execute": True})

    def test_set_intents_executed_replays_without_script(self, tmp_path):
        wd = str(tmp_path)
        params = {"ms_path": "/data/x.ms", "workdir": wd, "execute": True}
        run("append", wd, tool="ms_set_intents", params=params)
        run("render", wd)
        text = (tmp_path / "reduction_replay.py").read_text()
        assert "importlib.import_module('ms_modify.intents').run(" in text
        assert "MANUAL STEP" not in text

    def test_missing_script_refused(self, tmp_path):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError, match="does not exist"):
            run("append", str(tmp_path), tool="ms_gaincal", script_path="nope.py")

    def test_script_recorded_with_hash_and_replayed(self, tmp_path):
        import hashlib

        script = tmp_path / "gaincal_G0.py"
        script.write_text("print('G0')\n")
        wd = str(tmp_path)
        run("append", wd, tool="ms_gaincal", params={"execute": False}, script_path="gaincal_G0.py")
        run("append", wd, tool="manual", script_path=str(script), rationale="hand flag")
        rec = json.loads((tmp_path / "reduction_log.jsonl").read_text().splitlines()[0])
        assert rec["script_path"] == str(script.resolve())
        assert rec["script_sha256"] == hashlib.sha256(script.read_bytes()).hexdigest()
        run("render", wd)
        text = (tmp_path / "reduction_replay.py").read_text()
        assert text.count(f"_run_script({str(script.resolve())!r}") == 2
        assert "MANUAL STEP" not in text

    def test_replay_runs_scripts_and_stops_on_a_changed_one(self, tmp_path):
        import subprocess
        import sys

        out = tmp_path / "ran.txt"
        script = tmp_path / "step.py"
        script.write_text(f"open({str(out)!r}, 'a').write('x')\n")
        run("append", str(tmp_path), tool="manual", script_path=str(script))
        run("render", str(tmp_path))
        replay = tmp_path / "reduction_replay.py"
        assert subprocess.run([sys.executable, str(replay)]).returncode == 0
        assert out.read_text() == "x"
        script.write_text("pass\n")
        p = subprocess.run([sys.executable, str(replay)], capture_output=True, text=True)
        assert p.returncode != 0 and "changed since it was recorded" in p.stderr


def test_render_keep_steps_drops_the_rest(tmp_path):
    for n in (1, 2, 3):
        (tmp_path / f"s{n}.py").write_text("pass\n")
        run("append", str(tmp_path), tool="manual", script_path=f"s{n}.py")
    out = run("render", str(tmp_path), keep_steps=[1, 3])
    text = (tmp_path / "reduction_replay.py").read_text()
    assert out["data"]["dropped_steps"]["value"] == [2]
    assert "# step 2: dropped (not in keep_steps)" in text
    assert "s1.py" in text and "s3.py" in text and "s2.py" not in text


def test_stage_log_render_preserves_disjoint_spw_applycal_and_setjy(tmp_path):
    """End-to-end render of stage_log.jsonl preserves multi-band SPW steps in replay."""
    from ms_inspect.util.stage_log import STAGE_LOG_NAME

    ms = tmp_path / "obs.ms"
    ms.mkdir()
    b1 = tmp_path / "band1.G"
    b1.mkdir()
    b2 = tmp_path / "band2.G"
    b2.mkdir()
    entries = [
        {
            "stage": "setjy_polcal",
            "product": str(ms),
            "exists": True,
            "params": {"ms_path": str(ms), "field": "3C286", "spw": "0~7"},
            "measurement": {"field": "3C286", "spw": "0~7"},
        },
        {
            "stage": "setjy_polcal",
            "product": str(ms),
            "exists": True,
            "params": {"ms_path": str(ms), "field": "3C286", "spw": "8~15"},
            "measurement": {"field": "3C286", "spw": "8~15"},
        },
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "params": {"ms_path": str(ms), "field": "T", "spw": "0~7", "gaintable": [str(b1)]},
            "measurement": {"field": "T", "spw": "0~7", "applymode": "calflag"},
        },
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "params": {"ms_path": str(ms), "field": "T", "spw": "8~15", "gaintable": [str(b2)]},
            "measurement": {"field": "T", "spw": "8~15", "applymode": "calflag"},
        },
    ]
    (tmp_path / STAGE_LOG_NAME).write_text("\n".join(json.dumps(e) for e in entries) + "\n")
    out = run("render", str(tmp_path))
    recipe = out["data"]["recipe"]["value"]
    assert [(r["tool"], r["params"]["spw"]) for r in recipe] == [
        ("ms_setjy_polcal", "0~7"),
        ("ms_setjy_polcal", "8~15"),
        ("ms_applycal", "0~7"),
        ("ms_applycal", "8~15"),
    ]
    replay_text = (tmp_path / "reduction_replay.py").read_text()
    assert "spw='0~7'" in replay_text and "spw='8~15'" in replay_text


class TestSpwAwareReplayDedup:
    """CASA-free coverage of SPW-aware stage_log deduplication and replay."""

    @staticmethod
    def _write_stage_log(wd, entries: list[dict]) -> None:
        from ms_inspect.util.stage_log import STAGE_LOG_NAME

        lines = []
        for idx, raw in enumerate(entries):
            rec = {"at": f"2026-12-31T00:00:{idx:02d}Z", "exists": True, **raw}
            lines.append(json.dumps(rec))
        (wd / STAGE_LOG_NAME).write_text("\n".join(lines) + "\n")

    def test_covering_vs_non_covering_spw_dedup_for_setjy_setjy_polcal_and_applycal(self, tmp_path):
        from ms_create import reduction_log

        ms = tmp_path / "obs.ms"
        ms.mkdir()
        g1 = tmp_path / "g1.G"
        g1.mkdir()
        g2 = tmp_path / "g2.G"
        g2.mkdir()

        # 1. Covering: 0~7 followed by 0~15 supersedes 0~7 across setjy, setjy_polcal, applycal.
        wd_cov = tmp_path / "wd_covering"
        wd_cov.mkdir()
        self._write_stage_log(
            wd_cov,
            [
                {
                    "stage": "setjy",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "spw": "0~7", "usescratch": False},
                    "measurement": {"spw": "0~7"},
                },
                {
                    "stage": "setjy",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "spw": "0~15", "usescratch": True},
                    "measurement": {"spw": "0~15"},
                },
                {
                    "stage": "setjy_polcal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "3C286",
                        "spw": "0~7",
                        "polindex_deg": 2,
                    },
                    "measurement": {"field": "3C286", "spw": "0~7"},
                },
                {
                    "stage": "setjy_polcal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "3C286",
                        "spw": "0~15",
                        "polindex_deg": 3,
                    },
                    "measurement": {"field": "3C286", "spw": "0~15"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "T",
                        "spw": "0~7",
                        "gaintable": [str(g1)],
                    },
                    "measurement": {"field": "T", "spw": "0~7", "applymode": "calflag"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "T",
                        "spw": "0~15",
                        "gaintable": [str(g2)],
                    },
                    "measurement": {"field": "T", "spw": "0~15", "applymode": "calflag"},
                },
            ],
        )
        recs_cov = reduction_log.load_effective_records(wd_cov)
        assert [(r["tool"], r["params"]["spw"]) for r in recs_cov] == [
            ("ms_setjy", "0~15"),
            ("ms_setjy_polcal", "0~15"),
            ("ms_applycal", "0~15"),
        ]

        # 2. Non-covering: 0~15 followed by 0~7 MUST keep BOTH across all 3 stages.
        wd_noncov = tmp_path / "wd_noncovering"
        wd_noncov.mkdir()
        self._write_stage_log(
            wd_noncov,
            [
                {
                    "stage": "setjy",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "spw": "0~15", "usescratch": True},
                    "measurement": {"spw": "0~15"},
                },
                {
                    "stage": "setjy",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "spw": "0~7", "usescratch": True},
                    "measurement": {"spw": "0~7"},
                },
                {
                    "stage": "setjy_polcal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "3C286",
                        "spw": "0~15",
                        "polindex_deg": 2,
                    },
                    "measurement": {"field": "3C286", "spw": "0~15"},
                },
                {
                    "stage": "setjy_polcal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "3C286",
                        "spw": "0~7",
                        "polindex_deg": 3,
                    },
                    "measurement": {"field": "3C286", "spw": "0~7"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "T",
                        "spw": "0~15",
                        "gaintable": [str(g1)],
                    },
                    "measurement": {"field": "T", "spw": "0~15", "applymode": "calflag"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "T",
                        "spw": "0~7",
                        "gaintable": [str(g2)],
                    },
                    "measurement": {"field": "T", "spw": "0~7", "applymode": "calflag"},
                },
            ],
        )
        recs_noncov = reduction_log.load_effective_records(wd_noncov)
        assert [(r["tool"], r["params"]["spw"]) for r in recs_noncov] == [
            ("ms_setjy", "0~15"),
            ("ms_setjy", "0~7"),
            ("ms_setjy_polcal", "0~15"),
            ("ms_setjy_polcal", "0~7"),
            ("ms_applycal", "0~15"),
            ("ms_applycal", "0~7"),
        ]

    def test_calonly_spw_retention_disjoint_drop_and_calonly_hi_bounds(self, tmp_path):
        from ms_create import reduction_log

        ms = tmp_path / "obs.ms"
        ms.mkdir()
        b1 = tmp_path / "b1.G"
        b1.mkdir()
        b2 = tmp_path / "b2.G"
        b2.mkdir()
        full_g = tmp_path / "full.G"
        full_g.mkdir()

        def _ap(spw: str, gt, mode: str) -> dict:
            return {
                "stage": "applycal",
                "product": str(ms),
                "params": {
                    "ms_path": str(ms),
                    "field": "T",
                    "spw": spw,
                    "gaintable": [str(gt)],
                    "applymode": mode,
                },
                "measurement": {"field": "T", "spw": spw, "applymode": mode},
            }

        # 1. calonly(0~7) -> disjoint calflag(8~15) -> overlapping rflag(2~5) -> covering calflag(0~15):
        #    calonly_hi ignores disjoint calflag(8~15) and sees overlapping rflag(2~5) before 0~15 -> RETAINED.
        wd_keep = tmp_path / "calonly_keep"
        wd_keep.mkdir()
        self._write_stage_log(
            wd_keep,
            [
                _ap("0~7", b1, "calonly"),
                _ap("8~15", b2, "calflag"),
                {
                    "stage": "rflag",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "T",
                        "spw": "2~5",
                        "datacolumn": "corrected",
                    },
                    "measurement": {"field": "T", "spw": "2~5"},
                },
                _ap("0~15", full_g, "calflag"),
            ],
        )
        recs_keep = reduction_log.load_effective_records(wd_keep)
        assert [
            (r["tool"], r["params"]["spw"], r["params"].get("applymode")) for r in recs_keep
        ] == [
            ("ms_applycal", "0~7", "calonly"),
            ("ms_applycal", "8~15", "calflag"),
            ("ms_apply_rflag", "2~5", None),
            ("ms_applycal", "0~15", "calflag"),
        ]

        # 2. calonly(0~7) -> disjoint rflag(8~15) -> covering calflag(0~15): DROPPED.
        wd_disj = tmp_path / "calonly_disjoint_consumer"
        wd_disj.mkdir()
        self._write_stage_log(
            wd_disj,
            [
                _ap("0~7", b1, "calonly"),
                {
                    "stage": "rflag",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "T",
                        "spw": "8~15",
                        "datacolumn": "corrected",
                    },
                    "measurement": {"field": "T", "spw": "8~15"},
                },
                _ap("0~15", full_g, "calflag"),
            ],
        )
        recs_disj = reduction_log.load_effective_records(wd_disj)
        assert [(r["tool"], r["params"]["spw"]) for r in recs_disj] == [
            ("ms_apply_rflag", "8~15"),
            ("ms_applycal", "0~15"),
        ]

        # 3. calonly(0~7) -> covering calflag(0~15) -> overlapping rflag(0~7):
        #    calonly_hi stops at covering calflag(0~15), so no consumer before overwrite -> DROPPED.
        wd_after = tmp_path / "calonly_consumer_after_cover"
        wd_after.mkdir()
        self._write_stage_log(
            wd_after,
            [
                _ap("0~7", b1, "calonly"),
                _ap("0~15", full_g, "calflag"),
                {
                    "stage": "rflag",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "T",
                        "spw": "0~7",
                        "datacolumn": "corrected",
                    },
                    "measurement": {"field": "T", "spw": "0~7"},
                },
            ],
        )
        recs_after = reduction_log.load_effective_records(wd_after)
        assert [(r["tool"], r["params"]["spw"]) for r in recs_after] == [
            ("ms_applycal", "0~15"),
            ("ms_apply_rflag", "0~7"),
        ]

    def test_forward_pass_duplicate_collapse_across_disjoint_spws_without_eviction(self, tmp_path):
        from ms_create import reduction_log

        ms = tmp_path / "obs.ms"
        ms.mkdir()
        b1 = tmp_path / "b1.G"
        b1.mkdir()
        b2 = tmp_path / "b2.G"
        b2.mkdir()
        wd = tmp_path / "wd_fwd"
        wd.mkdir()
        img = wd / "src.image"
        img.mkdir()

        def _ap(spw: str, gt) -> dict:
            return {
                "stage": "applycal",
                "product": str(ms),
                "params": {
                    "ms_path": str(ms),
                    "field": "T",
                    "spw": spw,
                    "gaintable": [str(gt)],
                },
                "measurement": {"field": "T", "spw": spw, "applymode": "calflag"},
            }

        self._write_stage_log(
            wd,
            [
                _ap("0~7", b1),
                _ap("8~15", b2),
                {
                    "stage": "tclean",
                    "product": str(img),
                    "params": {
                        "ms_path": str(ms),
                        "field": "T",
                        "imagename": str(wd / "src"),
                        "savemodel": "modelcolumn",
                    },
                },
                # Equivalent SPW list for 0~7 collapses WITHOUT evicting 8~15.
                _ap("0,1,2,3,4,5,6,7", b1),
                # Equivalent SPW list for 8~15 ALSO collapses, proving 8~15 stayed active.
                _ap("8,9,10,11,12,13,14,15", b2),
            ],
        )
        recs = reduction_log.load_effective_records(wd)
        assert [(r["tool"], r["params"].get("spw")) for r in recs] == [
            ("ms_applycal", "0~7"),
            ("ms_applycal", "8~15"),
            ("ms_tclean", None),
        ]

    def test_group_spw_sel_edge_cases_and_malformed_spw_fail_safe(self, tmp_path):
        from ms_create import reduction_log

        # 1. postcal_flag keep_spw / drop_spw combinations.
        assert (
            reduction_log._group_spw_sel(
                [{"stage": "postcal_flag", "params": {"keep_spw": "2~5", "drop_spw": "6,7"}}]
            )
            == "2~7"
        )
        assert (
            reduction_log._group_spw_sel(
                [{"stage": "postcal_flag", "params": {"keep_spw": "2~5", "drop_spw": ""}}]
            )
            == "2~5"
        )
        assert (
            reduction_log._group_spw_sel(
                [{"stage": "postcal_flag", "params": {"keep_spw": "*", "drop_spw": "6"}}]
            )
            == ""
        )
        assert (
            reduction_log._group_spw_sel(
                [{"stage": "postcal_flag", "params": {"keep_spw": "", "drop_spw": "6"}}]
            )
            == ""
        )
        assert (
            reduction_log._group_spw_sel(
                [{"stage": "postcal_flag", "params": {"keep_spw": 42, "drop_spw": "6"}}]
            )
            is None
        )

        # 2. initial_bandpass all_spw.
        assert (
            reduction_log._group_spw_sel(
                [{"stage": "initial_bandpass", "params": {"all_spw": "2,3,4"}}]
            )
            == "2~4"
        )
        assert (
            reduction_log._group_spw_sel(
                [{"stage": "initial_bandpass", "params": {"all_spw": "*"}}]
            )
            == ""
        )
        assert (
            reduction_log._group_spw_sel([{"stage": "initial_bandpass", "params": {"all_spw": 42}}])
            is None
        )

        # 3. Blank measurement["spw"] falls back to params["spw"]; legacy entries without spw -> "".
        assert (
            reduction_log._group_spw_sel(
                [
                    {
                        "stage": "applycal",
                        "measurement": {"spw": "   "},
                        "params": {"spw": "2,3,4"},
                    }
                ]
            )
            == "2~4"
        )
        assert (
            reduction_log._group_spw_sel(
                [{"stage": "applycal", "measurement": {"field": "T"}, "params": {"field": "T"}}]
            )
            == ""
        )

        # 4. Malformed non-string spw=42 returns None (fail-safe sentinel).
        assert (
            reduction_log._group_spw_sel(
                [{"stage": "applycal", "measurement": {"spw": 42}, "params": {"spw": 42}}]
            )
            is None
        )

        # 5. End-to-end load_effective_records: malformed spw=42 never drops or forward-collapses.
        ms = tmp_path / "obs.ms"
        ms.mkdir()
        g1 = tmp_path / "g1.G"
        g1.mkdir()
        wd = tmp_path / "wd_malformed"
        wd.mkdir()
        img = wd / "src.image"
        img.mkdir()

        self._write_stage_log(
            wd,
            [
                {
                    "stage": "setjy",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "spw": "0~7", "usescratch": True},
                    "measurement": {"spw": "0~7"},
                },
                {
                    "stage": "setjy",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "spw": 42, "usescratch": True},
                    "measurement": {"spw": 42},
                },
                {
                    "stage": "setjy_polcal",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "field": "3C286", "spw": "0~7"},
                    "measurement": {"field": "3C286", "spw": "0~7"},
                },
                {
                    "stage": "setjy_polcal",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "field": "3C286", "spw": 42},
                    "measurement": {"field": "3C286", "spw": 42},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "T",
                        "spw": 42,
                        "gaintable": [str(g1)],
                    },
                    "measurement": {"field": "T", "spw": 42, "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(img),
                    "params": {
                        "ms_path": str(ms),
                        "field": "T",
                        "imagename": str(wd / "src"),
                        "savemodel": "modelcolumn",
                    },
                },
                # Identical malformed spw=42 applycal after tclean MUST NOT forward-collapse!
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "T",
                        "spw": 42,
                        "gaintable": [str(g1)],
                    },
                    "measurement": {"field": "T", "spw": 42, "applymode": "calflag"},
                },
            ],
        )
        recs = reduction_log.load_effective_records(wd)
        assert [r["tool"] for r in recs] == [
            "ms_setjy",
            "ms_setjy",
            "ms_setjy_polcal",
            "ms_setjy_polcal",
            "ms_applycal",
            "ms_tclean",
            "ms_applycal",
        ]
