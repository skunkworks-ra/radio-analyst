"""
Unit tests for replay ledger deduplication, flag backups, preflag retries, and audit hook.

Covers:
1. ms_set_intents TOOL_NAME, next_script_path, and reduction_log deduplication.
2. Dependency-aware stage_log deduplication and scriptless tools in reduction_log.
3. Versioned flag backups, script-collision guards, applycal flagbackup=True,
   preflag retry idempotency, and workflow_status missing-calibrators.ms recovery.
4. Audit hook subagent window isolation and OpenCode transcript support
   (both `opencode export` JSON and `opencode run --format json` JSONL).
"""

from __future__ import annotations

import ast
import json
import sys
import types
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from ms_create import audit_hook, reduction_log
from ms_inspect.exceptions import ComputationError
from ms_inspect.tools import workflow_status
from ms_inspect.util.stage_log import STAGE_LOG_NAME, read_stage_log
from ms_modify import (
    applycal,
    casa_task,
    casa_tool,
    debug_mode,
    flag_caltable,
    flag_data,
    initial_rflag,
    intents,
    pathguard,
    postcal_flag,
    preflag,
    rflag,
    server,
    setjy_polcal,
)


def _make_ms(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "table.info").write_text("Type = Measurement Set\n")
    return path


def _make_caltable(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "table.info").write_text("Type = Calibration\n")
    return path


def _append_stage_entries(wd: Path, entries: list[dict[str, Any]]) -> None:
    log_file = wd / STAGE_LOG_NAME
    with log_file.open("a") as fh:
        for idx, raw in enumerate(entries):
            rec = {
                "at": f"2026-11-16T00:00:{idx:02d}Z",
                "exists": True,
                **raw,
            }
            fh.write(json.dumps(rec) + "\n")


@contextmanager
def _fake_casatasks_module(**funcs: Any):
    mod = types.ModuleType("casatasks")
    for name, fn in funcs.items():
        setattr(mod, name, fn)
    prev = sys.modules.get("casatasks")
    sys.modules["casatasks"] = mod
    try:
        yield mod
    finally:
        if prev is None:
            sys.modules.pop("casatasks", None)
        else:
            sys.modules["casatasks"] = prev


# ---------------------------------------------------------------------------
# 1. ms_set_intents + pathguard helpers
# ---------------------------------------------------------------------------


class TestSetIntentsAndPathguard:
    def test_intents_tool_name_and_next_script_path(self, tmp_path, monkeypatch):
        assert intents.TOOL_NAME == "ms_set_intents"

        ms = _make_ms(tmp_path / "obs.ms")
        wd = tmp_path / "work"
        wd.mkdir()

        class _FakeMsmd:
            def fieldnames(self):
                return ["3C286", "TARGET"]

            def phasecenter(self, fid):
                return {"m0": {"value": 0.5 + fid * 0.1}, "m1": {"value": 0.2}}

            def intentsforfield(self, _fid):
                return []

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        class _FakeSpwTb:
            def getcell(self, _col, _row):
                return [1.4e9, 1.5e9]

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        monkeypatch.setattr(intents, "open_msmd", lambda _p: _FakeMsmd())
        monkeypatch.setattr(intents, "open_table", lambda _p, **_k: _FakeSpwTb())
        monkeypatch.setattr(intents, "vla_cone_search", lambda *_a, **_k: None)

        r1 = intents.set_intents(str(ms), execute=False, workdir=str(wd))
        r2 = intents.set_intents(str(ms), execute=False, workdir=str(wd))

        assert r1["tool"] == "ms_set_intents"
        assert r1["data"]["script_path"] == str(wd / "set_intents.py")
        assert r2["data"]["script_path"] == str(wd / "set_intents_2.py")
        assert (wd / "set_intents.py").is_file()
        assert (wd / "set_intents_2.py").is_file()

    def test_set_intents_deduplicated_in_reduction_log(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        ms = _make_ms(wd / "obs.ms")

        _append_stage_entries(
            wd,
            [
                {
                    "stage": "intents",
                    "product": "obs.ms",
                    "params": {"ms_path": "obs.ms", "workdir": str(wd)},
                },
                {
                    "stage": "set_intents",
                    "product": "",
                    "params": {
                        "ms_path": str(ms),
                        "workdir": str(wd),
                        "pol_leakage_fields": ["J1822-0938"],
                    },
                },
            ],
        )

        recs = reduction_log.load_effective_records(wd)
        assert len(recs) == 1
        assert recs[0]["tool"] == "ms_set_intents"
        assert recs[0]["params"]["pol_leakage_fields"] == ["J1822-0938"]
        assert recs[0]["params"]["execute"] is True

    def test_next_flag_version_checks_list_and_flags_dir(self, tmp_path):
        ms = _make_ms(tmp_path / "cal.ms")
        assert pathguard.next_flag_version(str(ms), "before_rflag") == "before_rflag"

        fv = tmp_path / "cal.ms.flagversions"
        fv.mkdir()
        (fv / "FLAG_VERSION_LIST").write_text("before_rflag : initial backup\n")
        assert pathguard.next_flag_version(str(ms), "before_rflag") == "before_rflag_2"

        (fv / "flags.before_rflag_2").mkdir()
        assert pathguard.next_flag_version(str(ms), "before_rflag") == "before_rflag_3"


# ---------------------------------------------------------------------------
# 2. Dependency-aware deduplication & scriptless tools in reduction_log
# ---------------------------------------------------------------------------


class TestReductionLogDeduplication:
    def test_casa_tool_dict_and_list_args_and_subtable_parent_ms(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        src_ms = _make_ms(tmp_path / "raw.ms")
        cal_ms = _make_ms(wd / "calibrators.ms")

        grp_dict = [
            {
                "stage": "ms_casa_tool",
                "product": str(wd / "copy1.tab"),
                "params": {
                    "tool": "table",
                    "calls": [{"method": "open", "args": {"tablename": f"{cal_ms}/STATE"}}],
                },
            }
        ]
        grp_list = [
            {
                "stage": "ms_casa_tool",
                "product": str(wd / "copy2.tab"),
                "params": {
                    "tool": "table",
                    "calls": [{"method": "open", "args": [f"{cal_ms}/ANTENNA"]}],
                },
            }
        ]
        t_dict = reduction_log._group_ms_targets(grp_dict, wd)
        t_list = reduction_log._group_ms_targets(grp_list, wd)
        assert str(cal_ms.resolve()) in t_dict
        assert f"{cal_ms.resolve()}/STATE" in t_dict
        assert str(cal_ms.resolve()) in t_list
        assert f"{cal_ms.resolve()}/ANTENNA" in t_list

        # Recreating calibrators.ms via preflag retry wipes earlier subtable copy on calibrators.ms
        _append_stage_entries(
            wd,
            [
                {
                    "stage": "preflag",
                    "product": str(src_ms),
                    "params": {"ms_path": str(src_ms), "workdir": str(wd), "cal_fields": "0"},
                },
                {
                    "stage": "preflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(src_ms), "workdir": str(wd), "cal_fields": "0"},
                },
                grp_dict[0],
                {
                    "stage": "preflag",
                    "product": str(src_ms),
                    "params": {"ms_path": str(src_ms), "workdir": str(wd), "cal_fields": "0,1"},
                },
                {
                    "stage": "preflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(src_ms), "workdir": str(wd), "cal_fields": "0,1"},
                },
            ],
        )
        recs = reduction_log.load_effective_records(wd)
        assert [r["tool"] for r in recs] == ["ms_apply_preflag"]
        assert recs[0]["params"]["cal_fields"] == "0,1"

    def test_subset_solve_and_casa_task_caltable_deduplication(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        cal_ms = _make_ms(wd / "calibrators.ms")

        _append_stage_entries(
            wd,
            [
                # Partial priorcals crash (only 2 tables) superseded by 3-table priorcals
                {
                    "stage": "priorcals",
                    "product": "gain_curves.gc",
                    "params": {"ms_path": str(cal_ms), "workdir": str(wd)},
                },
                {
                    "stage": "priorcals",
                    "product": "opacities.opac",
                    "params": {"ms_path": str(cal_ms), "workdir": str(wd)},
                },
                {
                    "stage": "priorcals",
                    "product": str(wd / "gain_curves.gc"),
                    "params": {"ms_path": str(cal_ms), "workdir": str(wd), "debug": False},
                },
                {
                    "stage": "priorcals",
                    "product": str(wd / "opacities.opac"),
                    "params": {"ms_path": str(cal_ms), "workdir": str(wd), "debug": False},
                },
                {
                    "stage": "priorcals",
                    "product": str(wd / "requantizer.rq"),
                    "params": {"ms_path": str(cal_ms), "workdir": str(wd), "debug": False},
                },
                # Superseded caltable-producing ms_casa_task:gencal
                {
                    "stage": "ms_casa_task:gencal",
                    "product": "antpos.cal",
                    "params": {
                        "task": "gencal",
                        "params": {
                            "vis": str(cal_ms),
                            "caltable": "antpos.cal",
                            "caltype": "antpos",
                        },
                        "workdir": str(wd),
                    },
                },
                {
                    "stage": "ms_casa_task:gencal",
                    "product": str(wd / "antpos.cal"),
                    "params": {
                        "task": "gencal",
                        "params": {
                            "vis": str(cal_ms),
                            "caltable": str(wd / "antpos.cal"),
                            "caltype": "antpos",
                            "parameter": [0.01],
                        },
                        "workdir": str(wd),
                    },
                },
            ],
        )

        recs = reduction_log.load_effective_records(wd)
        assert [r["tool"] for r in recs] == ["ms_generate_priorcals", "ms_casa_task"]
        assert len(recs[0]["outputs"]["products"]) == 3
        assert recs[1]["params"]["params"]["parameter"] == [0.01]

    def test_tclean_deduplicates_hogbom_to_mtmfs_on_canonical_imagename(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        ms = _make_ms(wd / "target.ms")

        _append_stage_entries(
            wd,
            [
                {
                    "stage": "tclean",
                    "product": str(wd / "target_cont.image"),
                    "params": {
                        "ms_path": str(ms),
                        "imagename": "target_cont",
                        "deconvolver": "hogbom",
                        "savemodel": "none",
                        "workdir": str(wd),
                    },
                },
                {
                    "stage": "tclean",
                    "product": str(wd / "target_cont.image.tt0"),
                    "params": {
                        "ms_path": str(ms),
                        "imagename": str(wd / "target_cont"),
                        "deconvolver": "mtmfs",
                        "nterms": 2,
                        "savemodel": "modelcolumn",
                        "workdir": str(wd),
                    },
                },
            ],
        )

        recs = reduction_log.load_effective_records(wd)
        assert len(recs) == 1
        assert recs[0]["params"]["deconvolver"] == "mtmfs"

    def test_setjy_and_setjy_polcal_deduplication(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        cal_ms = _make_ms(wd / "calibrators.ms")

        _append_stage_entries(
            wd,
            [
                # First setjy (usescratch=False) immediately superseded by usescratch=True
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": "calibrators.ms",
                        "workdir": str(wd),
                        "usescratch": False,
                        "exclude_fields": "3C286",
                    },
                },
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": str(cal_ms),
                        "workdir": str(wd),
                        "usescratch": True,
                        "exclude_fields": "3C286",
                    },
                },
                # First setjy_polcal superseded by second setjy_polcal before polcal runs
                {
                    "stage": "setjy_polcal",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C286", "polindex_deg": 2},
                },
                {
                    "stage": "setjy_polcal",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C286", "polindex_deg": 3},
                },
                # MODEL_DATA consumer
                {
                    "stage": "polcal",
                    "product": str(wd / "Df0.D"),
                    "params": {"ms_path": str(cal_ms), "field": "3C286", "caltable": "Df0.D"},
                },
                # Later setjy_polcal after MODEL_DATA consumer: both 2nd and 3rd must survive
                {
                    "stage": "setjy_polcal",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C286", "polindex_deg": 4},
                },
            ],
        )

        recs = reduction_log.load_effective_records(wd)
        assert [r["tool"] for r in recs] == [
            "ms_setjy",
            "ms_setjy_polcal",
            "ms_polcal",
            "ms_setjy_polcal",
        ]
        assert recs[0]["params"]["usescratch"] is True
        assert recs[1]["params"]["polindex_deg"] == 3
        assert recs[3]["params"]["polindex_deg"] == 4

    def test_corrected_consumer_and_applycal_retention_scenarios(self, tmp_path):
        # Scenario A: Solve 1 -> applycal -> tclean(savemodel='none') + gencal -> Solve 2 -> applycal
        # Neither tclean(savemodel='none') nor gencal is a CORRECTED_DATA mutator, so Solve 1 and
        # the first applycal are dropped.
        wd_a = tmp_path / "work_a"
        wd_a.mkdir()
        ms_a = _make_ms(wd_a / "target.ms")
        _append_stage_entries(
            wd_a,
            [
                {
                    "stage": "gaincal",
                    "product": "gain.G",
                    "params": {"ms_path": str(ms_a), "caltable": "gain.G", "solint": "60s"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms_a),
                    "params": {
                        "ms_path": str(ms_a),
                        "field": "TARGET",
                        "gaintable": ["gain.G"],
                    },
                },
                {
                    "stage": "tclean",
                    "product": str(wd_a / "check.image"),
                    "params": {
                        "ms_path": str(ms_a),
                        "imagename": "check",
                        "savemodel": "none",
                    },
                },
                {
                    "stage": "ms_casa_task:gencal",
                    "product": str(wd_a / "antpos.cal"),
                    "params": {
                        "task": "gencal",
                        "params": {"vis": str(ms_a), "caltable": str(wd_a / "antpos.cal")},
                        "workdir": str(wd_a),
                    },
                },
                {
                    "stage": "gaincal",
                    "product": str(wd_a / "gain.G"),
                    "params": {
                        "ms_path": str(ms_a),
                        "caltable": str(wd_a / "gain.G"),
                        "solint": "inf",
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(ms_a),
                    "params": {
                        "ms_path": str(ms_a),
                        "field": "TARGET",
                        "gaintable": [str(wd_a / "gain.G")],
                    },
                },
            ],
        )
        recs_a = reduction_log.load_effective_records(wd_a)
        gaincals_a = [r for r in recs_a if r["tool"] == "ms_gaincal"]
        applycals_a = [r for r in recs_a if r["tool"] == "ms_applycal"]
        assert len(gaincals_a) == 1 and gaincals_a[0]["params"]["solint"] == "inf"
        assert len(applycals_a) == 1

        # Scenario B: Selfcal (applycal -> tclean(savemodel='modelcolumn') -> gaincal(selfcal.G) -> applycal)
        wd_b = tmp_path / "work_b"
        wd_b.mkdir()
        ms_b = _make_ms(wd_b / "target.ms")
        _append_stage_entries(
            wd_b,
            [
                {
                    "stage": "applycal",
                    "product": str(ms_b),
                    "params": {"ms_path": str(ms_b), "field": "TARGET", "gaintable": ["flux.G"]},
                },
                {
                    "stage": "tclean",
                    "product": str(wd_b / "pass1.image"),
                    "params": {
                        "ms_path": str(ms_b),
                        "imagename": "pass1",
                        "savemodel": "modelcolumn",
                    },
                },
                {
                    "stage": "gaincal",
                    "product": str(wd_b / "selfcal1.G"),
                    "params": {"ms_path": str(ms_b), "caltable": "selfcal1.G", "field": "TARGET"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms_b),
                    "params": {
                        "ms_path": str(ms_b),
                        "field": "TARGET",
                        "gaintable": ["flux.G", "selfcal1.G"],
                    },
                },
            ],
        )
        recs_b = reduction_log.load_effective_records(wd_b)
        assert [r["tool"] for r in recs_b] == [
            "ms_applycal",
            "ms_tclean",
            "ms_gaincal",
            "ms_applycal",
        ]

        # Scenario C: Stokes IQUV (7a applycal -> polcal -> 5a applycal on same (ms, field))
        wd_c = tmp_path / "work_c"
        wd_c.mkdir()
        cal_c = _make_ms(wd_c / "calibrators.ms")
        _append_stage_entries(
            wd_c,
            [
                # Back-to-back retry of 7a before polcal: first 7a dropped, second 7a kept!
                {
                    "stage": "applycal",
                    "product": str(cal_c),
                    "params": {
                        "ms_path": str(cal_c),
                        "field": "3C286",
                        "gaintable": ["K0.K", "BP.B", "G.flux"],
                        "applymode": "calonly",
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(cal_c),
                    "params": {
                        "ms_path": str(cal_c),
                        "field": "3C286",
                        "gaintable": ["K0.K", "BP.B", "G.flux"],
                        "applymode": "calflag",
                    },
                },
                {
                    "stage": "polcal",
                    "product": str(wd_c / "Df.D"),
                    "params": {"ms_path": str(cal_c), "field": "3C286", "caltable": "Df.D"},
                },
                {
                    "stage": "applycal",
                    "product": str(cal_c),
                    "params": {
                        "ms_path": str(cal_c),
                        "field": "3C286",
                        "gaintable": ["K0.K", "BP.B", "G.flux", "Df.D"],
                        "applymode": "calflag",
                    },
                },
            ],
        )
        recs_c = reduction_log.load_effective_records(wd_c)
        assert [r["tool"] for r in recs_c] == ["ms_applycal", "ms_polcal", "ms_applycal"]
        assert recs_c[0]["params"]["applymode"] == "calflag"
        assert len(recs_c[0]["params"]["gaintable"]) == 3
        assert len(recs_c[2]["params"]["gaintable"]) == 4

    def test_flag_caltable_filtering_and_external_preservation(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        ms = _make_ms(wd / "cal.ms")

        _append_stage_entries(
            wd,
            [
                # External caltable (no solve in stage_log): preserved!
                {
                    "stage": "flag_caltable",
                    "product": str(wd / "external.G"),
                    "params": {"caltable_path": "external.G", "mode": None},
                    "measurement": {"mode": "rflag"},
                },
                # Solve 1 -> flag_caltable -> Solve 2 (unconsumed): Solve 1 + flag 1 dropped!
                {
                    "stage": "bandpass",
                    "product": str(wd / "BP.B"),
                    "params": {"ms_path": str(ms), "caltable": "BP.B", "solint": "60s"},
                },
                {
                    "stage": "flag_caltable",
                    "product": str(wd / "BP.B"),
                    "params": {"caltable_path": "BP.B", "mode": None, "sigma": 4.0},
                    "measurement": {"mode": "tfcrop"},
                },
                {
                    "stage": "bandpass",
                    "product": str(wd / "BP.B"),
                    "params": {"ms_path": str(ms), "caltable": "BP.B", "solint": "inf"},
                },
                # Two auto-routed flag_caltable calls (params['mode'] is None) + one manual flag
                {
                    "stage": "flag_caltable",
                    "product": str(wd / "BP.B"),
                    "params": {"caltable_path": "BP.B", "mode": None, "sigma": 5.0},
                    "measurement": {"mode": "tfcrop"},
                },
                {
                    "stage": "flag_caltable",
                    "product": str(wd / "BP.B"),
                    "params": {"caltable_path": "BP.B", "mode": None, "sigma": 6.0},
                    "measurement": {"mode": "tfcrop"},
                },
                {
                    "stage": "flag_caltable",
                    "product": str(wd / "BP.B"),
                    "params": {
                        "caltable_path": "BP.B",
                        "mode": "manual",
                        "antenna": "ea05",
                        "reason": "dead ant",
                    },
                    "measurement": {"mode": "manual"},
                },
            ],
        )

        recs = reduction_log.load_effective_records(wd)
        assert [r["tool"] for r in recs] == [
            "ms_flag_caltable",  # external.G
            "ms_bandpass",  # BP.B (solint='inf')
            "ms_flag_caltable",  # BP.B auto (sigma=6.0)
            "ms_flag_caltable",  # BP.B manual
        ]
        assert recs[0]["params"]["caltable_path"] == "external.G"
        assert recs[1]["params"]["solint"] == "inf"
        assert recs[2]["params"]["sigma"] == 6.0
        assert recs[3]["params"]["mode"] == "manual"

    def test_scriptless_tools_never_require_or_emit_execute(self, tmp_path):
        assert reduction_log._run_supports_execute("ms_casa_tool") is False
        assert reduction_log._run_supports_execute("ms_sdm_summary") is False
        assert reduction_log._run_supports_execute("ms_gaincal") is True

        wd = tmp_path / "work"
        wd.mkdir()

        # append accepts scriptless tools without script_path and without execute=True
        reduction_log.run(
            "append",
            str(wd),
            tool="ms_sdm_summary",
            params={"asdm_path": "/data/obs.sdm"},
            rationale="inspect SDM",
        )
        reduction_log.run(
            "append",
            str(wd),
            tool="ms_casa_tool",
            params={
                "tool": "table",
                "calls": [{"method": "open", "args": {"tablename": "/data/obs.ms"}}],
                "workdir": str(wd),
            },
            rationale="copy table",
        )

        # Also test stage_log entries carrying a stray execute key
        _append_stage_entries(
            wd,
            [
                {
                    "stage": "ms_casa_tool",
                    "product": str(wd / "copy.tab"),
                    "params": {
                        "tool": "table",
                        "calls": [{"method": "open", "args": {"tablename": "/data/obs.ms"}}],
                        "workdir": str(wd),
                        "allow_write": True,
                        "execute": True,
                    },
                }
            ],
        )

        out = reduction_log.run("render", str(wd))
        recipe = out["data"]["recipe"]["value"]
        for r in recipe:
            if r["tool"] in ("ms_casa_tool", "ms_sdm_summary"):
                assert "execute" not in r["params"]

        replay_src = (wd / "reduction_replay.py").read_text()
        assert "execute=" not in replay_src


# ---------------------------------------------------------------------------
# 3. casa_task & casa_tool state safety
# ---------------------------------------------------------------------------


class TestCasaTaskAndCasaToolSafety:
    def test_casa_task_read_only_skips_stage_log_and_flagcmd_versions_backup(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        ms = _make_ms(wd / "obs.ms")

        calls_made: list[tuple[str, dict]] = []
        fv_dir = wd / "obs.ms.flagversions"
        fv_dir.mkdir()

        def _fake_visstat(**kw):
            calls_made.append(("visstat", kw))
            return {"amp": {"rms": 0.01}}

        def _fake_flagmanager(**kw):
            calls_made.append(("flagmanager", kw))
            if kw.get("mode") == "save":
                (fv_dir / f"flags.{kw['versionname']}").mkdir(exist_ok=True)

        def _fake_flagcmd(**kw):
            calls_made.append(("flagcmd", kw))
            return {}

        with _fake_casatasks_module(
            visstat=_fake_visstat, flagmanager=_fake_flagmanager, flagcmd=_fake_flagcmd
        ):
            r1 = casa_task.run("visstat", {"vis": str(ms), "axis": "amp"}, str(wd), execute=True)
            r2 = casa_task.run("visstat", {"vis": str(ms), "axis": "amp"}, str(wd), execute=False)
            assert r1["data"]["script_path"]["value"] == str(wd / "casa_task_visstat.py")
            assert r2["data"]["script_path"]["value"] == str(wd / "casa_task_visstat_2.py")
            assert "_record_stage" not in (wd / "casa_task_visstat.py").read_text()
            assert read_stage_log(wd) == []

            casa_task.run("flagcmd", {"vis": str(ms), "inpmode": "list"}, str(wd), execute=True)
            casa_task.run("flagcmd", {"vis": str(ms), "inpmode": "list"}, str(wd), execute=True)

        fm_saves = [kw["versionname"] for name, kw in calls_made if name == "flagmanager"]
        assert fm_saves == ["before_ms_casa_task_flagcmd", "before_ms_casa_task_flagcmd_2"]
        entries = read_stage_log(wd)
        assert len(entries) == 2
        assert all(e["stage"] == "ms_casa_task:flagcmd" for e in entries)

    def test_casa_tool_truncates_failed_call_and_records_once(self, tmp_path, monkeypatch):
        wd = tmp_path / "work"
        wd.mkdir()
        src_ms = _make_ms(tmp_path / "src.ms")
        dest_copy = wd / "sub.copy"

        class _FakeTableTool:
            def open(self, tablename="", nomodify=True):
                return True

            def copy(self, newtablename="", deep=True, **_kw):
                Path(newtablename).mkdir(parents=True, exist_ok=True)
                return None

            def close(self):
                return True

            def done(self):
                return True

            def putcol(self, **_kw):
                raise RuntimeError("column shape mismatch")

        monkeypatch.setattr(casa_tool, "_new_instance", lambda _t: _FakeTableTool())

        # Read-only sequence records zero stage_log lines
        casa_tool.run(
            "table",
            [
                {"method": "open", "args": {"tablename": str(src_ms)}},
                {"method": "close"},
            ],
            str(wd),
            allow_write=False,
        )
        assert read_stage_log(wd) == []

        # Mutating sequence that fails at index 4 records exactly ONE line with truncated calls
        res = casa_tool.run(
            "table",
            [
                {"method": "open", "args": {"tablename": str(src_ms)}},
                {"method": "copy", "args": {"newtablename": str(dest_copy)}},
                {"method": "close"},
                {"method": "open", "args": {"tablename": str(dest_copy), "nomodify": False}},
                {"method": "putcol", "args": {"columnname": "DATA", "value": [1]}},
            ],
            str(wd),
            allow_write=True,
        )
        assert res["data"]["failed_call"]["index"] == 4
        entries = read_stage_log(wd)
        assert len(entries) == 1
        assert entries[0]["stage"] == "ms_casa_tool"
        assert len(entries[0]["params"]["calls"]) == 4
        assert all(c["method"] != "putcol" for c in entries[0]["params"]["calls"])


# ---------------------------------------------------------------------------
# 4. Flag backups, script collision guards, and applycal flagbackup=True
# ---------------------------------------------------------------------------


class TestFlagBackupsScriptCollisionsAndApplycal:
    def test_initial_rflag_rflag_postcal_flag_version_backups(self, tmp_path, monkeypatch):
        wd = tmp_path / "work"
        wd.mkdir()
        ms = _make_ms(tmp_path / "cal.ms")
        fv_dir = tmp_path / "cal.ms.flagversions"
        fv_dir.mkdir()

        @contextmanager
        def _fake_tb(_p, **_k):
            class _T:
                def colnames(self):
                    return ["DATA", "MODEL_DATA", "CORRECTED_DATA"]

            yield _T()

        monkeypatch.setattr(initial_rflag, "open_table", _fake_tb)

        saved_versions: list[str] = []

        def _fake_fm(**kw):
            if kw.get("mode") == "save":
                ver = kw["versionname"]
                saved_versions.append(ver)
                (fv_dir / f"flags.{ver}").mkdir(exist_ok=True)

        def _fake_fd(**kw):
            if kw.get("mode") == "summary":
                return {"flagged": 10, "total": 100}
            return {}

        with _fake_casatasks_module(flagmanager=_fake_fm, flagdata=_fake_fd):
            # initial_rflag keeps initial_rflag.py unchanged, increments flag version
            ir1 = initial_rflag.run(str(ms), str(wd), field="3C147", execute=True)
            ir2 = initial_rflag.run(str(ms), str(wd), field="3C147", execute=True)
            assert ir1["data"]["script_path"]["value"] == str(wd / "initial_rflag.py")
            assert ir2["data"]["script_path"]["value"] == str(wd / "initial_rflag.py")
            ir_src = (wd / "initial_rflag.py").read_text()
            assert "flagmanager" in ir_src and "before_initial_rflag" in ir_src

            # rflag increments both script_path and flag version
            rf1 = rflag.run(str(ms), str(wd), field="3C147", execute=True)
            rf2 = rflag.run(str(ms), str(wd), field="3C147", execute=True)
            assert rf1["data"]["script_path"]["value"] == str(wd / "apply_rflag.py")
            assert rf2["data"]["script_path"]["value"] == str(wd / "apply_rflag_2.py")

            # postcal_flag increments both script_path and flag version
            pf1 = postcal_flag.run(str(ms), str(wd), field="3C147", execute=True)
            pf2 = postcal_flag.run(str(ms), str(wd), field="3C147", execute=True)
            assert pf1["data"]["script_path"]["value"] == str(wd / "postcal_flag.py")
            assert pf2["data"]["script_path"]["value"] == str(wd / "postcal_flag_2.py")
            pf_src = (wd / "postcal_flag.py").read_text()
            assert "flagmanager" in pf_src and "before_postcal_flag" in pf_src

        assert saved_versions == [
            "before_initial_rflag",
            "before_initial_rflag_2",
            "before_rflag",
            "before_rflag_2",
            "before_postcal_flag",
            "before_postcal_flag_2",
        ]

    def test_flag_data_flag_caltable_setjy_polcal_script_collision_guards(
        self, tmp_path, monkeypatch
    ):
        wd = tmp_path / "work"
        wd.mkdir()
        ms = _make_ms(tmp_path / "obs.ms")
        ct = _make_caltable(tmp_path / "BP.B")

        d1 = flag_data.run(str(ms), str(wd), reason="bad ant", antenna="ea02")
        d2 = flag_data.run(str(ms), str(wd), reason="bad scan", scan="5")
        assert d1["data"]["script_path"]["value"] == str(wd / "flag_data.py")
        assert d2["data"]["script_path"]["value"] == str(wd / "flag_data_2.py")

        monkeypatch.setattr(flag_caltable, "_read_viscal_type", lambda _p: "B")
        monkeypatch.setattr(
            flag_caltable,
            "_read_intervals",
            lambda _p: {"min": 10, "median": 10.0, "max": 10, "n_groups": 1},
        )
        fc1 = flag_caltable.run(str(ct), str(wd))
        fc2 = flag_caltable.run(str(ct), str(wd))
        assert fc1["data"]["script_path"]["value"] == str(wd / "flag_caltable.py")
        assert fc2["data"]["script_path"]["value"] == str(wd / "flag_caltable_2.py")

        monkeypatch.setattr(setjy_polcal, "_read_band_range_ghz", lambda _p: (4.5, 6.5))
        monkeypatch.setattr(setjy_polcal, "_read_obs_year", lambda _p: 2019.5)
        sp1 = setjy_polcal.run(str(ms), "3C286", str(wd))
        sp2 = setjy_polcal.run(str(ms), "3C286", str(wd))
        assert sp1["data"]["script_path"]["value"] == str(wd / "setjy_polcal.py")
        assert sp2["data"]["script_path"]["value"] == str(wd / "setjy_polcal_2.py")

    def test_applycal_flagbackup_default_true_script_collision_and_skill_doc(
        self, tmp_path, monkeypatch
    ):
        assert server.ApplycalInput.model_fields["flagbackup"].default is True

        wd = tmp_path / "work"
        wd.mkdir()
        ms = _make_ms(tmp_path / "target.ms")
        gt = _make_caltable(wd / "gain.G")

        @contextmanager
        def _fake_tb(_p, **_k):
            class _T:
                def colnames(self):
                    return ["DATA", "CORRECTED_DATA"]

            yield _T()

        monkeypatch.setattr(applycal, "open_table", _fake_tb)
        monkeypatch.setattr(applycal, "describe_numeric_fields", lambda *_a: [])
        monkeypatch.setattr(applycal, "pol_types", lambda _g: [])

        apply_kwargs_seen: list[dict] = []
        with _fake_casatasks_module(applycal=lambda **kw: apply_kwargs_seen.append(kw)):
            a1 = applycal.run(str(ms), "TARGET", [str(gt)], str(wd), execute=True)
            a2 = applycal.run(str(ms), "TARGET", [str(gt)], str(wd), execute=False)

        assert a1["data"]["flagbackup"] is True
        assert apply_kwargs_seen[0]["flagbackup"] is True
        assert a1["data"]["script_path"]["value"] == str(wd / "applycal_target_TARGET.py")
        assert a2["data"]["script_path"]["value"] == str(wd / "applycal_target_TARGET_2.py")

        skill_doc = (
            Path(__file__).resolve().parents[2]
            / ".claude/skills/radio-interferometry/07-calibration-execution.md"
        ).read_text()
        sec_7b = skill_doc.split("### 7b")[1].split("### 7c")[0]
        sec_7c = skill_doc.split("### 7c")[1].split("## Next stage")[0]
        assert "flagbackup = False" in sec_7b
        assert "flagbackup = True" in sec_7c


# ---------------------------------------------------------------------------
# 5. Preflag idempotency & workflow_status missing calibrators.ms
# ---------------------------------------------------------------------------


class TestPreflagAndWorkflowStatus:
    def test_preflag_script_imports_debug_inject_and_ast_order(self, tmp_path):
        ms = _make_ms(tmp_path / "obs.ms")
        wd = tmp_path / "work"
        wd.mkdir()

        res = preflag.run(str(ms), str(wd), cal_fields="3C286")
        script = Path(res["data"]["script_path"]["value"]).read_text()
        first_import = next(
            ln for ln in script.splitlines() if ln.startswith("from casatasks import ")
        )
        assert first_import == "from casatasks import flagdata, flagmanager, mstransform, split"
        assert "flagbackup=False" in script

        injected = debug_mode.inject(script, {"flagdata": {"timecutoff": 4.0}})
        compile(injected, "<preflag_debug>", "exec")

        tree = ast.parse(script)
        rec_calls = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "_record_stage"
        ]
        assert [len(c.args) for c in rec_calls] == [4, 3]

    def test_preflag_execute_split_failure_leaves_clean_stage_log_and_retry_restores_and_archives(
        self, tmp_path
    ):
        ms = _make_ms(tmp_path / "obs.ms")
        fv_dir = tmp_path / "obs.ms.flagversions"
        wd = tmp_path / "work"
        wd.mkdir()

        events: list[tuple[str, dict]] = []
        fail_split = True

        def _fake_fm(**kw):
            events.append(("flagmanager", kw))
            if kw.get("mode") == "save":
                fv_dir.mkdir(exist_ok=True)
                (fv_dir / f"flags.{kw['versionname']}").mkdir(exist_ok=True)

        def _fake_fd(**kw):
            events.append(("flagdata", kw))
            if kw.get("mode") == "summary":
                return {"flagged": 25, "total": 100}
            return {}

        def _fake_split(**kw):
            events.append(("split", kw))
            if fail_split:
                raise RuntimeError("bad field selection")
            _make_ms(Path(kw["outputvis"]))

        with _fake_casatasks_module(flagdata=_fake_fd, flagmanager=_fake_fm, split=_fake_split):
            # Attempt 1: split fails -> zero stage_log lines recorded!
            with pytest.raises(ComputationError, match="split to calibrators.ms failed"):
                preflag.run(str(ms), str(wd), cal_fields="BAD", execute=True)
            assert read_stage_log(wd) == []

            # Simulate a stale partial calibrators.ms left behind on disk before retry
            stale = _make_ms(wd / "calibrators.ms")
            (stale / "marker.txt").write_text("attempt1")

            # Attempt 2: restores before_preflag, archives stale calibrators.ms, records 2 lines
            fail_split = False
            events.clear()
            out = preflag.run(str(ms), str(wd), cal_fields="3C286", execute=True)

        assert out["status"] == "ok"
        assert events[0][0] == "flagmanager" and events[0][1]["mode"] == "restore"
        assert events[0][1]["versionname"] == "before_preflag"
        assert events[1][0] == "flagdata" and events[1][1]["flagbackup"] is False
        assert (wd / "calibrators.ms.attempt1" / "marker.txt").read_text() == "attempt1"
        assert (wd / "calibrators.ms" / "table.info").is_file()
        stage_lines = read_stage_log(wd)
        assert len(stage_lines) == 2
        assert [e["product"] for e in stage_lines] == [str(ms), str(wd / "calibrators.ms")]

    def test_archive_cal_ms_refuses_unsafe_paths(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        src_ms = _make_ms(wd / "calibrators.ms")
        # Equal to src_ms
        with pytest.raises(RuntimeError, match="Refusing to archive"):
            preflag._archive_cal_ms(str(src_ms), str(src_ms), str(wd))
        # Wrong basename
        other = _make_ms(wd / "other.ms")
        with pytest.raises(RuntimeError, match="Refusing to archive"):
            preflag._archive_cal_ms(str(other), str(tmp_path / "raw.ms"), str(wd))
        # Outside workdir
        outside = _make_ms(tmp_path / "calibrators.ms")
        with pytest.raises(RuntimeError, match="Refusing to archive"):
            preflag._archive_cal_ms(str(outside), str(tmp_path / "raw.ms"), str(wd))

    def test_workflow_status_reruns_preflag_when_calibrators_ms_missing_before_priorcals(
        self, tmp_path, monkeypatch
    ):
        ms = _make_ms(tmp_path / "obs.ms")
        (ms / "STATE").mkdir()
        wd = tmp_path / "work"
        wd.mkdir()

        class _FakeTb:
            def nrows(self):
                return 2

            def colnames(self):
                return ["DATA"]

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        monkeypatch.setattr(workflow_status, "open_table", lambda *_a, **_k: _FakeTb())
        _append_stage_entries(
            wd,
            [
                {"stage": "set_intents", "product": str(ms)},
                {"stage": "preflag", "product": str(ms), "measurement": {"flagged_fraction": 0.1}},
            ],
        )

        res = workflow_status.run(str(ms), str(wd))
        assert res["data"]["next_recommended_step"] == "apply_preflag"
        assert any(
            "preflag is recorded complete in the stage log, but calibrators.ms is not present" in w
            for w in res["warnings"]
        )


# ---------------------------------------------------------------------------
# 6. Audit hook window isolation & OpenCode transcript support
# ---------------------------------------------------------------------------


class TestAuditHookIsolationAndOpenCode:
    def test_workdir_regex_and_stage_slug_validation(self):
        for sample in (
            "Run inspect with workdir=/var/mnt/fast/w1",
            '{"workdir": "/var/mnt/fast/w1", "ms_path": "x"}',
            "workdir = '/var/mnt/fast/w1'",
        ):
            m = audit_hook._WORKDIR_ARG_RE.search(sample)
            assert m is not None and m.group(1) == "/var/mnt/fast/w1"

        assert audit_hook._stage_from_subagent_type("radio-analyst:calibrate-stage") == "calibrate"
        assert audit_hook._stage_from_subagent_type("image-stage") == "image"
        for non_stage in ("self", "research", "Explore", "diagnostic-scientist", "foo-stage", ""):
            assert audit_hook._stage_from_subagent_type(non_stage) is None

    def test_claude_code_non_stage_subagents_never_steal_checks_and_aux_runs_recorded(
        self, tmp_path
    ):
        wd = tmp_path / "work"
        wd.mkdir()
        transcript = tmp_path / "cc_session.jsonl"

        events = [
            # Unconsumed precal window: must NOT be stolen by calibrate decision
            {
                "type": "assistant",
                "message": {
                    "id": "m0",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu_precal",
                            "name": "Agent",
                            "input": {
                                "subagent_type": "radio-analyst:precal-stage",
                                "prompt": f"precal workdir={wd}",
                            },
                        }
                    ],
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tu_precal",
                            "content": "PRECAL_HANDOFF",
                        }
                    ]
                },
            },
            # Primary image-stage run 1
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu_img1",
                            "name": "Agent",
                            "input": {
                                "subagent_type": "radio-analyst:image-stage",
                                "prompt": f"image pass 1 workdir={wd}",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_chk1",
                            "name": "mcp__ms-inspect__ms_image_stats",
                            "input": {"imagename": "t.image", "workdir": str(wd)},
                        },
                        # Interleaved non-stage Explore subagent: must NOT push a window!
                        {
                            "type": "tool_use",
                            "id": "tu_explore",
                            "name": "Agent",
                            "input": {"subagent_type": "Explore", "prompt": "check skill docs"},
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_read1",
                            "name": "Read",
                            "input": {"file_path": str(wd / "residual.png")},
                        },
                        # Second image-stage run before stage_decision -> aux_runs
                        {
                            "type": "tool_use",
                            "id": "tu_img2",
                            "name": "Task",
                            "input": {
                                "subagent_type": "image-stage",
                                "prompt": f"image pass 2 mtmfs workdir={wd}",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_chk2",
                            "name": "mcp__ms-inspect__ms_image_stats",
                            "input": {"imagename": "t.image.tt0", "workdir": str(wd)},
                        },
                    ],
                },
            },
            {
                "type": "user",
                "toolUseResult": {"agentId": "ag_img1", "usage": {"total_tokens": 100}},
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tu_img1",
                            "content": "IMG_HANDOFF_1",
                        },
                    ]
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tu_chk1",
                            "content": json.dumps({"rms": 1e-4}),
                        },
                        {
                            "type": "tool_result",
                            "tool_use_id": "tu_explore",
                            "content": "DOC_NOTES",
                        },
                        {"type": "tool_result", "tool_use_id": "tu_read1", "content": "PNG"},
                        {
                            "type": "tool_result",
                            "tool_use_id": "tu_img2",
                            "content": "IMG_HANDOFF_2\nagentId: ag_img2",
                        },
                        {
                            "type": "tool_result",
                            "tool_use_id": "tu_chk2",
                            "content": json.dumps({"rms": 5e-5}),
                        },
                    ]
                },
            },
            # Decision 1: stage "calibrate" has NO calibrate-stage window -> must NOT steal precal!
            # Decision 2: stage "image_selfcal" must NOT prefix-match image-stage!
            # Decision 3: stage "image_iquv" matches both image-stage windows -> primary + aux_runs!
            {
                "type": "assistant",
                "message": {
                    "id": "m2",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                '<stage_decision>{"stage": "calibrate", "decision": "proceed", '
                                '"reason": "pre-done"}</stage_decision>\n'
                                '<stage_decision>{"stage": "image_selfcal", "decision": "skip", '
                                '"reason": "no prefix match"}</stage_decision>\n'
                                '<stage_decision>{"stage": "image_iquv", "decision": "accept", '
                                '"reason": "clean image"}</stage_decision>'
                            ),
                        }
                    ],
                },
            },
        ]
        transcript.write_text("\n".join(json.dumps(e) for e in events) + "\n")

        written = audit_hook.build_audit_records_from_transcript(transcript)
        assert len(written) == 3

        cal_rec = json.loads((wd / "orchestrator/01_calibrate_try1.json").read_text())
        assert cal_rec["prompt"] == ""
        assert cal_rec["handoff"] == ""
        assert cal_rec["checks"] == []

        sc_rec = json.loads((wd / "orchestrator/02_image_selfcal_try1.json").read_text())
        assert sc_rec["prompt"] == ""
        assert sc_rec["handoff"] == ""

        img_rec = json.loads((wd / "orchestrator/03_image_iquv_try1.json").read_text())
        assert img_rec["prompt"] == f"image pass 1 workdir={wd}"
        assert img_rec["handoff"] == "IMG_HANDOFF_1"
        assert [c["tool_args"]["imagename"] for c in img_rec["checks"]] == [
            "t.image",
            "t.image.tt0",
        ]
        assert img_rec["png_reviewed"] == f"viewed: {wd / 'residual.png'}"
        assert len(img_rec["aux_runs"]) == 1
        assert img_rec["aux_runs"][0]["handoff"].startswith("IMG_HANDOFF_2")
        assert img_rec["aux_runs"][0]["agent_id"] == "ag_img2"

    def test_opencode_export_json_transcript(self, tmp_path):
        wd = tmp_path / "work_oc1"
        wd.mkdir()
        export_file = tmp_path / "opencode_export.json"

        doc = {
            "info": {"id": "ses_1"},
            "messages": [
                {
                    "info": {"id": "msg_1", "role": "assistant"},
                    "parts": [
                        {
                            "type": "tool",
                            "callID": "call_task_1",
                            "tool": "task",
                            "state": {
                                "input": {
                                    "subagent_type": "calibrate-stage",
                                    "prompt": f'{{"workdir": "{wd}"}}',
                                },
                                "output": "CALIBRATE HANDOFF",
                                "metadata": {"sessionId": "ses_cal_1"},
                            },
                        },
                        {
                            "type": "tool",
                            "callID": "call_research",
                            "tool": "task",
                            "state": {
                                "input": {"subagent_type": "research", "prompt": "check notes"},
                                "output": "notes",
                                "metadata": {},
                            },
                        },
                        {
                            "type": "tool",
                            "callID": "call_stats",
                            "tool": "ms-inspect_ms_calsol_stats",
                            "state": {
                                "input": {"caltable": str(wd / "BP.B"), "workdir": str(wd)},
                                "output": json.dumps({"flagged_frac": 0.02}),
                                "metadata": {},
                            },
                        },
                        {
                            "type": "tool",
                            "callID": "call_read",
                            "tool": "read",
                            "state": {
                                "input": {"filePath": str(wd / "bp_plot.png")},
                                "output": "binary png",
                                "metadata": {},
                            },
                        },
                        {
                            "type": "text",
                            "text": (
                                '<stage_decision>{"stage": "calibrate", "decision": "proceed", '
                                '"deciding_metric": "flagged_frac=0.02", "reason": "good"}'
                                "</stage_decision>"
                            ),
                        },
                    ],
                }
            ],
        }
        export_file.write_text(json.dumps(doc, indent=2))

        written = audit_hook.build_audit_records_from_transcript(export_file)
        assert len(written) == 1
        rec = json.loads(written[0].read_text())
        assert rec["stage"] == "calibrate"
        assert rec["handoff"] == "CALIBRATE HANDOFF"
        assert rec["agent_id"] == "ses_cal_1"
        assert len(rec["checks"]) == 1
        assert rec["checks"][0]["tool"] == "ms_calsol_stats"
        assert rec["checks"][0]["output"] == {"flagged_frac": 0.02}
        assert rec["png_reviewed"] == f"viewed: {wd / 'bp_plot.png'}"

    def test_opencode_run_format_json_jsonl_transcript(self, tmp_path):
        wd = tmp_path / "work_oc2"
        wd.mkdir()
        jsonl_file = tmp_path / "opencode_run.jsonl"

        lines = [
            {
                "type": "tool_use",
                "part": {
                    "callID": "c1",
                    "tool": "task",
                    "state": {
                        "input": {
                            "subagent_type": "inspect-stage",
                            "prompt": f"inspect workdir='{wd}'",
                        },
                        "output": "INSPECT HANDOFF",
                        "metadata": {"sessionId": "ses_insp_1"},
                    },
                },
            },
            {
                "type": "tool_use",
                "part": {
                    "callID": "c2",
                    "tool": "ms-inspect_ms_field_list",
                    "state": {
                        "input": {"ms_path": "/data/obs.ms", "workdir": str(wd)},
                        "output": json.dumps({"n_fields": 4}),
                        "metadata": {},
                    },
                },
            },
            {
                "type": "text",
                "part": {
                    "id": "txt_1",
                    "text": (
                        '<stage_decision>{"stage": "inspect", "decision": "proceed", '
                        '"reason": "intents verified"}</stage_decision>'
                    ),
                },
            },
        ]
        jsonl_file.write_text("\n".join(json.dumps(x) for x in lines) + "\n")

        written = audit_hook.build_audit_records_from_transcript(jsonl_file)
        assert len(written) == 1
        rec = json.loads(written[0].read_text())
        assert rec["stage"] == "inspect"
        assert rec["handoff"] == "INSPECT HANDOFF"
        assert rec["agent_id"] == "ses_insp_1"
        assert len(rec["checks"]) == 1
        assert rec["checks"][0]["tool"] == "ms_field_list"
        assert rec["checks"][0]["output"] == {"n_fields": 4}

    def test_opencode_same_turn_stage_decision_with_tool_calls_via_audit_hook_sh(self, tmp_path):
        """<stage_decision> emitted in the SAME assistant turn as next/retry task() or ms_report."""
        import os
        import subprocess
        import sys

        wd = tmp_path / "work_same_turn"
        wd.mkdir()
        export_file = tmp_path / "session.json"

        doc = {
            "info": {"id": "ses_root"},
            "messages": [
                {
                    "info": {"id": "msg_1", "role": "assistant"},
                    "parts": [
                        {
                            "type": "tool",
                            "callID": "call_precal_1",
                            "tool": "task",
                            "state": {
                                "input": {
                                    "subagent_type": "precal-stage",
                                    "prompt": f"/data/3c391.ms workdir={wd}",
                                },
                                "output": "STAGE HANDOFF: precal\nstatus: completed",
                                "metadata": {"sessionId": "ses_precal_1"},
                            },
                        }
                    ],
                },
                {
                    "info": {"id": "msg_2", "role": "assistant"},
                    "parts": [
                        {
                            "type": "tool",
                            "callID": "call_wf_1",
                            "tool": "ms-inspect_ms_workflow_status",
                            "state": {
                                "input": {"ms_path": "/data/3c391.ms", "workdir": str(wd)},
                                "output": json.dumps(
                                    {"next_recommended_step": "delay_bandpass_gain"}
                                ),
                                "metadata": {},
                            },
                        }
                    ],
                },
                {
                    # Same assistant turn: <stage_decision> (decision=next) + task(calibrate-stage)
                    "info": {"id": "msg_3", "role": "assistant"},
                    "parts": [
                        {
                            "type": "text",
                            "text": (
                                "<stage_decision>"
                                + json.dumps(
                                    {
                                        "seq": 1,
                                        "stage": "precal",
                                        "try": 1,
                                        "workdir": str(wd),
                                        "decision": "next",
                                        "deciding_metric": "ms_workflow_status.next_recommended_step = delay_bandpass_gain",
                                        "reason": "Precal verified; launching calibrate-stage.",
                                        "debug_directive": None,
                                        "png_reviewed": None,
                                    }
                                )
                                + "</stage_decision>"
                            ),
                        },
                        {
                            "type": "tool",
                            "callID": "call_cal_1",
                            "tool": "task",
                            "state": {
                                "input": {
                                    "subagent_type": "calibrate-stage",
                                    "prompt": f"/data/3c391.ms workdir={wd}",
                                },
                                "output": "STAGE HANDOFF: calibrate try 1",
                                "metadata": {"sessionId": "ses_cal_1"},
                            },
                        },
                    ],
                },
                {
                    "info": {"id": "msg_4", "role": "assistant"},
                    "parts": [
                        {
                            "type": "tool",
                            "callID": "call_calsol_1",
                            "tool": "ms-inspect_ms_calsol_stats",
                            "state": {
                                "input": {"caltable": str(wd / "gain.G"), "workdir": str(wd)},
                                "output": json.dumps({"flagged_frac": 0.42}),
                                "metadata": {},
                            },
                        }
                    ],
                },
                {
                    # Same assistant turn: <stage_decision> (decision=retry) + task(calibrate-stage retry)
                    "info": {"id": "msg_5", "role": "assistant"},
                    "parts": [
                        {
                            "type": "text",
                            "text": (
                                "<stage_decision>"
                                + json.dumps(
                                    {
                                        "seq": 2,
                                        "stage": "calibrate",
                                        "try": 1,
                                        "workdir": str(wd),
                                        "decision": "retry",
                                        "deciding_metric": "ms_calsol_stats.flagged_frac = 0.42",
                                        "reason": "Too many flagged gain solutions; retrying with longer solint.",
                                        "debug_directive": None,
                                        "png_reviewed": None,
                                    }
                                )
                                + "</stage_decision>"
                            ),
                        },
                        {
                            "type": "tool",
                            "callID": "call_cal_2",
                            "tool": "task",
                            "state": {
                                "input": {
                                    "subagent_type": "calibrate-stage",
                                    "prompt": f"/data/3c391.ms workdir={wd}\nretry: 2 of 5",
                                },
                                "output": "STAGE HANDOFF: calibrate try 2",
                                "metadata": {"sessionId": "ses_cal_2"},
                            },
                        },
                    ],
                },
                {
                    "info": {"id": "msg_6", "role": "assistant"},
                    "parts": [
                        {
                            "type": "tool",
                            "callID": "call_calsol_2",
                            "tool": "ms-inspect_ms_calsol_stats",
                            "state": {
                                "input": {"caltable": str(wd / "gain.G"), "workdir": str(wd)},
                                "output": json.dumps({"flagged_frac": 0.04}),
                                "metadata": {},
                            },
                        }
                    ],
                },
                {
                    # Same assistant turn: <stage_decision> (decision=next) + ms_report
                    "info": {"id": "msg_7", "role": "assistant"},
                    "parts": [
                        {
                            "type": "text",
                            "text": (
                                "<stage_decision>"
                                + json.dumps(
                                    {
                                        "seq": 3,
                                        "stage": "calibrate",
                                        "try": 2,
                                        "workdir": str(wd),
                                        "decision": "next",
                                        "deciding_metric": "ms_calsol_stats.flagged_frac = 0.04",
                                        "reason": "Calibration passed on retry 2.",
                                        "debug_directive": None,
                                        "png_reviewed": None,
                                    }
                                )
                                + "</stage_decision>"
                            ),
                        },
                        {
                            "type": "tool",
                            "callID": "call_report_1",
                            "tool": "ms-create_ms_report",
                            "state": {
                                "input": {"workdir": str(wd)},
                                "output": json.dumps({"report_path": str(wd / "report.html")}),
                                "metadata": {},
                            },
                        },
                    ],
                },
            ],
        }
        export_file.write_text(json.dumps(doc, indent=2))

        # Execute scripts/plugin/audit_hook.sh end-to-end as OpenCode / Claude Code hooks do.
        repo_root = Path(__file__).resolve().parents[2]
        hook_script = repo_root / "scripts" / "plugin" / "audit_hook.sh"
        plugin_data = tmp_path / "plugin_data"
        plugin_data.mkdir()
        py_prefix = Path(sys.executable).resolve().parent.parent
        (plugin_data / "env.prefix").write_text(str(py_prefix) + "\n")

        env = os.environ.copy()
        env["CLAUDE_PLUGIN_DATA"] = str(plugin_data)
        proc = subprocess.run(
            ["bash", str(hook_script)],
            input=json.dumps({"transcript_path": str(export_file), "cwd": str(wd)}),
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

        orch_dir = wd / "orchestrator"
        names = sorted(p.name for p in orch_dir.glob("*.json"))
        assert names == [
            "01_precal_try1.json",
            "02_calibrate_try1.json",
            "03_calibrate_try2.json",
        ]

        r1 = json.loads((orch_dir / "01_precal_try1.json").read_text())
        assert r1["stage"] == "precal"
        assert r1["decision"] == "next"
        assert r1["agent_id"] == "ses_precal_1"
        assert r1["handoff"] == "STAGE HANDOFF: precal\nstatus: completed"
        assert [c["tool"] for c in r1["checks"]] == ["ms_workflow_status"]

        r2 = json.loads((orch_dir / "02_calibrate_try1.json").read_text())
        assert r2["stage"] == "calibrate"
        assert r2["attempt"] == 1
        assert r2["decision"] == "retry"
        assert r2["agent_id"] == "ses_cal_1"
        assert r2["handoff"] == "STAGE HANDOFF: calibrate try 1"
        assert len(r2["checks"]) == 1
        assert r2["checks"][0]["output"] == {"flagged_frac": 0.42}

        r3 = json.loads((orch_dir / "03_calibrate_try2.json").read_text())
        assert r3["stage"] == "calibrate"
        assert r3["attempt"] == 2
        assert r3["decision"] == "next"
        assert r3["agent_id"] == "ses_cal_2"
        assert r3["handoff"] == "STAGE HANDOFF: calibrate try 2"
        assert [c["tool"] for c in r3["checks"]] == ["ms_calsol_stats"]
        assert r3["checks"][0]["output"] == {"flagged_frac": 0.04}

    def test_opencode_run_jsonl_same_turn_stage_decision_with_next_stage_call(self, tmp_path):
        """opencode run --format json step with <stage_decision> text + task() tool_use."""
        wd = tmp_path / "work_oc_jsonl_same"
        wd.mkdir()
        jsonl_file = tmp_path / "trace.jsonl"

        lines = [
            {
                "type": "tool_use",
                "part": {
                    "callID": "c_precal",
                    "tool": "task",
                    "state": {
                        "input": {
                            "subagent_type": "precal-stage",
                            "prompt": f"/data/3c391.ms workdir={wd}",
                        },
                        "output": "PRECAL HANDOFF",
                        "metadata": {"sessionId": "ses_p1"},
                    },
                },
            },
            {
                "type": "tool_use",
                "part": {
                    "callID": "c_wf",
                    "tool": "ms-inspect_ms_workflow_status",
                    "state": {
                        "input": {"ms_path": "/data/3c391.ms", "workdir": str(wd)},
                        "output": json.dumps({"next_recommended_step": "delay_bandpass_gain"}),
                        "metadata": {},
                    },
                },
            },
            # Single step: text <stage_decision> + immediate task(calibrate-stage) -> tool-calls
            {"type": "step_start", "part": {"id": "s_next"}},
            {
                "type": "text",
                "part": {
                    "id": "txt_precal_dec",
                    "text": (
                        '<stage_decision>{"seq": 1, "stage": "precal", "try": 1, '
                        f'"workdir": "{wd}", "decision": "next", '
                        '"reason": "precal verified"}</stage_decision>'
                    ),
                },
            },
            {
                "type": "tool_use",
                "part": {
                    "callID": "c_cal",
                    "tool": "task",
                    "state": {
                        "input": {
                            "subagent_type": "calibrate-stage",
                            "prompt": f"/data/3c391.ms workdir={wd}",
                        },
                        "output": "CALIBRATE HANDOFF",
                        "metadata": {"sessionId": "ses_c1"},
                    },
                },
            },
            {"type": "step_finish", "part": {"reason": "tool-calls"}},
            {
                "type": "text",
                "part": {
                    "id": "txt_cal_dec",
                    "text": (
                        '<stage_decision>{"seq": 2, "stage": "calibrate", "try": 1, '
                        f'"workdir": "{wd}", "decision": "next", '
                        '"reason": "calibrate verified"}</stage_decision>'
                    ),
                },
            },
        ]
        jsonl_file.write_text("\n".join(json.dumps(x) for x in lines) + "\n")

        written = audit_hook.build_audit_records_from_transcript(jsonl_file)
        assert [p.name for p in written] == ["01_precal_try1.json", "02_calibrate_try1.json"]
        r1 = json.loads(written[0].read_text())
        r2 = json.loads(written[1].read_text())
        assert r1["handoff"] == "PRECAL HANDOFF"
        assert [c["tool"] for c in r1["checks"]] == ["ms_workflow_status"]
        assert r2["handoff"] == "CALIBRATE HANDOFF"
        assert r2["checks"] == []


# ---------------------------------------------------------------------------
# 7. Adversary regression suite (Areas 1, 2, 5)
# ---------------------------------------------------------------------------


class TestAdversaryRegressions:
    def test_set_intents_relative_and_tilde_paths_outside_workdir_deduplicate(
        self, tmp_path, monkeypatch
    ):
        ms = _make_ms(tmp_path / "obs.ms")
        (ms / "STATE").mkdir()
        wd = tmp_path / "work"
        wd.mkdir()
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path))

        class _FakeMsmd:
            def fieldnames(self):
                return ["3C286", "TARGET"]

            def phasecenter(self, fid):
                return {"m0": {"value": 0.5 + fid * 0.1}, "m1": {"value": 0.2}}

            def intentsforfield(self, _fid):
                return []

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        class _FakeSpwTb:
            def getcell(self, _col, _row):
                return [1.4e9, 1.5e9]

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        monkeypatch.setattr(intents, "open_msmd", lambda _p: _FakeMsmd())
        monkeypatch.setattr(intents, "open_table", lambda _p, **_k: _FakeSpwTb())
        monkeypatch.setattr(intents, "vla_cone_search", lambda *_a, **_k: None)

        res = intents.set_intents("~/obs.ms", execute=False, workdir="work")
        script_file = Path(res["data"]["script_path"])
        script_text = script_file.read_text()
        assert f"ms_path = {str(ms.resolve())!r}" in script_text
        assert "~/obs.ms" not in script_text

        # Even if a legacy script recorded relative 'obs.ms' outside wd and a retry
        # recorded absolute str(ms.resolve()), load_effective_records deduplicates them.
        _append_stage_entries(
            wd,
            [
                {
                    "stage": "set_intents",
                    "product": "obs.ms",
                    "script_path": str(script_file),
                    "script_sha256": "deadbeef",
                },
                {
                    "stage": "set_intents",
                    "product": str(ms.resolve()),
                    "params": {
                        "ms_path": str(ms.resolve()),
                        "workdir": str(wd.resolve()),
                        "pol_leakage_fields": ["J1822-0938"],
                    },
                },
            ],
        )
        recs = reduction_log.load_effective_records(wd)
        assert len(recs) == 1
        assert recs[0]["tool"] == "ms_set_intents"
        assert recs[0]["params"]["pol_leakage_fields"] == ["J1822-0938"]

    def test_skill_13_two_pass_retains_upstream_g0_gain_and_flag_caltable(self, tmp_path):
        def _round_entries(cal_ms: Path, wd: Path, solint_g: str) -> list[dict[str, Any]]:
            return [
                {
                    "stage": "gaincal",
                    "product": str(wd / "init_phase.G0"),
                    "params": {
                        "ms_path": str(cal_ms),
                        "caltable": str(wd / "init_phase.G0"),
                        "calmode": "p",
                        "solint": "int",
                    },
                },
                {
                    "stage": "flag_caltable",
                    "product": str(wd / "init_phase.G0"),
                    "params": {"caltable_path": str(wd / "init_phase.G0"), "mode": None},
                    "measurement": {"mode": "rflag"},
                },
                {
                    "stage": "gaincal",
                    "product": str(wd / "delay.K"),
                    "params": {
                        "ms_path": str(cal_ms),
                        "caltable": str(wd / "delay.K"),
                        "gaintype": "K",
                        "gaintable": [str(wd / "init_phase.G0")],
                    },
                },
                {
                    "stage": "bandpass",
                    "product": str(wd / "BP.B"),
                    "params": {
                        "ms_path": str(cal_ms),
                        "caltable": str(wd / "BP.B"),
                        "gaintable": [str(wd / "init_phase.G0"), str(wd / "delay.K")],
                    },
                },
                {
                    "stage": "flag_caltable",
                    "product": str(wd / "BP.B"),
                    "params": {"caltable_path": str(wd / "BP.B"), "mode": None},
                    "measurement": {"mode": "tfcrop"},
                },
                {
                    "stage": "gaincal",
                    "product": str(wd / "gain.G"),
                    "params": {
                        "ms_path": str(cal_ms),
                        "caltable": str(wd / "gain.G"),
                        "solint": solint_g,
                        "gaintable": [str(wd / "delay.K"), str(wd / "BP.B")],
                    },
                },
                {
                    "stage": "flag_caltable",
                    "product": str(wd / "gain.G"),
                    "params": {"caltable_path": str(wd / "gain.G"), "mode": None},
                    "measurement": {"mode": "rflag"},
                },
                {
                    "stage": "fluxscale",
                    "product": str(wd / "flux.G"),
                    "params": {
                        "ms_path": str(cal_ms),
                        "caltable": str(wd / "gain.G"),
                        "fluxtable": str(wd / "flux.G"),
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": str(cal_ms),
                        "field": "3C286",
                        "gaintable": [
                            str(wd / "delay.K"),
                            str(wd / "BP.B"),
                            str(wd / "flux.G"),
                        ],
                    },
                },
            ]

        # Case A: Genuine Skill 13 two-pass with postcal_flag between Round 1 and Round 2
        wd_two = tmp_path / "skill13_two_pass"
        wd_two.mkdir()
        cal_two = _make_ms(wd_two / "calibrators.ms")
        _append_stage_entries(
            wd_two,
            [
                *_round_entries(cal_two, wd_two, "60s"),
                {
                    "stage": "postcal_flag",
                    "product": str(cal_two),
                    "params": {
                        "ms_path": str(cal_two),
                        "field": "3C286",
                        "datacolumn": "residual",
                    },
                },
                *_round_entries(cal_two, wd_two, "inf"),
            ],
        )
        recs_two = reduction_log.load_effective_records(wd_two)
        # 9 steps in Round 1 + 1 postcal_flag + 9 steps in Round 2 = 19 steps!
        assert len(recs_two) == 19
        assert recs_two[0]["outputs"]["product"] == str(wd_two / "init_phase.G0")
        assert recs_two[1]["tool"] == "ms_flag_caltable"
        assert recs_two[5]["outputs"]["product"] == str(wd_two / "gain.G")
        assert recs_two[5]["params"]["solint"] == "60s"
        assert recs_two[6]["tool"] == "ms_flag_caltable"
        assert recs_two[9]["tool"] == "ms_postcal_flag"
        assert recs_two[15]["params"]["solint"] == "inf"

        # Case B: Pure retry WITHOUT postcal_flag drops Round 1 completely (only 9 steps survive)
        wd_retry = tmp_path / "skill13_retry_only"
        wd_retry.mkdir()
        cal_retry = _make_ms(wd_retry / "calibrators.ms")
        _append_stage_entries(
            wd_retry,
            [
                *_round_entries(cal_retry, wd_retry, "60s"),
                *_round_entries(cal_retry, wd_retry, "inf"),
            ],
        )
        recs_retry = reduction_log.load_effective_records(wd_retry)
        assert len(recs_retry) == 9
        gain_steps = [
            r
            for r in recs_retry
            if r["tool"] == "ms_gaincal" and r["outputs"].get("product") == str(wd_retry / "gain.G")
        ]
        assert len(gain_steps) == 1 and gain_steps[0]["params"]["solint"] == "inf"

    def test_stokes_iquv_retains_7a_7b_7c_and_5a_5b_while_dropping_7c_retry(self, tmp_path):
        wd = tmp_path / "iquv_work"
        wd.mkdir()
        full_ms = _make_ms(tmp_path / "full.ms")
        cal_ms = _make_ms(wd / "calibrators.ms")

        stokes_i_tables = [str(wd / "delay.K"), str(wd / "BP.B"), str(wd / "flux.G")]
        iquv_tables = [*stokes_i_tables, str(wd / "kcross.K"), str(wd / "Df.D"), str(wd / "Xf.X")]

        _append_stage_entries(
            wd,
            [
                {
                    "stage": "gaincal",
                    "product": str(wd / "delay.K"),
                    "params": {"ms_path": str(cal_ms), "caltable": str(wd / "delay.K")},
                },
                {
                    "stage": "bandpass",
                    "product": str(wd / "BP.B"),
                    "params": {"ms_path": str(cal_ms), "caltable": str(wd / "BP.B")},
                },
                {
                    "stage": "fluxscale",
                    "product": str(wd / "flux.G"),
                    "params": {
                        "ms_path": str(cal_ms),
                        "caltable": str(wd / "gain.G"),
                        "fluxtable": str(wd / "flux.G"),
                    },
                },
                # 7a + 7b on calibrators.ms
                {
                    "stage": "applycal",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": str(cal_ms),
                        "field": "3C286",
                        "gaintable": stokes_i_tables,
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": str(cal_ms),
                        "field": "J1822-0938",
                        "gaintable": stokes_i_tables,
                    },
                },
                # 7c bad retry + 7c good on full_ms (TARGET)
                {
                    "stage": "applycal",
                    "product": str(full_ms),
                    "params": {
                        "ms_path": str(full_ms),
                        "field": "TARGET",
                        "gaintable": stokes_i_tables,
                        "applymode": "calonly",
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(full_ms),
                    "params": {
                        "ms_path": str(full_ms),
                        "field": "TARGET",
                        "gaintable": stokes_i_tables,
                        "applymode": "calflag",
                    },
                },
                # Polcal solves on calibrators.ms ONLY (full_ms has zero activity here)
                {
                    "stage": "gaincal",
                    "product": str(wd / "kcross.K"),
                    "params": {
                        "ms_path": str(cal_ms),
                        "caltable": str(wd / "kcross.K"),
                        "gaintype": "KCROSS",
                    },
                },
                {
                    "stage": "polcal",
                    "product": str(wd / "Df.D"),
                    "params": {"ms_path": str(cal_ms), "caltable": str(wd / "Df.D")},
                },
                {
                    "stage": "polcal",
                    "product": str(wd / "Xf.X"),
                    "params": {"ms_path": str(cal_ms), "caltable": str(wd / "Xf.X")},
                },
                # 5a on calibrators.ms + 5b on full_ms (TARGET)
                {
                    "stage": "applycal",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": str(cal_ms),
                        "field": "3C286",
                        "gaintable": iquv_tables,
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(full_ms),
                    "params": {
                        "ms_path": str(full_ms),
                        "field": "TARGET",
                        "gaintable": iquv_tables,
                        "flagbackup": False,
                    },
                },
            ],
        )

        recs = reduction_log.load_effective_records(wd)
        target_applies = [
            r
            for r in recs
            if r["tool"] == "ms_applycal" and r["params"].get("ms_path") == str(full_ms)
        ]
        # 7c bad ('calonly') dropped; 7c good ('calflag', 3 tables) + 5b (6 tables) BOTH kept!
        assert len(target_applies) == 2
        assert target_applies[0]["params"]["applymode"] == "calflag"
        assert len(target_applies[0]["params"]["gaintable"]) == 3
        assert len(target_applies[1]["params"]["gaintable"]) == 6

    def test_preflag_retry_wipes_mutating_casa_tool_split_and_orphaned_flag_caltable(
        self, tmp_path
    ):
        wd = tmp_path / "preflag_wipe"
        wd.mkdir()
        raw_ms = _make_ms(tmp_path / "raw.ms")
        cal_ms = _make_ms(wd / "calibrators.ms")

        _append_stage_entries(
            wd,
            [
                # External caltable unrelated to calibrators.ms: preserved
                {
                    "stage": "flag_caltable",
                    "product": str(wd / "external.G"),
                    "params": {"caltable_path": str(wd / "external.G"), "mode": None},
                    "measurement": {"mode": "rflag"},
                },
                # preflag(1)
                {
                    "stage": "preflag",
                    "product": str(raw_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd), "cal_fields": "0"},
                },
                {
                    "stage": "preflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd), "cal_fields": "0"},
                },
                # Mutating ms_casa_tool copying calibrators.ms/STATE -> wd/copy1.tab and editing copy1.tab
                {
                    "stage": "ms_casa_tool",
                    "product": str(wd / "copy1.tab"),
                    "params": {
                        "tool": "table",
                        "allow_write": True,
                        "calls": [
                            {"method": "open", "args": {"tablename": f"{cal_ms}/STATE"}},
                            {"method": "copy", "args": {"newtablename": str(wd / "copy1.tab")}},
                            {"method": "close"},
                            {
                                "method": "open",
                                "args": {"tablename": str(wd / "copy1.tab"), "nomodify": False},
                            },
                            {"method": "putcell", "args": {"columnname": "CAL"}},
                        ],
                    },
                    "measurement": {"written_paths": [str(wd / "copy1.tab")]},
                },
                # ms_casa_task:split reading calibrators.ms -> wd/sub.ms
                {
                    "stage": "ms_casa_task:split",
                    "product": str(wd / "sub.ms"),
                    "params": {
                        "task": "split",
                        "params": {"vis": str(cal_ms), "outputvis": str(wd / "sub.ms")},
                        "workdir": str(wd),
                    },
                },
                # bandpass on calibrators.ms -> BP0.b + orphaned flag_caltable(BP0.b)
                {
                    "stage": "bandpass",
                    "product": str(wd / "BP0.b"),
                    "params": {"ms_path": str(cal_ms), "caltable": str(wd / "BP0.b")},
                },
                {
                    "stage": "flag_caltable",
                    "product": str(wd / "BP0.b"),
                    "params": {"caltable_path": str(wd / "BP0.b"), "mode": None},
                    "measurement": {"mode": "tfcrop"},
                },
                # preflag(2) recreating calibrators.ms
                {
                    "stage": "preflag",
                    "product": str(raw_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd), "cal_fields": "0,1"},
                },
                {
                    "stage": "preflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd), "cal_fields": "0,1"},
                },
            ],
        )

        recs = reduction_log.load_effective_records(wd)
        assert [r["tool"] for r in recs] == ["ms_flag_caltable", "ms_apply_preflag"]
        assert recs[0]["outputs"]["product"] == str(wd / "external.G")
        assert recs[1]["params"]["cal_fields"] == "0,1"

    def test_audit_hook_non_stage_workdir_poisoning_and_container_default_workdir_fallback(
        self, tmp_path
    ):
        # (a) Non-stage subagents ('self', '', 'Explore', 'research') mentioning workdir=/nonexistent
        #     must NOT poison inferred_workdir before a real *-stage prompt.
        host_wd = tmp_path / "host_wd"
        host_wd.mkdir()
        cc_file = tmp_path / "poison_test.jsonl"
        cc_events = [
            {
                "type": "assistant",
                "message": {
                    "id": "m_poison",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "t_self",
                            "name": "Agent",
                            "input": {
                                "subagent_type": "self",
                                "prompt": "check workdir=/nonexistent/container/path",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "t_empty",
                            "name": "Task",
                            "input": {
                                "subagent_type": "",
                                "prompt": "explore workdir=/also/nonexistent",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "t_precal",
                            "name": "Agent",
                            "input": {
                                "subagent_type": "radio-analyst:precal-stage",
                                "prompt": f"run precal workdir={host_wd}",
                            },
                        },
                    ],
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [
                        {"type": "tool_result", "tool_use_id": "t_self", "content": "ok"},
                        {"type": "tool_result", "tool_use_id": "t_empty", "content": "ok"},
                        {"type": "tool_result", "tool_use_id": "t_precal", "content": "PRECAL_OK"},
                    ]
                },
            },
            {
                "type": "assistant",
                "message": {
                    "id": "m_dec",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                '<stage_decision>{"stage": "precal", "decision": "proceed", '
                                '"reason": "clean"}</stage_decision>'
                            ),
                        }
                    ],
                },
            },
        ]
        cc_file.write_text("\n".join(json.dumps(e) for e in cc_events) + "\n")
        written_a = audit_hook.build_audit_records_from_transcript(cc_file)
        assert len(written_a) == 1
        assert json.loads(written_a[0].read_text())["handoff"] == "PRECAL_OK"

        # (b) Containerized OpenCode trace with '/work/run/wd' in task prompt, MCP args, AND
        #     <stage_decision> must fall back to default_workdir=host_wd2 on the host.
        host_wd2 = tmp_path / "host_wd_container"
        host_wd2.mkdir()
        oc_trace = tmp_path / "container_trace.jsonl"
        oc_lines = [
            {
                "type": "tool_use",
                "part": {
                    "callID": "oc_t1",
                    "tool": "task",
                    "state": {
                        "input": {
                            "subagent_type": "calibrate-stage",
                            "prompt": "calibrate workdir=/work/run/wd",
                        },
                        "output": "CONTAINER_CAL_HANDOFF",
                        "metadata": {"sessionId": "ses_cont_1"},
                    },
                },
            },
            {
                "type": "tool_use",
                "part": {
                    "callID": "oc_t2",
                    "tool": "ms-inspect_ms_calsol_stats",
                    "state": {
                        "input": {"caltable": "/work/run/wd/BP.B", "workdir": "/work/run/wd"},
                        "output": json.dumps({"flagged": 0.01}),
                        "metadata": {},
                    },
                },
            },
            {
                "type": "text",
                "part": {
                    "id": "oc_txt1",
                    "text": (
                        '<stage_decision>{"stage": "calibrate", "workdir": "/work/run/wd", '
                        '"decision": "proceed", "reason": "container run"}</stage_decision>'
                    ),
                },
            },
        ]
        oc_trace.write_text("\n".join(json.dumps(x) for x in oc_lines) + "\n")
        written_b = audit_hook.build_audit_records_from_transcript(
            oc_trace, default_workdir=host_wd2
        )
        assert len(written_b) == 1
        rec_b = json.loads(written_b[0].read_text())
        assert rec_b["workdir"] == str(host_wd2.resolve())
        assert rec_b["handoff"] == "CONTAINER_CAL_HANDOFF"
        assert rec_b["checks"][0]["tool"] == "ms_calsol_stats"

    def test_dropped_applycal_does_not_keep_dead_upstream_solves(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        cal_ms = _make_ms(wd / "calibrators.ms")
        g1 = _make_caltable(wd / "gain.G")
        k0 = _make_caltable(wd / "delay.K")
        bp = _make_caltable(wd / "bp.B")

        # Case A: applycal([G1]) superseded immediately by applycal([K0]) before postcal_flag
        _append_stage_entries(
            wd,
            [
                {
                    "stage": "gaincal",
                    "product": str(k0),
                    "params": {"ms_path": str(cal_ms), "caltable": str(k0), "gaintype": "K"},
                },
                {
                    "stage": "gaincal",
                    "product": str(g1),
                    "params": {"ms_path": str(cal_ms), "caltable": str(g1), "solint": "60s"},
                },
                {
                    "stage": "flag_caltable",
                    "product": str(g1),
                    "params": {"caltable_path": str(g1), "mode": None},
                    "measurement": {"mode": "rflag"},
                },
                {
                    "stage": "applycal",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C286", "gaintable": [str(g1)]},
                },
                {
                    "stage": "applycal",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C286", "gaintable": [str(k0)]},
                },
                {
                    "stage": "postcal_flag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C286", "datacolumn": "corrected"},
                },
                {
                    "stage": "gaincal",
                    "product": str(g1),
                    "params": {"ms_path": str(cal_ms), "caltable": str(g1), "solint": "inf"},
                },
            ],
        )

        recs = reduction_log.load_effective_records(wd)
        tools_and_solints = [(r["tool"], r["params"].get("solint")) for r in recs]
        assert ("ms_gaincal", "60s") not in tools_and_solints
        assert all(r["tool"] != "ms_flag_caltable" for r in recs)
        assert ("ms_gaincal", "inf") in tools_and_solints

        # Case B: applycal([G1, BP]) dropped because BP was re-solved before postcal_flag
        wd_b = tmp_path / "work_b"
        wd_b.mkdir()
        _append_stage_entries(
            wd_b,
            [
                {
                    "stage": "gaincal",
                    "product": str(g1),
                    "params": {"ms_path": str(cal_ms), "caltable": str(g1), "solint": "60s"},
                },
                {
                    "stage": "flag_caltable",
                    "product": str(g1),
                    "params": {"caltable_path": str(g1), "mode": None},
                    "measurement": {"mode": "rflag"},
                },
                {
                    "stage": "bandpass",
                    "product": str(bp),
                    "params": {"ms_path": str(cal_ms), "caltable": str(bp)},
                },
                {
                    "stage": "applycal",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": str(cal_ms),
                        "field": "3C286",
                        "gaintable": [str(g1), str(bp)],
                    },
                },
                {
                    "stage": "bandpass",
                    "product": str(bp),
                    "params": {"ms_path": str(cal_ms), "caltable": str(bp)},
                },
                {
                    "stage": "applycal",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C286", "gaintable": [str(bp)]},
                },
                {
                    "stage": "postcal_flag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C286", "datacolumn": "corrected"},
                },
                {
                    "stage": "gaincal",
                    "product": str(g1),
                    "params": {"ms_path": str(cal_ms), "caltable": str(g1), "solint": "inf"},
                },
            ],
        )
        recs_b = reduction_log.load_effective_records(wd_b)
        solints_b = [(r["tool"], r["params"].get("solint")) for r in recs_b]
        assert ("ms_gaincal", "60s") not in solints_b
        assert all(r["tool"] != "ms_flag_caltable" for r in recs_b)
        assert ("ms_gaincal", "inf") in solints_b

    def test_inplace_casa_tool_does_not_poison_raw_ms_and_handles_thems(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        raw_ms = _make_ms(tmp_path / "raw.ms")
        cal_ms = _make_ms(wd / "calibrators.ms")

        _append_stage_entries(
            wd,
            [
                {
                    "stage": "preflag",
                    "product": str(raw_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd)},
                },
                {
                    "stage": "preflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd)},
                },
                # In-place ms_casa_tool reading wiped cal_ms and mutating raw_ms (no copy/create)
                {
                    "stage": "ms_casa_tool",
                    "product": str(raw_ms),
                    "params": {
                        "tool": "table",
                        "allow_write": True,
                        "calls": [
                            {"method": "open", "args": {"tablename": str(cal_ms)}},
                            {"method": "close"},
                            {
                                "method": "open",
                                "args": {"tablename": str(raw_ms), "nomodify": False},
                            },
                            {"method": "putcell", "args": {"columnname": "FLAG"}},
                        ],
                    },
                },
                # In-place ms tool using 'thems' on cal_ms
                {
                    "stage": "ms_casa_tool",
                    "product": str(cal_ms),
                    "params": {
                        "tool": "ms",
                        "allow_write": True,
                        "calls": [{"method": "open", "args": {"thems": str(cal_ms)}}],
                    },
                },
                # Retry preflag from raw_ms
                {
                    "stage": "preflag",
                    "product": str(raw_ms),
                    "params": {
                        "ms_path": str(raw_ms),
                        "workdir": str(wd),
                        "quack_interval_s": 10.0,
                    },
                },
                {
                    "stage": "preflag",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": str(raw_ms),
                        "workdir": str(wd),
                        "quack_interval_s": 10.0,
                    },
                },
            ],
        )

        recs = reduction_log.load_effective_records(wd)
        assert [r["tool"] for r in recs] == ["ms_apply_preflag"]
        assert recs[0]["params"]["quack_interval_s"] == 10.0

    def test_setjy_exclude_fields_none_and_rflag_residual_model_consumer(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        cal_ms = _make_ms(wd / "calibrators.ms")

        # 1) exclude_fields=None deduplicates against exclude_fields=""
        _append_stage_entries(
            wd,
            [
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "exclude_fields": None},
                },
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "exclude_fields": ""},
                },
            ],
        )
        assert len(reduction_log.load_effective_records(wd)) == 1

        # 2) rflag(datacolumn='residual') preserves preceding setjy
        wd2 = tmp_path / "work2"
        wd2.mkdir()
        _append_stage_entries(
            wd2,
            [
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "standard": "Perley-Butler 2013"},
                },
                {
                    "stage": "rflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "datacolumn": "residual"},
                },
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "standard": "Perley-Butler 2017"},
                },
            ],
        )
        recs2 = reduction_log.load_effective_records(wd2)
        assert [r["tool"] for r in recs2] == ["ms_setjy", "ms_apply_rflag", "ms_setjy"]

    def test_initial_bandpass_self_apply_retained_across_initial_rflag(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        cal_ms = _make_ms(wd / "calibrators.ms")
        ig = _make_caltable(wd / "init_phase.g")
        ibp = _make_caltable(wd / "init_bp.b")

        ib_params_1 = {"ms_path": str(cal_ms), "workdir": str(wd), "ref_ant": "ea01"}
        ib_params_2 = {"ms_path": str(cal_ms), "workdir": str(wd), "ref_ant": "ea02"}
        _append_stage_entries(
            wd,
            [
                {"stage": "initial_bandpass", "product": str(ig), "params": ib_params_1},
                {"stage": "initial_bandpass", "product": str(ibp), "params": ib_params_1},
                {"stage": "initial_bandpass", "product": str(cal_ms), "params": ib_params_1},
                {
                    "stage": "initial_rflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "workdir": str(wd), "field": "3C147"},
                },
                {"stage": "initial_bandpass", "product": str(ig), "params": ib_params_2},
                {"stage": "initial_bandpass", "product": str(ibp), "params": ib_params_2},
                {"stage": "initial_bandpass", "product": str(cal_ms), "params": ib_params_2},
            ],
        )

        recs = reduction_log.load_effective_records(wd)
        assert [r["tool"] for r in recs] == [
            "ms_initial_bandpass",
            "ms_apply_initial_rflag",
            "ms_initial_bandpass",
        ]
        assert recs[0]["params"]["ref_ant"] == "ea01"
        assert recs[2]["params"]["ref_ant"] == "ea02"

    def test_selfcal_rollback_prunes_quarantined_sc1_and_diverged_applycal(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        ms = _make_ms(tmp_path / "obs.ms")
        gain = _make_caltable(wd / "flux.G")
        pcal = _make_caltable(wd / "pcal1.g")
        # First-pass image remains on disk; diverged _sc1 was moved to rejected/.
        base_img = wd / "src_multiscale.image"
        base_img.mkdir()
        rej_dir = wd / "rejected"
        rej_dir.mkdir()
        (rej_dir / "src_multiscale_sc1.image").mkdir()

        _append_stage_entries(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "gaintable": [str(gain)],
                        "applymode": "calflag",
                    },
                    "measurement": {"field": "SRC", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(base_img),
                    "params": {
                        "ms_path": str(ms),
                        "imagename": str(wd / "src_multiscale"),
                        "savemodel": "modelcolumn",
                    },
                },
                {
                    "stage": "gaincal",
                    "product": str(pcal),
                    "params": {
                        "ms_path": str(ms),
                        "caltable": str(pcal),
                        "gaintable": [str(gain)],
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "gaintable": [str(gain), str(pcal)],
                        "applymode": "calflag",
                    },
                    "measurement": {"field": "SRC", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(wd / "src_multiscale_sc1.image"),
                    "params": {
                        "ms_path": str(ms),
                        "imagename": str(wd / "src_multiscale_sc1"),
                        "savemodel": "none",
                    },
                },
                {
                    "stage": "ms_casa_task:flagmanager",
                    "product": str(ms),
                    "params": {
                        "task": "flagmanager",
                        "params": {"vis": str(ms), "mode": "restore", "versionname": "applycal_1"},
                    },
                    "measurement": {"mode": "restore"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "gaintable": [str(gain)],
                        "applymode": "calflag",
                    },
                    "measurement": {"field": "SRC", "applymode": "calflag"},
                },
            ],
        )

        recs = reduction_log.load_effective_records(wd)
        tools = [r["tool"] for r in recs]
        # Quarantined _sc1 tclean, flagmanager restore, and diverged pcal1.g applycal are pruned.
        assert "ms_casa_task:flagmanager" not in tools
        assert all(
            str(wd / "src_multiscale_sc1") not in str(r.get("params", {}).get("imagename", ""))
            for r in recs
        )
        apply_gts = [r["params"]["gaintable"] for r in recs if r["tool"] == "ms_applycal"]
        assert apply_gts
        assert all(str(pcal) not in gt for gt in apply_gts)


class TestReplayOrderingRollbacksAndPruning:
    def test_empty_priorcals_wiped_on_preflag_retry_trailing_slash_and_mms(self, tmp_path):
        # Case A: preflag(do_split=True) -> empty priorcals("calibrators.ms/") -> preflag retry -> empty priorcals
        wd_a = tmp_path / "work_a"
        wd_a.mkdir()
        raw_ms = _make_ms(tmp_path / "obs.ms")
        cal_ms = _make_ms(wd_a / "calibrators.ms")
        _append_stage_entries(
            wd_a,
            [
                {
                    "stage": "preflag",
                    "product": str(raw_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd_a), "cal_fields": "0"},
                },
                {
                    "stage": "preflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd_a), "cal_fields": "0"},
                },
                {
                    "stage": "priorcals",
                    "product": f"{cal_ms}/",
                    "params": {"ms_path": f"{cal_ms}/", "workdir": str(wd_a), "attempt": 1},
                    "measurement": {"n_priorcals": 0, "skipped": ["gain_curves.gc"]},
                },
                {
                    "stage": "preflag",
                    "product": str(raw_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd_a), "cal_fields": "0,1"},
                },
                {
                    "stage": "preflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd_a), "cal_fields": "0,1"},
                },
                {
                    "stage": "priorcals",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "workdir": str(wd_a), "attempt": 2},
                    "measurement": {"n_priorcals": 0, "skipped": ["gain_curves.gc"]},
                },
            ],
        )
        recs_a = reduction_log.load_effective_records(wd_a)
        assert [r["tool"] for r in recs_a] == ["ms_apply_preflag", "ms_generate_priorcals"]
        assert recs_a[0]["params"]["cal_fields"] == "0,1"
        assert recs_a[1]["params"]["attempt"] == 2

        # Case B: .mms extension with preflag retry
        wd_b = tmp_path / "work_b"
        wd_b.mkdir()
        raw_mms = _make_ms(tmp_path / "obs.mms")
        cal_mms = _make_ms(wd_b / "calibrators.mms")
        _append_stage_entries(
            wd_b,
            [
                {
                    "stage": "preflag",
                    "product": str(raw_mms),
                    "params": {"ms_path": str(raw_mms), "workdir": str(wd_b), "cal_fields": "0"},
                },
                {
                    "stage": "preflag",
                    "product": str(cal_mms),
                    "params": {"ms_path": str(raw_mms), "workdir": str(wd_b), "cal_fields": "0"},
                },
                {
                    "stage": "priorcals",
                    "product": str(cal_mms),
                    "params": {"ms_path": str(cal_mms), "workdir": str(wd_b), "attempt": 1},
                },
                {
                    "stage": "preflag",
                    "product": str(raw_mms),
                    "params": {"ms_path": str(raw_mms), "workdir": str(wd_b), "cal_fields": "0,1"},
                },
                {
                    "stage": "preflag",
                    "product": str(cal_mms),
                    "params": {"ms_path": str(raw_mms), "workdir": str(wd_b), "cal_fields": "0,1"},
                },
                {
                    "stage": "priorcals",
                    "product": str(cal_mms),
                    "params": {"ms_path": str(cal_mms), "workdir": str(wd_b), "attempt": 2},
                },
            ],
        )
        recs_b = reduction_log.load_effective_records(wd_b)
        assert [r["tool"] for r in recs_b] == ["ms_apply_preflag", "ms_generate_priorcals"]
        assert recs_b[0]["params"]["cal_fields"] == "0,1"
        assert recs_b[1]["params"]["attempt"] == 2

        # Case C: preflag(do_split=True) -> empty priorcals(calibrators.ms) -> initial_bandpass
        #         -> preflag(do_split=False) -> empty priorcals(obs.ms)
        # Empty priorcals must not discard calibrators.ms from invalid_paths.
        wd_c = tmp_path / "work_c"
        wd_c.mkdir()
        cal_c = _make_ms(wd_c / "calibrators.ms")
        ig_c = _make_caltable(wd_c / "init_gain.g")
        ibp_c = _make_caltable(wd_c / "BP0.b")
        _append_stage_entries(
            wd_c,
            [
                {
                    "stage": "preflag",
                    "product": str(raw_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd_c), "do_split": True},
                },
                {
                    "stage": "preflag",
                    "product": str(cal_c),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd_c), "do_split": True},
                },
                {
                    "stage": "priorcals",
                    "product": str(cal_c),
                    "params": {"ms_path": str(cal_c), "workdir": str(wd_c)},
                    "measurement": {"n_priorcals": 0, "skipped": ["gain_curves.gc"]},
                },
                {
                    "stage": "initial_bandpass",
                    "product": str(ig_c),
                    "params": {"ms_path": str(cal_c), "workdir": str(wd_c)},
                },
                {
                    "stage": "initial_bandpass",
                    "product": str(ibp_c),
                    "params": {"ms_path": str(cal_c), "workdir": str(wd_c)},
                },
                {
                    "stage": "initial_bandpass",
                    "product": str(cal_c),
                    "params": {"ms_path": str(cal_c), "workdir": str(wd_c)},
                },
                {
                    "stage": "preflag",
                    "product": str(raw_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd_c), "do_split": False},
                    "measurement": {"do_split": False},
                },
                {
                    "stage": "priorcals",
                    "product": str(raw_ms),
                    "params": {"ms_path": str(raw_ms), "workdir": str(wd_c)},
                    "measurement": {"n_priorcals": 0, "skipped": ["gain_curves.gc"]},
                },
            ],
        )
        recs_c = reduction_log.load_effective_records(wd_c)
        assert [r["tool"] for r in recs_c] == ["ms_apply_preflag", "ms_generate_priorcals"]
        assert recs_c[0]["params"]["do_split"] is False
        assert recs_c[1]["params"]["ms_path"] == str(raw_ms)

    def test_empty_priorcals_dedup_superseded_empty_product_and_import_asdm_retry(self, tmp_path):
        # Case A: repeated empty priorcals on the same MS deduplicates to the latest
        wd_a = tmp_path / "dedup_empty"
        wd_a.mkdir()
        obs_ms = _make_ms(wd_a / "obs.ms")
        _append_stage_entries(
            wd_a,
            [
                {
                    "stage": "priorcals",
                    "product": str(obs_ms),
                    "params": {"ms_path": str(obs_ms), "attempt": 1},
                    "measurement": {"n_priorcals": 0},
                },
                {
                    "stage": "priorcals",
                    "product": str(obs_ms),
                    "params": {"ms_path": str(obs_ms), "attempt": 2},
                    "measurement": {"n_priorcals": 0},
                },
            ],
        )
        recs_a = reduction_log.load_effective_records(wd_a)
        assert len(recs_a) == 1
        assert recs_a[0]["params"]["attempt"] == 2

        # Case B: empty priorcals (including product="") superseded by later antpos.ap priorcals
        wd_b = tmp_path / "superseded_empty"
        wd_b.mkdir()
        ap_tbl = _make_caltable(wd_b / "antpos.ap")
        _append_stage_entries(
            wd_b,
            [
                {
                    "stage": "priorcals",
                    "product": "",
                    "params": {"ms_path": f"{obs_ms}/", "attempt": 1},
                    "measurement": {"n_priorcals": 0},
                },
                {
                    "stage": "priorcals",
                    "product": str(obs_ms),
                    "params": {"ms_path": str(obs_ms), "attempt": 2},
                    "measurement": {"n_priorcals": 0},
                },
                {
                    "stage": "priorcals",
                    "product": str(ap_tbl),
                    "params": {"ms_path": str(obs_ms), "attempt": 3},
                },
            ],
        )
        recs_b = reduction_log.load_effective_records(wd_b)
        assert len(recs_b) == 1
        assert recs_b[0]["params"]["attempt"] == 3
        assert recs_b[0]["outputs"]["product"] == str(ap_tbl)

        # Case C: import_asdm retry after empty priorcals wipes first import + first priorcals
        wd_c = tmp_path / "import_retry"
        wd_c.mkdir()
        obs_c = _make_ms(wd_c / "obs.ms")
        _append_stage_entries(
            wd_c,
            [
                {
                    "stage": "import_asdm",
                    "product": str(obs_c),
                    "params": {"asdm_path": "/raw/obs.sdm", "ms_path": str(obs_c), "attempt": 1},
                },
                {
                    "stage": "priorcals",
                    "product": str(obs_c),
                    "params": {"ms_path": str(obs_c)},
                    "measurement": {"n_priorcals": 0},
                },
                {
                    "stage": "import_asdm",
                    "product": str(obs_c),
                    "params": {"asdm_path": "/raw/obs.sdm", "ms_path": str(obs_c), "attempt": 2},
                },
            ],
        )
        recs_c = reduction_log.load_effective_records(wd_c)
        assert [r["tool"] for r in recs_c] == ["ms_import_asdm"]
        assert recs_c[0]["params"]["attempt"] == 2

    def test_double_flagmanager_restore_drops_first_applycal_and_keeps_pre_restore_consumers(
        self, tmp_path
    ):
        # Case A: Double restore (C13r recovery + later S6 selfcal rollback)
        wd_a = tmp_path / "double_restore"
        wd_a.mkdir()
        ms = _make_ms(tmp_path / "full.ms")
        bad_g = _make_caltable(wd_a / "bad.G")
        good_g = _make_caltable(wd_a / "good.G")
        pcal = _make_caltable(wd_a / "pcal1.g")
        base_img = wd_a / "tgt.image"
        base_img.mkdir()
        rej = wd_a / "rejected"
        rej.mkdir()
        (rej / "tgt_sc1.image").mkdir()

        _append_stage_entries(
            wd_a,
            [
                {
                    "stage": "gaincal",
                    "product": str(bad_g),
                    "params": {"ms_path": str(ms), "caltable": str(bad_g)},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "gaintable": [str(bad_g)],
                        "applymode": "calflag",
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
                {
                    "stage": "ms_casa_task:flagmanager",
                    "product": str(ms),
                    "params": {
                        "task": "flagmanager",
                        "params": {"vis": str(ms), "mode": "restore", "versionname": "applycal_1"},
                    },
                    "measurement": {"mode": "restore", "versionname": "applycal_1"},
                },
                {
                    "stage": "flag_data",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "antenna": "ea05", "reason": "bad ant"},
                },
                {
                    "stage": "gaincal",
                    "product": str(good_g),
                    "params": {"ms_path": str(ms), "caltable": str(good_g)},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "gaintable": [str(good_g)],
                        "applymode": "calflag",
                        "flagbackup": True,
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(base_img),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "imagename": str(wd_a / "tgt"),
                        "savemodel": "modelcolumn",
                    },
                },
                {
                    "stage": "gaincal",
                    "product": str(pcal),
                    "params": {
                        "ms_path": str(ms),
                        "caltable": str(pcal),
                        "gaintable": [str(good_g)],
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "gaintable": [str(good_g), str(pcal)],
                        "applymode": "calflag",
                        "flagbackup": True,
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(wd_a / "tgt_sc1.image"),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "imagename": str(wd_a / "tgt_sc1"),
                        "savemodel": "none",
                    },
                },
                {
                    "stage": "ms_casa_task:flagmanager",
                    "product": str(ms),
                    "params": {
                        "task": "flagmanager",
                        "params": {"vis": str(ms), "mode": "restore", "versionname": "applycal_2"},
                    },
                    "measurement": {"mode": "restore", "versionname": "applycal_2"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "gaintable": [str(good_g)],
                        "applymode": "calflag",
                        "flagbackup": False,
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
            ],
        )
        recs_a = reduction_log.load_effective_records(wd_a)
        assert [r["tool"] for r in recs_a] == [
            "ms_flag_data",
            "ms_gaincal",
            "ms_applycal",
            "ms_tclean",
        ]
        assert recs_a[1]["outputs"]["product"] == str(good_g)
        assert recs_a[2]["params"]["gaintable"] == [str(good_g)]
        assert recs_a[3]["params"]["imagename"] == str(wd_a / "tgt")

        # Case B & C: Kept tclean (both savemodel='modelcolumn' and savemodel='none') before restore
        # preserves the preceding applycal.
        for savemodel in ("modelcolumn", "none"):
            wd_k = tmp_path / f"kept_before_restore_{savemodel}"
            wd_k.mkdir()
            img_k = wd_k / "img.image"
            img_k.mkdir()
            _append_stage_entries(
                wd_k,
                [
                    {
                        "stage": "applycal",
                        "product": str(ms),
                        "params": {
                            "ms_path": str(ms),
                            "field": "TARGET",
                            "gaintable": [str(good_g)],
                        },
                        "measurement": {"field": "TARGET", "applymode": "calflag"},
                    },
                    {
                        "stage": "tclean",
                        "product": str(img_k),
                        "params": {
                            "ms_path": str(ms),
                            "field": "TARGET",
                            "imagename": str(wd_k / "img"),
                            "savemodel": savemodel,
                        },
                    },
                    {
                        "stage": "ms_casa_task:flagmanager",
                        "product": str(ms),
                        "params": {
                            "task": "flagmanager",
                            "params": {
                                "vis": str(ms),
                                "mode": "restore",
                                "versionname": "applycal_1",
                            },
                        },
                        "measurement": {"mode": "restore", "versionname": "applycal_1"},
                    },
                ],
            )
            recs_k = reduction_log.load_effective_records(wd_k)
            assert [r["tool"] for r in recs_k] == ["ms_applycal", "ms_tclean"]

    def test_flagmanager_restore_versionname_scoping(self, tmp_path):
        ms = _make_ms(tmp_path / "obs.ms")
        gt = _make_caltable(tmp_path / "flux.G")

        # Direct boundary checks matching workflow_state.is_postcal_flag_restore_version
        for postcal_ver in (
            "before_rflag",
            "BEFORE_RFLAG_2",
            "before_postcal_flag",
            "before_postcal_flag_2",
            "postcal_backup",
        ):
            assert reduction_log._is_postcal_flag_restore_version(postcal_ver) is True
        for rollback_ver in (
            "",
            "   ",
            None,
            123,
            "applycal_1",
            "pre_selfcal",
            "pre_selfcal_1",
            "before_initial_rflag",
            "flagdata_1",
            "before_rflag_",
            "before_postcal_flag_",
            "postcal_",
            "before_rflagging",
            "custom_backup",
        ):
            assert reduction_log._is_postcal_flag_restore_version(rollback_ver) is False  # type: ignore[arg-type]

        # Postcal before_rflag restore is preserved in replay so rolled-back rflag flags are undone.
        wd_post = tmp_path / "postcal_restore"
        wd_post.mkdir()
        _append_stage_entries(
            wd_post,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "field": "TARGET", "gaintable": [str(gt)]},
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
                {
                    "stage": "rflag",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "field": "TARGET", "timedevscale": 3.0},
                },
                {
                    "stage": "ms_casa_task:flagmanager",
                    "product": str(ms),
                    "params": {
                        "task": "flagmanager",
                        "params": {
                            "vis": str(ms),
                            "mode": "restore",
                            "versionname": "BEFORE_RFLAG_2",
                        },
                    },
                    "measurement": {"mode": "restore", "versionname": "BEFORE_RFLAG_2"},
                },
                {
                    "stage": "rflag",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "field": "TARGET", "timedevscale": 5.0},
                },
            ],
        )
        recs_post = reduction_log.load_effective_records(wd_post)
        assert [r["tool"] for r in recs_post] == [
            "ms_applycal",
            "ms_apply_rflag",
            "ms_casa_task",
            "ms_apply_rflag",
        ]
        assert recs_post[2]["params"]["params"]["versionname"] == "BEFORE_RFLAG_2"

        # Non-postcal restores (pre_selfcal, empty, bare "postcal_", "before_rflagging") roll back applycal.
        for bad_ver in ("pre_selfcal", "", "postcal_", "before_rflagging"):
            wd_rb = tmp_path / f"rb_{bad_ver or 'empty'}"
            wd_rb.mkdir()
            _append_stage_entries(
                wd_rb,
                [
                    {
                        "stage": "applycal",
                        "product": str(ms),
                        "params": {"ms_path": str(ms), "field": "TARGET", "gaintable": [str(gt)]},
                        "measurement": {"field": "TARGET", "applymode": "calflag"},
                    },
                    {
                        "stage": "ms_casa_task:flagmanager",
                        "product": str(ms),
                        "params": {
                            "task": "flagmanager",
                            "params": {"vis": str(ms), "mode": "restore", "versionname": bad_ver},
                        },
                        "measurement": {"mode": "restore", "versionname": bad_ver},
                    },
                ],
            )
            assert reduction_log.load_effective_records(wd_rb) == []

    def test_initial_rflag_skip_no_model_not_consumer_while_normal_is(self, tmp_path):
        # Direct helper checks
        assert (
            reduction_log._is_corrected_consumer("initial_rflag", {"skip_no_model": True}) is False
        )
        assert reduction_log._is_model_consumer("initial_rflag", {"skip_no_model": True}) is False
        assert (
            reduction_log._is_corrected_consumer("initial_rflag", {}, {"mode": "skipped_no_model"})
            is False
        )
        assert (
            reduction_log._is_model_consumer("initial_rflag", {}, {"mode": "skipped_no_model"})
            is False
        )
        assert (
            reduction_log._is_corrected_consumer("initial_rflag", {"skip_no_model": False}) is True
        )
        assert reduction_log._is_model_consumer("initial_rflag", {"skip_no_model": False}) is True
        assert reduction_log._is_corrected_consumer("initial_rflag", {}) is True
        assert reduction_log._is_model_consumer("initial_rflag", {}) is True

        # End-to-end: skipped initial_rflag allows earlier setjy and initial_bandpass to deduplicate
        wd_skip = tmp_path / "skip_no_model"
        wd_skip.mkdir()
        cal_ms = _make_ms(wd_skip / "calibrators.ms")
        ig = _make_caltable(wd_skip / "init_gain.g")
        ibp = _make_caltable(wd_skip / "BP0.b")
        ib1 = {"ms_path": str(cal_ms), "applycal_field": "3C147", "ref_ant": "ea01"}
        ib2 = {"ms_path": str(cal_ms), "applycal_field": "3C147", "ref_ant": "ea02"}
        _append_stage_entries(
            wd_skip,
            [
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "usescratch": False},
                },
                {"stage": "initial_bandpass", "product": str(ig), "params": ib1},
                {"stage": "initial_bandpass", "product": str(ibp), "params": ib1},
                {"stage": "initial_bandpass", "product": str(cal_ms), "params": ib1},
                {
                    "stage": "initial_rflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C147", "skip_no_model": True},
                    "measurement": {"mode": "skipped_no_model", "field": "3C147"},
                },
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "usescratch": True},
                },
                {"stage": "initial_bandpass", "product": str(ig), "params": ib2},
                {"stage": "initial_bandpass", "product": str(ibp), "params": ib2},
                {"stage": "initial_bandpass", "product": str(cal_ms), "params": ib2},
            ],
        )
        recs_skip = reduction_log.load_effective_records(wd_skip)
        setjys = [r for r in recs_skip if r["tool"] == "ms_setjy"]
        ibs = [r for r in recs_skip if r["tool"] == "ms_initial_bandpass"]
        assert len(setjys) == 1 and setjys[0]["params"]["usescratch"] is True
        assert len(ibs) == 1 and ibs[0]["params"]["ref_ant"] == "ea02"
        assert any(r["tool"] == "ms_apply_initial_rflag" for r in recs_skip)

        # Measurement-only skipped_no_model also does not block overwriting applycal dedup
        wd_m = tmp_path / "skip_meas_only"
        wd_m.mkdir()
        gt = _make_caltable(wd_m / "flux.G")
        _append_stage_entries(
            wd_m,
            [
                {
                    "stage": "applycal",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C147", "gaintable": [str(gt)]},
                },
                {
                    "stage": "initial_rflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C147"},
                    "measurement": {"mode": "skipped_no_model"},
                },
                {
                    "stage": "applycal",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": str(cal_ms),
                        "field": "3C147",
                        "gaintable": [str(gt)],
                        "interp": ["nearest"],
                    },
                },
            ],
        )
        recs_m = reduction_log.load_effective_records(wd_m)
        assert [r["tool"] for r in recs_m] == ["ms_apply_initial_rflag", "ms_applycal"]
        assert recs_m[1]["params"]["interp"] == ["nearest"]

    def test_calonly_upper_bound_and_field_disjoint_pruning(self, tmp_path):
        ms = _make_ms(tmp_path / "full.ms")
        gt = _make_caltable(tmp_path / "flux.G")

        # Case A: diagnostic calonly(TARGET) -> flag_data -> calflag(TARGET) -> tclean(TARGET)
        wd_a = tmp_path / "calonly_bounded"
        wd_a.mkdir()
        img_a = wd_a / "tgt.image"
        img_a.mkdir()
        _append_stage_entries(
            wd_a,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "gaintable": [str(gt)],
                        "applymode": "calonly",
                    },
                    "measurement": {"field": "TARGET", "applymode": "calonly"},
                },
                {
                    "stage": "flag_data",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "antenna": "ea05", "reason": "bad ant"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "gaintable": [str(gt)],
                        "applymode": "calflag",
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(img_a),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "imagename": str(wd_a / "tgt"),
                        "savemodel": "modelcolumn",
                    },
                },
            ],
        )
        recs_a = reduction_log.load_effective_records(wd_a)
        assert [r["tool"] for r in recs_a] == ["ms_flag_data", "ms_applycal", "ms_tclean"]
        assert recs_a[1]["params"]["applymode"] == "calflag"

        # Case B: calonly(3C286) + applycal(TARGET) + tclean(TARGET) -> disjoint field drops calonly
        wd_b = tmp_path / "calonly_disjoint"
        wd_b.mkdir()
        img_b = wd_b / "tgt.image"
        img_b.mkdir()
        _append_stage_entries(
            wd_b,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "3C286",
                        "gaintable": [str(gt)],
                        "applymode": "calonly",
                    },
                    "measurement": {"field": "3C286", "applymode": "calonly"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "gaintable": [str(gt)],
                        "applymode": "calflag",
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(img_b),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "imagename": str(wd_b / "tgt"),
                        "savemodel": "modelcolumn",
                    },
                },
            ],
        )
        recs_b = reduction_log.load_effective_records(wd_b)
        assert [r["tool"] for r in recs_b] == ["ms_applycal", "ms_tclean"]
        assert recs_b[0]["params"]["field"] == "TARGET"

        # Case C: calonly(3C286) -> postcal_flag(3C286) -> calflag(3C286) keeps calonly
        wd_c = tmp_path / "calonly_consumed"
        wd_c.mkdir()
        _append_stage_entries(
            wd_c,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "3C286",
                        "gaintable": [str(gt)],
                        "applymode": "calonly",
                    },
                    "measurement": {"field": "3C286", "applymode": "calonly"},
                },
                {
                    "stage": "postcal_flag",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "3C286",
                        "datacolumn": "residual",
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "3C286",
                        "gaintable": [str(gt)],
                        "applymode": "calflag",
                    },
                    "measurement": {"field": "3C286", "applymode": "calflag"},
                },
            ],
        )
        recs_c = reduction_log.load_effective_records(wd_c)
        assert [r["tool"] for r in recs_c] == ["ms_applycal", "ms_postcal_flag", "ms_applycal"]
        assert recs_c[0]["params"]["applymode"] == "calonly"

        # Case D: superset field covers subset calonly, while numeric/glob/bracket tokens stay conservative
        assert reduction_log._field_sel_covers("SRC_1, SRC_2", "SRC_1") is True
        assert reduction_log._field_sel_covers("   ", "SRC_1") is True
        assert reduction_log._field_sels_may_overlap("3C286", "TARGET") is False
        assert reduction_log._field_sels_may_overlap("0", "TARGET") is True
        assert reduction_log._field_sels_may_overlap("SRC[01]", "TARGET") is True
        assert reduction_log._field_sels_may_overlap('"3C286"', "TARGET") is True

    def test_selfcal_rollback_prunes_orphan_pcal_flag_and_collapses_duplicate_applycal(
        self, tmp_path
    ):
        # Case A: Standard S6 rollback with flag_caltable(pcal1.g) + duplicate post-rollback applycal
        wd_a = tmp_path / "s6_standard"
        wd_a.mkdir()
        ms = _make_ms(tmp_path / "obs.ms")
        flux_g = _make_caltable(wd_a / "flux.G")
        pcal1 = _make_caltable(wd_a / "pcal1.g")
        pcal2 = _make_caltable(wd_a / "pcal2.g")
        base_img = wd_a / "src.image"
        base_img.mkdir()
        rej = wd_a / "rejected"
        rej.mkdir()
        (rej / "src_sc1.image").mkdir()

        _append_stage_entries(
            wd_a,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "gaintable": [str(flux_g)],
                        "applymode": "calflag",
                        "flagbackup": True,
                    },
                    "measurement": {"field": "SRC", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(base_img),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "imagename": str(wd_a / "src"),
                        "savemodel": "modelcolumn",
                    },
                },
                {
                    "stage": "gaincal",
                    "product": str(pcal1),
                    "params": {
                        "ms_path": str(ms),
                        "caltable": str(pcal1),
                        "gaintable": [str(flux_g)],
                    },
                },
                {
                    "stage": "flag_caltable",
                    "product": str(pcal1),
                    "params": {"caltable_path": str(pcal1), "mode": None},
                    "measurement": {"mode": "rflag"},
                },
                {
                    "stage": "gaincal",
                    "product": str(pcal2),
                    "params": {
                        "ms_path": str(ms),
                        "caltable": str(pcal2),
                        "gaintable": [str(flux_g), str(pcal1)],
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "gaintable": [str(flux_g), str(pcal2)],
                        "applymode": "calflag",
                        "flagbackup": True,
                    },
                    "measurement": {"field": "SRC", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(wd_a / "src_sc1.image"),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "imagename": str(wd_a / "src_sc1"),
                        "savemodel": "none",
                    },
                },
                {
                    "stage": "ms_casa_task:flagmanager",
                    "product": str(ms),
                    "params": {
                        "task": "flagmanager",
                        "params": {"vis": str(ms), "mode": "restore", "versionname": "applycal_1"},
                    },
                    "measurement": {"mode": "restore", "versionname": "applycal_1"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "gaintable": [str(flux_g)],
                        "applymode": "calflag",
                        "flagbackup": False,
                    },
                    "measurement": {"field": "SRC", "applymode": "calflag"},
                },
            ],
        )
        recs_a = reduction_log.load_effective_records(wd_a)
        assert [r["tool"] for r in recs_a] == ["ms_applycal", "ms_tclean"]
        assert recs_a[0]["params"]["gaintable"] == [str(flux_g)]

        # Case B: Pre-calibrated DATA-only split MS S6 rollback using unity.g
        wd_b = tmp_path / "s6_precal_split"
        wd_b.mkdir()
        pcal_b = _make_caltable(wd_b / "pcal1.g")
        unity_b = _make_caltable(wd_b / "unity.g")
        base_b = wd_b / "split.image"
        base_b.mkdir()
        rej_b = wd_b / "rejected"
        rej_b.mkdir()
        (rej_b / "split_sc1.image").mkdir()
        _append_stage_entries(
            wd_b,
            [
                {
                    "stage": "tclean",
                    "product": str(base_b),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "datacolumn": "data",
                        "imagename": str(wd_b / "split"),
                        "savemodel": "modelcolumn",
                    },
                },
                {
                    "stage": "gaincal",
                    "product": str(pcal_b),
                    "params": {"ms_path": str(ms), "caltable": str(pcal_b), "gaintable": []},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "gaintable": [str(pcal_b)],
                        "parang": False,
                    },
                    "measurement": {"field": "SRC", "applymode": "calflag", "parang": False},
                },
                {
                    "stage": "tclean",
                    "product": str(wd_b / "split_sc1.image"),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "datacolumn": "corrected",
                        "imagename": str(wd_b / "split_sc1"),
                        "savemodel": "none",
                    },
                },
                {
                    "stage": "ms_casa_task:flagmanager",
                    "product": str(ms),
                    "params": {
                        "task": "flagmanager",
                        "params": {"vis": str(ms), "mode": "restore", "versionname": "applycal_1"},
                    },
                    "measurement": {"mode": "restore", "versionname": "applycal_1"},
                },
                {
                    "stage": "ms_casa_task:gencal",
                    "product": str(unity_b),
                    "params": {
                        "task": "gencal",
                        "params": {
                            "vis": str(ms),
                            "caltable": str(unity_b),
                            "caltype": "amp",
                            "parameter": [1.0],
                        },
                        "workdir": str(wd_b),
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "gaintable": [str(unity_b)],
                        "parang": False,
                    },
                    "measurement": {"field": "SRC", "applymode": "calflag", "parang": False},
                },
            ],
        )
        recs_b = reduction_log.load_effective_records(wd_b)
        assert [r["tool"] for r in recs_b] == ["ms_tclean", "ms_casa_task", "ms_applycal"]
        assert recs_b[1]["outputs"]["product"] == str(unity_b)
        assert recs_b[2]["params"]["gaintable"] == [str(unity_b)]

    def test_partial_reductions_and_external_or_shared_caltables_never_pruned(self, tmp_path):
        ms = _make_ms(tmp_path / "full.ms")
        ms2 = _make_ms(tmp_path / "other.ms")
        cal_ms = _make_ms(tmp_path / "calibrators.ms")

        # 1. In-progress reduction with no applycal yet (and with trailing diagnostic calonly)
        for with_calonly in (False, True):
            wd_p = tmp_path / f"partial_{with_calonly}"
            wd_p.mkdir()
            bp = _make_caltable(wd_p / "BP.B")
            g = _make_caltable(wd_p / "gain.G")
            entries = [
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms)},
                },
                {
                    "stage": "bandpass",
                    "product": str(bp),
                    "params": {"ms_path": str(cal_ms), "caltable": str(bp)},
                },
                {
                    "stage": "gaincal",
                    "product": str(g),
                    "params": {
                        "ms_path": str(cal_ms),
                        "caltable": str(g),
                        "gaintable": [str(bp)],
                    },
                },
            ]
            if with_calonly:
                entries.append(
                    {
                        "stage": "applycal",
                        "product": str(cal_ms),
                        "params": {
                            "ms_path": str(cal_ms),
                            "field": "3C286",
                            "gaintable": [str(bp), str(g)],
                            "applymode": "calonly",
                        },
                        "measurement": {"field": "3C286", "applymode": "calonly"},
                    }
                )
            _append_stage_entries(wd_p, entries)
            recs_p = reduction_log.load_effective_records(wd_p)
            assert [r["tool"] for r in recs_p] == ["ms_setjy", "ms_bandpass", "ms_gaincal"]

        # 2. Mid-recovery stale_table re-solve with no subsequent applycal yet keeps K0.K & G1(inf)
        wd_stale = tmp_path / "mid_recovery_stale"
        wd_stale.mkdir()
        k0 = _make_caltable(wd_stale / "K0.K")
        g1 = _make_caltable(wd_stale / "G1.G")
        _append_stage_entries(
            wd_stale,
            [
                {
                    "stage": "gaincal",
                    "product": str(k0),
                    "params": {"ms_path": str(cal_ms), "caltable": str(k0), "gaintype": "K"},
                },
                {
                    "stage": "gaincal",
                    "product": str(g1),
                    "params": {"ms_path": str(cal_ms), "caltable": str(g1), "solint": "60s"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "gaintable": [str(k0), str(g1)],
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
                {
                    "stage": "gaincal",
                    "product": str(g1),
                    "params": {"ms_path": str(cal_ms), "caltable": str(g1), "solint": "inf"},
                },
            ],
        )
        recs_stale = reduction_log.load_effective_records(wd_stale)
        assert [r["outputs"]["product"] for r in recs_stale] == [str(k0), str(g1)]
        assert recs_stale[1]["params"]["solint"] == "inf"

        # 3. Paused C13r restore with no replacement applycal yet preserves full K->B->G->flux.G chain
        wd_c13r = tmp_path / "c13r_paused"
        wd_c13r.mkdir()
        k = _make_caltable(wd_c13r / "delay.K")
        b = _make_caltable(wd_c13r / "BP.B")
        g = _make_caltable(wd_c13r / "gain.G")
        f = _make_caltable(wd_c13r / "flux.G")
        _append_stage_entries(
            wd_c13r,
            [
                {
                    "stage": "gaincal",
                    "product": str(k),
                    "params": {"ms_path": str(cal_ms), "caltable": str(k), "gaintype": "K"},
                },
                {
                    "stage": "bandpass",
                    "product": str(b),
                    "params": {
                        "ms_path": str(cal_ms),
                        "caltable": str(b),
                        "gaintable": [str(k)],
                    },
                },
                {
                    "stage": "gaincal",
                    "product": str(g),
                    "params": {
                        "ms_path": str(cal_ms),
                        "caltable": str(g),
                        "gaintable": [str(k), str(b)],
                    },
                },
                {
                    "stage": "fluxscale",
                    "product": str(f),
                    "params": {
                        "ms_path": str(cal_ms),
                        "caltable": str(g),
                        "fluxtable": str(f),
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "3C286",
                        "gaintable": [str(k), str(b), str(f)],
                    },
                    "measurement": {"field": "3C286", "applymode": "calflag"},
                },
                {
                    "stage": "ms_casa_task:flagmanager",
                    "product": str(ms),
                    "params": {
                        "task": "flagmanager",
                        "params": {"vis": str(ms), "mode": "restore", "versionname": "applycal_1"},
                    },
                    "measurement": {"mode": "restore", "versionname": "applycal_1"},
                },
            ],
        )
        recs_c13r = reduction_log.load_effective_records(wd_c13r)
        assert [r["tool"] for r in recs_c13r] == [
            "ms_gaincal",
            "ms_bandpass",
            "ms_gaincal",
            "ms_fluxscale",
        ]

        # 4. Caltable applied by a rolled-back applycal AND a kept applycal on another MS stays kept;
        #    standalone flag_caltable(external.G) stays kept even after a rolled-back applycal.
        wd_shared = tmp_path / "shared_and_external"
        wd_shared.mkdir()
        pcal_s = _make_caltable(wd_shared / "pcal1.g")
        ext_g = _make_caltable(wd_shared / "external.G")
        base_g = _make_caltable(wd_shared / "base.G")
        _append_stage_entries(
            wd_shared,
            [
                {
                    "stage": "flag_caltable",
                    "product": str(ext_g),
                    "params": {"caltable_path": str(ext_g), "mode": None},
                    "measurement": {"mode": "rflag"},
                },
                {
                    "stage": "gaincal",
                    "product": str(pcal_s),
                    "params": {"ms_path": str(ms), "caltable": str(pcal_s)},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "gaintable": [str(ext_g), str(pcal_s)],
                    },
                    "measurement": {"field": "SRC", "applymode": "calflag"},
                },
                {
                    "stage": "ms_casa_task:flagmanager",
                    "product": str(ms),
                    "params": {
                        "task": "flagmanager",
                        "params": {"vis": str(ms), "mode": "restore", "versionname": "applycal_1"},
                    },
                    "measurement": {"mode": "restore", "versionname": "applycal_1"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "SRC",
                        "gaintable": [str(base_g)],
                    },
                    "measurement": {"field": "SRC", "applymode": "calflag"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms2),
                    "params": {
                        "ms_path": str(ms2),
                        "field": "SRC",
                        "gaintable": [str(pcal_s)],
                    },
                    "measurement": {"field": "SRC", "applymode": "calflag"},
                },
            ],
        )
        recs_shared = reduction_log.load_effective_records(wd_shared)
        assert [r["tool"] for r in recs_shared] == [
            "ms_flag_caltable",
            "ms_gaincal",
            "ms_applycal",
            "ms_applycal",
        ]
        assert recs_shared[0]["outputs"]["product"] == str(ext_g)
        assert recs_shared[1]["outputs"]["product"] == str(pcal_s)

    def test_forward_duplicate_applycal_defaults_all_fields_and_invalidation(self, tmp_path):
        full_ms = _make_ms(tmp_path / "full.ms")
        cal_ms = _make_ms(tmp_path / "calibrators.ms")
        flux_g = _make_caltable(tmp_path / "flux.G")

        # Case A: field="" + applycal defaults collapse across tclean
        wd_a = tmp_path / "dup_defaults"
        wd_a.mkdir()
        img_a = wd_a / "all.image"
        img_a.mkdir()
        _append_stage_entries(
            wd_a,
            [
                {
                    "stage": "applycal",
                    "product": str(full_ms),
                    "params": {
                        "ms_path": str(full_ms),
                        "field": "",
                        "gaintable": [str(flux_g)],
                        "flagbackup": True,
                    },
                    "measurement": {"field": "", "applymode": "calflag", "parang": True},
                },
                {
                    "stage": "tclean",
                    "product": str(img_a),
                    "params": {
                        "ms_path": str(full_ms),
                        "imagename": str(wd_a / "all"),
                        "savemodel": "modelcolumn",
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(full_ms),
                    "params": {
                        "ms_path": str(full_ms),
                        "field": "  ",
                        "gaintable": [str(flux_g)],
                        "gainfield": [""],
                        "interp": ["linear"],
                        "spwmap": [[]],
                        "calwt": False,
                        "applymode": "calflag",
                        "parang": True,
                        "flagbackup": False,
                        "debug": False,
                        "debug_params": None,
                    },
                    "measurement": {"field": "", "applymode": "calflag", "parang": True},
                },
            ],
        )
        recs_a = reduction_log.load_effective_records(wd_a)
        assert [r["tool"] for r in recs_a] == ["ms_applycal", "ms_tclean"]

        # Case B: Cross-MS caltable re-solve on calibrators.ms invalidates active applycal on full.ms
        wd_b = tmp_path / "cross_ms_invalidate"
        wd_b.mkdir()
        img_b = wd_b / "tgt.image"
        img_b.mkdir()
        _append_stage_entries(
            wd_b,
            [
                {
                    "stage": "gaincal",
                    "product": str(flux_g),
                    "params": {"ms_path": str(cal_ms), "caltable": str(flux_g), "solint": "60s"},
                },
                {
                    "stage": "applycal",
                    "product": str(full_ms),
                    "params": {
                        "ms_path": str(full_ms),
                        "field": "TARGET",
                        "gaintable": [str(flux_g)],
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(img_b),
                    "params": {
                        "ms_path": str(full_ms),
                        "field": "TARGET",
                        "imagename": str(wd_b / "tgt"),
                        "savemodel": "modelcolumn",
                    },
                },
                {
                    "stage": "gaincal",
                    "product": str(flux_g),
                    "params": {"ms_path": str(cal_ms), "caltable": str(flux_g), "solint": "inf"},
                },
                {
                    "stage": "applycal",
                    "product": str(full_ms),
                    "params": {
                        "ms_path": str(full_ms),
                        "field": "TARGET",
                        "gaintable": [str(flux_g)],
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
            ],
        )
        recs_b = reduction_log.load_effective_records(wd_b)
        assert [r["tool"] for r in recs_b] == [
            "ms_gaincal",
            "ms_applycal",
            "ms_tclean",
            "ms_gaincal",
            "ms_applycal",
        ]

        # Case C: flag_data on full.ms between two identical applycals keeps both
        wd_c = tmp_path / "flag_data_invalidates"
        wd_c.mkdir()
        _append_stage_entries(
            wd_c,
            [
                {
                    "stage": "applycal",
                    "product": str(full_ms),
                    "params": {
                        "ms_path": str(full_ms),
                        "field": "TARGET",
                        "gaintable": [str(flux_g)],
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
                {
                    "stage": "flag_data",
                    "product": str(full_ms),
                    "params": {"ms_path": str(full_ms), "antenna": "ea01", "reason": "bad ant"},
                },
                {
                    "stage": "applycal",
                    "product": str(full_ms),
                    "params": {
                        "ms_path": str(full_ms),
                        "field": "TARGET",
                        "gaintable": [str(flux_g)],
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
            ],
        )
        recs_c = reduction_log.load_effective_records(wd_c)
        assert [r["tool"] for r in recs_c] == ["ms_applycal", "ms_flag_data", "ms_applycal"]

    def test_tclean_quarantined_imagename_with_glob_metacharacters(self, tmp_path):
        ms = _make_ms(tmp_path / "obs.ms")

        # Literal match on metacharacters '[', ']', '*', '?' prunes quarantined attempt
        wd_hit = tmp_path / "glob_hit"
        wd_hit.mkdir()
        rej_hit = wd_hit / "rejected"
        rej_hit.mkdir()
        (rej_hit / "src[1]*?_sc1.attempt1.image").mkdir()
        _append_stage_entries(
            wd_hit,
            [
                {
                    "stage": "tclean",
                    "product": str(wd_hit / "src[1]*?_sc1.image"),
                    "params": {
                        "ms_path": str(ms),
                        "imagename": str(wd_hit / "src[1]*?_sc1"),
                        "savemodel": "none",
                    },
                }
            ],
        )
        assert reduction_log.load_effective_records(wd_hit) == []

        # Non-matching rejected file must not falsely match metacharacters as wildcards
        wd_miss = tmp_path / "glob_miss"
        wd_miss.mkdir()
        rej_miss = wd_miss / "rejected"
        rej_miss.mkdir()
        (rej_miss / "src1xx_sc1.attempt1.image").mkdir()
        _append_stage_entries(
            wd_miss,
            [
                {
                    "stage": "tclean",
                    "product": str(wd_miss / "src[1]*?_sc1.image"),
                    "params": {
                        "ms_path": str(ms),
                        "imagename": str(wd_miss / "src[1]*?_sc1"),
                        "savemodel": "none",
                    },
                }
            ],
        )
        recs_miss = reduction_log.load_effective_records(wd_miss)
        assert len(recs_miss) == 1
        assert recs_miss[0]["tool"] == "ms_tclean"

    def test_spw_aware_applycal_dedup_patterns_and_fail_safe(self, tmp_path):
        ms = _make_ms(tmp_path / "full.ms")
        g1 = _make_caltable(tmp_path / "b1.G")
        g2 = _make_caltable(tmp_path / "b2.G")
        g3 = _make_caltable(tmp_path / "b3.G")

        def _ap(spw, gt, **extra):
            params = {
                "ms_path": str(ms),
                "field": extra.pop("field", "TARGET"),
                "gaintable": [str(gt)],
                **({"spw": spw} if spw is not None else {}),
                **extra,
            }
            meas = {
                "field": params["field"],
                "applymode": params.get("applymode", "calflag"),
                **({"spw": spw} if spw is not None else {}),
            }
            return {"stage": "applycal", "product": str(ms), "params": params, "measurement": meas}

        # 1. Disjoint (0~7 + 8~15), overlapping (0~7 + 4~11), narrowing ('' + 0~7) ALL kept.
        for label, seq, expected_spws in (
            ("disjoint", [_ap("0~7", g1), _ap("8~15", g2)], ["0~7", "8~15"]),
            ("overlapping", [_ap("0~7", g1), _ap("4~11", g2)], ["0~7", "4~11"]),
            ("narrowing", [_ap("", g1), _ap("0~7", g2)], ["", "0~7"]),
            # Widening (0~7 -> '') drops earlier cleanly.
            ("widening", [_ap("0~7", g1), _ap("", g2)], [""]),
            # Interleaved re-apply (0~7 -> 8~15 -> 0~7) drops first 0~7 and keeps [8~15, 0~7].
            (
                "interleaved_reapply",
                [_ap("0~7", g1), _ap("8~15", g2), _ap("0~7", g3)],
                ["8~15", "0~7"],
            ),
            # Unparseable CASA SPW syntax fails safe: never drops!
            ("unparseable_neg_then_range", [_ap("!0", g1), _ap("1~7", g2)], ["!0", "1~7"]),
            ("unparseable_range_then_neg", [_ap("1~7", g1), _ap("!0", g2)], ["1~7", "!0"]),
            (
                "unparseable_freq",
                [_ap("1.4~1.6GHz", g1), _ap("0~7", g2)],
                ["1.4~1.6GHz", "0~7"],
            ),
        ):
            wd = tmp_path / f"ap_{label}"
            wd.mkdir()
            _append_stage_entries(wd, seq)
            recs = reduction_log.load_effective_records(wd)
            assert [r["params"].get("spw", "") for r in recs] == expected_spws, label

        # 2. Malformed non-string spw=42 fails safe: never drops even identical 42+42.
        wd_bad = tmp_path / "ap_malformed"
        wd_bad.mkdir()
        _append_stage_entries(
            wd_bad,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "gaintable": [str(g1)],
                        "spw": 42,
                    },
                    "measurement": {"field": "TARGET", "spw": 42},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "gaintable": [str(g1)],
                        "spw": 42,
                    },
                    "measurement": {"field": "TARGET", "spw": 42},
                },
            ],
        )
        assert len(reduction_log.load_effective_records(wd_bad)) == 2

        # 3. Sparse record missing "field" is NOT dropped by a later field="" applycal.
        wd_sparse = tmp_path / "ap_sparse"
        wd_sparse.mkdir()
        _append_stage_entries(
            wd_sparse,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {"ms_path": str(ms), "gaintable": [str(g1)]},
                    "measurement": {"applymode": "calflag"},
                },
                _ap("", g2, field=""),
            ],
        )
        assert len(reduction_log.load_effective_records(wd_sparse)) == 2

    def test_spw_scoped_calonly_hi_rollback_orphan_guard_and_initial_bandpass(self, tmp_path):
        ms = _make_ms(tmp_path / "full.ms")
        cal_ms = _make_ms(tmp_path / "calibrators.ms")
        b1_g = _make_caltable(tmp_path / "band1.G")
        b2_g = _make_caltable(tmp_path / "band2.G")
        good_b1 = _make_caltable(tmp_path / "good_band1.G")

        # 1. calonly(0~7) -> calflag(8~15) -> tclean(0~7) KEEPS calonly(0~7)!
        wd_keep = tmp_path / "calonly_keep_spw"
        wd_keep.mkdir()
        img_k = wd_keep / "b1.image"
        img_k.mkdir()
        _append_stage_entries(
            wd_keep,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "0~7",
                        "gaintable": [str(b1_g)],
                        "applymode": "calonly",
                    },
                    "measurement": {"field": "TARGET", "spw": "0~7", "applymode": "calonly"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "8~15",
                        "gaintable": [str(b2_g)],
                        "applymode": "calflag",
                    },
                    "measurement": {"field": "TARGET", "spw": "8~15", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(img_k),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "0~7",
                        "imagename": str(wd_keep / "b1"),
                        "savemodel": "none",
                    },
                },
            ],
        )
        recs_k = reduction_log.load_effective_records(wd_keep)
        assert [r["tool"] for r in recs_k] == ["ms_applycal", "ms_applycal", "ms_tclean"]
        assert recs_k[0]["params"]["applymode"] == "calonly"

        # Same sequence with reader on disjoint 8~15 DROPS calonly(0~7).
        wd_drop = tmp_path / "calonly_drop_spw"
        wd_drop.mkdir()
        img_d = wd_drop / "b2.image"
        img_d.mkdir()
        _append_stage_entries(
            wd_drop,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "0~7",
                        "gaintable": [str(b1_g)],
                        "applymode": "calonly",
                    },
                    "measurement": {"field": "TARGET", "spw": "0~7", "applymode": "calonly"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "8~15",
                        "gaintable": [str(b2_g)],
                        "applymode": "calflag",
                    },
                    "measurement": {"field": "TARGET", "spw": "8~15", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(img_d),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "8~15",
                        "imagename": str(wd_drop / "b2"),
                        "savemodel": "none",
                    },
                },
            ],
        )
        recs_d = reduction_log.load_effective_records(wd_drop)
        assert [r["tool"] for r in recs_d] == ["ms_applycal", "ms_tclean"]
        assert recs_d[0]["params"]["spw"] == "8~15"

        # 2. Rolled-back 0~7 followed by kept 8~15 MUST NOT orphan-prune band1.G!
        wd_rb = tmp_path / "rollback_no_orphan_cascade"
        wd_rb.mkdir()
        _append_stage_entries(
            wd_rb,
            [
                {
                    "stage": "gaincal",
                    "product": str(b1_g),
                    "params": {"ms_path": str(cal_ms), "caltable": str(b1_g), "spw": "0~7"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "0~7",
                        "gaintable": [str(b1_g)],
                    },
                    "measurement": {"field": "TARGET", "spw": "0~7", "applymode": "calflag"},
                },
                {
                    "stage": "ms_casa_task:flagmanager",
                    "product": str(ms),
                    "params": {
                        "task": "flagmanager",
                        "params": {"vis": str(ms), "mode": "restore", "versionname": "applycal_1"},
                    },
                    "measurement": {"mode": "restore", "versionname": "applycal_1"},
                },
                {
                    "stage": "gaincal",
                    "product": str(b2_g),
                    "params": {"ms_path": str(cal_ms), "caltable": str(b2_g), "spw": "8~15"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "8~15",
                        "gaintable": [str(b2_g)],
                    },
                    "measurement": {"field": "TARGET", "spw": "8~15", "applymode": "calflag"},
                },
            ],
        )
        recs_rb = reduction_log.load_effective_records(wd_rb)
        assert [r["tool"] for r in recs_rb] == ["ms_gaincal", "ms_gaincal", "ms_applycal"]
        assert recs_rb[0]["outputs"]["product"] == str(b1_g)
        assert recs_rb[1]["outputs"]["product"] == str(b2_g)

        # Replacement on overlapping 0~7 DOES cleanly orphan-prune rolled-back band1.G!
        wd_rb2 = tmp_path / "rollback_same_spw_prunes"
        wd_rb2.mkdir()
        _append_stage_entries(
            wd_rb2,
            [
                {
                    "stage": "gaincal",
                    "product": str(b1_g),
                    "params": {"ms_path": str(cal_ms), "caltable": str(b1_g), "spw": "0~7"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "0~7",
                        "gaintable": [str(b1_g)],
                    },
                    "measurement": {"field": "TARGET", "spw": "0~7", "applymode": "calflag"},
                },
                {
                    "stage": "ms_casa_task:flagmanager",
                    "product": str(ms),
                    "params": {
                        "task": "flagmanager",
                        "params": {"vis": str(ms), "mode": "restore", "versionname": "applycal_1"},
                    },
                    "measurement": {"mode": "restore", "versionname": "applycal_1"},
                },
                {
                    "stage": "gaincal",
                    "product": str(good_b1),
                    "params": {"ms_path": str(cal_ms), "caltable": str(good_b1), "spw": "0~7"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "0~7",
                        "gaintable": [str(good_b1)],
                    },
                    "measurement": {"field": "TARGET", "spw": "0~7", "applymode": "calflag"},
                },
            ],
        )
        recs_rb2 = reduction_log.load_effective_records(wd_rb2)
        assert [r["tool"] for r in recs_rb2] == ["ms_gaincal", "ms_applycal"]
        assert recs_rb2[0]["outputs"]["product"] == str(good_b1)

        # 3. initial_bandpass all_spw scoped against disjoint vs overlapping initial_rflag.
        wd_ib = tmp_path / "ib_all_spw_disjoint"
        wd_ib.mkdir()
        ib_g = _make_caltable(wd_ib / "init.g")
        ib_b = _make_caltable(wd_ib / "init.b")
        p1 = {"ms_path": str(cal_ms), "workdir": str(wd_ib), "all_spw": "0~7", "ref_ant": "ea01"}
        p2 = {"ms_path": str(cal_ms), "workdir": str(wd_ib), "all_spw": "0~7", "ref_ant": "ea02"}
        _append_stage_entries(
            wd_ib,
            [
                {"stage": "initial_bandpass", "product": str(ib_g), "params": p1},
                {"stage": "initial_bandpass", "product": str(ib_b), "params": p1},
                {"stage": "initial_bandpass", "product": str(cal_ms), "params": p1},
                {
                    "stage": "initial_rflag",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C147", "spw": "8~15"},
                    "measurement": {"field": "3C147", "spw": "8~15"},
                },
                {"stage": "initial_bandpass", "product": str(ib_g), "params": p2},
                {"stage": "initial_bandpass", "product": str(ib_b), "params": p2},
                {"stage": "initial_bandpass", "product": str(cal_ms), "params": p2},
            ],
        )
        recs_ib = reduction_log.load_effective_records(wd_ib)
        assert [r["tool"] for r in recs_ib] == ["ms_apply_initial_rflag", "ms_initial_bandpass"]
        assert recs_ib[1]["params"]["ref_ant"] == "ea02"

    def test_spw_forward_eviction_canonical_sig_and_setjy_dedup(self, tmp_path):
        ms = _make_ms(tmp_path / "full.ms")
        cal_ms = _make_ms(tmp_path / "calibrators.ms")
        b1_g = _make_caltable(tmp_path / "b1.G")
        b2_g = _make_caltable(tmp_path / "b2.G")

        # 1. Forward-pass eviction is SPW-scoped AND canonicalizes "0, 1" == "0~1" & "*" == "".
        wd_f = tmp_path / "fwd_spw"
        wd_f.mkdir()
        img_f = wd_f / "src.image"
        img_f.mkdir()
        _append_stage_entries(
            wd_f,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "0, 1",
                        "gaintable": [str(b1_g)],
                    },
                    "measurement": {"field": "TARGET", "spw": "0,1", "applymode": "calflag"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "8~15",
                        "gaintable": [str(b2_g)],
                    },
                    "measurement": {"field": "TARGET", "spw": "8~15", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(img_f),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "imagename": str(wd_f / "src"),
                        "savemodel": "modelcolumn",
                    },
                },
                # Exact semantic duplicate of first applycal ("0~1" == "0, 1"), NOT evicted by 8~15!
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "0~1",
                        "gaintable": [str(b1_g)],
                    },
                    "measurement": {"field": "TARGET", "spw": "0~1", "applymode": "calflag"},
                },
            ],
        )
        recs_f = reduction_log.load_effective_records(wd_f)
        assert [r["tool"] for r in recs_f] == ["ms_applycal", "ms_applycal", "ms_tclean"]

        # "*" == "" canonical sig collapse across tclean (incl. measurement-only spw).
        wd_star = tmp_path / "fwd_star"
        wd_star.mkdir()
        img_s = wd_star / "star.image"
        img_s.mkdir()
        _append_stage_entries(
            wd_star,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "gaintable": [str(b1_g)],
                    },
                    "measurement": {"field": "TARGET", "spw": "*", "applymode": "calflag"},
                },
                {
                    "stage": "tclean",
                    "product": str(img_s),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "imagename": str(wd_star / "star"),
                        "savemodel": "modelcolumn",
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "params": {
                        "ms_path": str(ms),
                        "field": "TARGET",
                        "spw": "",
                        "gaintable": [str(b1_g)],
                    },
                    "measurement": {"field": "TARGET", "applymode": "calflag"},
                },
            ],
        )
        recs_star = reduction_log.load_effective_records(wd_star)
        assert [r["tool"] for r in recs_star] == ["ms_applycal", "ms_tclean"]

        # 2. setjy_polcal & setjy SPW-cover dedup (disjoint, interleaved reapply, widening,
        #    and full_pol-narrowed measurement["spw"]).
        wd_sj = tmp_path / "setjy_spw"
        wd_sj.mkdir()
        _append_stage_entries(
            wd_sj,
            [
                # Disjoint setjy_polcal: 0~7 then 8~15 then 0~7 -> first 0~7 dropped, [8~15, 0~7] kept.
                {
                    "stage": "setjy_polcal",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": str(cal_ms),
                        "field": "3C286",
                        "spw": "0~7",
                        "polindex_deg": 1,
                    },
                    "measurement": {"field": "3C286", "spw": "0~7"},
                },
                {
                    "stage": "setjy_polcal",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": str(cal_ms),
                        "field": "3C286",
                        "spw": "8~15",
                        "polindex_deg": 2,
                    },
                    "measurement": {"field": "3C286", "spw": "8~15"},
                },
                {
                    "stage": "setjy_polcal",
                    "product": str(cal_ms),
                    "params": {
                        "ms_path": str(cal_ms),
                        "field": "3C286",
                        "spw": "0~7",
                        "polindex_deg": 3,
                    },
                    "measurement": {"field": "3C286", "spw": "0~7"},
                },
                # Disjoint setjy: 0~7 and 8~15 both preserved!
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "spw": "0~7", "usescratch": True},
                    "measurement": {"spw": "0~7"},
                },
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "spw": "8~15", "usescratch": True},
                    "measurement": {"spw": "8~15"},
                },
            ],
        )
        recs_sj = reduction_log.load_effective_records(wd_sj)
        polcals = [r for r in recs_sj if r["tool"] == "ms_setjy_polcal"]
        setjys = [r for r in recs_sj if r["tool"] == "ms_setjy"]
        assert [(r["params"]["spw"], r["params"]["polindex_deg"]) for r in polcals] == [
            ("8~15", 2),
            ("0~7", 3),
        ]
        assert [r["params"]["spw"] for r in setjys] == ["0~7", "8~15"]

        # setjy_polcal with measurement["spw"]="2~9" (narrowed from params["spw"]="0~9")
        # must NOT falsely drop an earlier setjy_polcal(spw="0~1")!
        wd_nar = tmp_path / "setjy_polcal_narrow_meas"
        wd_nar.mkdir()
        _append_stage_entries(
            wd_nar,
            [
                {
                    "stage": "setjy_polcal",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C286", "spw": "0~1"},
                    "measurement": {"field": "3C286", "spw": "0~1"},
                },
                {
                    "stage": "setjy_polcal",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "field": "3C286", "spw": "0~9"},
                    "measurement": {"field": "3C286", "spw": "2~9"},
                },
            ],
        )
        assert len(reduction_log.load_effective_records(wd_nar)) == 2

        # Widening setjy(0~7 -> "") drops the earlier narrower setjy.
        wd_wide = tmp_path / "setjy_wide"
        wd_wide.mkdir()
        _append_stage_entries(
            wd_wide,
            [
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "spw": "0~7", "usescratch": False},
                    "measurement": {"spw": "0~7"},
                },
                {
                    "stage": "setjy",
                    "product": str(cal_ms),
                    "params": {"ms_path": str(cal_ms), "spw": "", "usescratch": True},
                    "measurement": {"spw": ""},
                },
            ],
        )
        recs_wide = reduction_log.load_effective_records(wd_wide)
        assert len(recs_wide) == 1 and recs_wide[0]["params"]["usescratch"] is True
