"""
Unit tests for ms_apply_preflag and ms_online_flag_stats.

No CASA required. Tests cover:
- _build_cmds_content: flag command list construction
- online_flags.run: text parsing logic
- preflag.run: workdir validation, script/cmds file creation
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from ms_modify.preflag import _build_cmds_content

# ---------------------------------------------------------------------------
# _build_cmds_content
# ---------------------------------------------------------------------------


class TestBuildCmdsContent:
    def test_no_online_file_includes_shadow_clip_extend(self):
        content = _build_cmds_content("", 0.0, True)
        lines = [ln for ln in content.splitlines() if ln.strip()]
        assert any("shadow" in ln for ln in lines)
        assert any("clip" in ln for ln in lines)
        assert any("extend" in ln for ln in lines)

    def test_quack_default_5s_at_scan_start(self):
        content = _build_cmds_content("", 0.0, True)
        assert "mode='quack' quackinterval=5.0 quackmode='beg'" in content

    def test_quack_zero_disables(self):
        assert "quack" not in _build_cmds_content("", 0.0, True, quack_interval_s=0.0)

    def test_do_tfcrop_true_includes_tfcrop(self):
        content = _build_cmds_content("", 0.0, True)
        assert "tfcrop" in content

    def test_do_tfcrop_false_excludes_tfcrop(self):
        content = _build_cmds_content("", 0.0, False)
        assert "tfcrop" not in content

    def test_shadow_tolerance_is_embedded(self):
        content = _build_cmds_content("", 42.5, False)
        assert "42.5" in content

    def test_missing_online_file_adds_warning_comment(self, tmp_path):
        content = _build_cmds_content(str(tmp_path / "nonexistent.txt"), 0.0, False)
        assert "WARNING" in content

    def test_online_file_lines_prepended(self, tmp_path):
        flag_file = tmp_path / "online.txt"
        flag_file.write_text("mode='online' reason='OFFLINE'\n# comment\n\n")
        content = _build_cmds_content(str(flag_file), 0.0, False)
        lines = [ln for ln in content.splitlines() if ln.strip()]
        # Online command should be first non-empty line
        assert lines[0] == "mode='online' reason='OFFLINE'"

    def test_comment_lines_in_online_file_are_skipped(self, tmp_path):
        flag_file = tmp_path / "online.txt"
        flag_file.write_text("# this is a comment\nmode='online'\n")
        content = _build_cmds_content(str(flag_file), 0.0, False)
        assert "# this is a comment" not in content
        assert "mode='online'" in content

    def test_spw_scopes_only_tfcrop_and_rejects_newlines(self):
        content = _build_cmds_content("", 0.0, True, spw=" 2~9 ")
        lines = [ln for ln in content.splitlines() if ln.strip()]
        tfcrop_lines = [ln for ln in lines if "mode='tfcrop'" in ln]
        other_lines = [ln for ln in lines if "mode='tfcrop'" not in ln]
        assert tfcrop_lines == ["mode='tfcrop' timecutoff=3.0 freqcutoff=3.0 spw='2~9'"]
        assert all("spw=" not in ln for ln in other_lines)

        # Whitespace-only spw is normalized to empty -> omitted.
        ws_content = _build_cmds_content("", 0.0, True, spw="   ")
        assert "spw=" not in ws_content

        # Newline injection is refused on direct calls.
        with pytest.raises(ValueError, match="newlines"):
            _build_cmds_content("", 0.0, True, spw="0\nmode='manual'")


# ---------------------------------------------------------------------------
# preflag.run — workdir validation and file creation
# ---------------------------------------------------------------------------


class TestPreflagRun:
    def test_missing_workdir_raises(self, tmp_path):
        from ms_inspect.exceptions import ComputationError

        # We need a fake MS path; validate_ms_path will fail first
        # so we test workdir validation by using a valid MS-like path
        # Actually validate_ms_path is called before workdir check,
        # so we need to mock it or use a real directory as ms_path
        # → use tmp_path as both ms and workdir (missing workdir)
        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")

        with pytest.raises(ComputationError, match="workdir does not exist"):
            from ms_modify.preflag import run

            run(
                ms_path=str(ms_fake),
                workdir=str(tmp_path / "nonexistent_workdir"),
                cal_fields="3C147",
            )

    def test_execute_false_writes_scripts(self, tmp_path):
        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        from ms_modify.preflag import run

        result = run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            cal_fields="3C147",
            execute=False,
        )

        assert result["status"] == "ok"
        assert (workdir / "preflag_cmds.txt").exists()
        assert (workdir / "preflag.py").exists()

    def test_script_contains_ms_path(self, tmp_path):
        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        from ms_modify.preflag import run

        run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            cal_fields="3C147",
            execute=False,
        )

        script = (workdir / "preflag.py").read_text()
        assert str(ms_fake) in script

    def test_script_contains_cal_fields(self, tmp_path):
        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        from ms_modify.preflag import run

        run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            cal_fields="3C147,3C286",
            execute=False,
        )

        script = (workdir / "preflag.py").read_text()
        assert "3C147,3C286" in script

    def test_spw_forwarded_to_calibrator_split(self, tmp_path):
        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        from ms_modify.preflag import run

        run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            cal_fields="3C147",
            spw="1~4",
            execute=False,
        )

        script = (workdir / "preflag.py").read_text()
        cmds = (workdir / "preflag_cmds.txt").read_text()
        # SpW IDs must match the full MS: mstransform with reindex=False, not split,
        # and tfcrop is scoped to the selected SpWs.
        assert "spw='1~4'" in script
        assert "\"spw\": '1~4'" in script
        assert "mode='tfcrop' timecutoff=3.0 freqcutoff=3.0 spw='1~4'" in cmds
        assert "reindex=False" in script
        assert "split(\n    vis=ms_path" not in script
        compile(script, "preflag.py", "exec")

    def test_channel_range_spw_is_refused(self, tmp_path):
        from ms_inspect.exceptions import ComputationError
        from ms_modify.preflag import run

        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()
        with pytest.raises(ComputationError, match="whole SpW IDs"):
            run(
                ms_path=str(ms_fake),
                workdir=str(workdir),
                cal_fields="3C147",
                spw="0:5~58",
                execute=False,
            )

    def test_whole_spw_ids_parses_ids_and_ranges(self):
        from ms_modify.preflag import _whole_spw_ids

        assert _whole_spw_ids("0,3,5~7") == [0, 3, 5, 6, 7]
        for bad in ("7~5", "*", "0:5~58", "!0", "1.4~1.6GHz"):
            with pytest.raises(ValueError):
                _whole_spw_ids(bad)

    def test_n_flag_commands_in_response(self, tmp_path):
        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        from ms_modify.preflag import run

        result = run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            cal_fields="3C147",
            do_tfcrop=True,
            execute=False,
        )

        # quack + shadow + clip + tfcrop + extend = 5
        n = result["data"]["n_flag_commands"]["value"]
        assert n == 5

    def test_n_flag_commands_no_tfcrop(self, tmp_path):
        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        from ms_modify.preflag import run

        result = run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            cal_fields="3C147",
            do_tfcrop=False,
            execute=False,
        )

        # quack + shadow + clip + extend = 4
        n = result["data"]["n_flag_commands"]["value"]
        assert n == 4

    def test_do_split_false_flags_in_place_without_split_script(self, tmp_path):
        import ast

        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        from ms_modify.preflag import run

        result = run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            do_split=False,
            execute=False,
        )

        assert result["status"] == "ok"
        assert result["completeness_summary"] == "COMPLETE"
        assert result["data"]["do_split"] is False
        assert result["data"]["cal_fields"] is None
        assert result["data"]["cal_ms"]["value"] is None
        assert result["data"]["cal_ms"]["flag"] == "COMPLETE"

        script = (workdir / "preflag.py").read_text()
        tree = ast.parse(script)
        assert "from casatasks import flagdata, flagmanager\n" in script
        call_names = {
            n.func.id
            for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        }
        assert "split" not in call_names
        assert "_archive_cal_ms" not in call_names
        assert '"do_split": False' in script
        assert "\"spw\": ''" in script
        record_calls = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "_record_stage"
        ]
        assert len(record_calls) == 1

    def test_do_split_false_execute_true_skips_split_and_records_inplace(
        self, tmp_path, monkeypatch
    ):
        import json
        import sys
        import types
        from unittest.mock import MagicMock

        from ms_inspect.util.stage_log import STAGE_LOG_NAME
        from ms_modify.preflag import run

        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        flagdata_mock = MagicMock(
            side_effect=lambda **kw: (
                {"flagged": 10, "total": 100} if kw.get("mode") == "summary" else None
            )
        )
        flagmanager_mock = MagicMock()
        split_mock = MagicMock(side_effect=AssertionError("split must not be called"))

        fake_casa = types.SimpleNamespace(
            flagdata=flagdata_mock,
            flagmanager=flagmanager_mock,
            split=split_mock,
        )
        monkeypatch.setitem(sys.modules, "casatasks", fake_casa)

        result = run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            do_split=False,
            execute=True,
        )

        assert result["status"] == "ok"
        assert result["completeness_summary"] == "COMPLETE"
        assert result["data"]["flags_applied"]["value"] is True
        assert result["data"]["cal_ms"]["value"] is None
        assert result["data"]["cal_ms"]["flag"] == "COMPLETE"
        split_mock.assert_not_called()
        assert not (workdir / "calibrators.ms").exists()

        entries = [
            json.loads(ln) for ln in (workdir / STAGE_LOG_NAME).read_text().splitlines() if ln
        ]
        assert len(entries) == 1
        assert entries[0]["stage"] == "preflag"
        assert entries[0]["measurement"]["do_split"] is False
        assert entries[0]["measurement"]["flagged_fraction"] == pytest.approx(0.1)
        assert entries[0]["measurement"]["spw"] == ""

    def test_do_split_true_requires_cal_fields_in_run_and_schema(self, tmp_path):
        from pydantic import ValidationError

        from ms_inspect.exceptions import ComputationError
        from ms_modify.preflag import run
        from ms_modify.server import ApplyPreflagInput

        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        for bad in ("", "   ", "[]", "['   ']"):
            with pytest.raises(ValidationError, match="cal_fields is required"):
                ApplyPreflagInput(ms_path=str(ms_fake), workdir=str(workdir), cal_fields=bad)
            with pytest.raises(ComputationError, match="cal_fields is required"):
                run(ms_path=str(ms_fake), workdir=str(workdir), cal_fields=bad, do_split=True)

        ok = ApplyPreflagInput(ms_path=str(ms_fake), workdir=str(workdir), do_split=False)
        assert ok.cal_fields == ""
        assert ok.do_split is False

    def test_do_split_false_keeps_spw_for_tfcrop_warns_cal_fields_and_rejects_split_debug(
        self, tmp_path
    ):
        from ms_inspect.exceptions import ComputationError
        from ms_modify.preflag import run

        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        res = run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            cal_fields="3C286",
            spw="0~3",
            do_split=False,
            execute=False,
        )
        assert res["data"]["cal_fields"] is None
        assert res["data"]["spw"] == "0~3"
        assert any("cal_fields is ignored" in w for w in res["warnings"])
        assert not any("spw selection" in w for w in res["warnings"])
        cmds = (workdir / "preflag_cmds.txt").read_text()
        assert "mode='tfcrop' timecutoff=3.0 freqcutoff=3.0 spw='0~3'" in cmds

        # Channel specs are rejected even when do_split=False.
        with pytest.raises(ComputationError, match="whole SpW IDs"):
            run(
                ms_path=str(ms_fake),
                workdir=str(workdir),
                spw="0:5~58",
                do_split=False,
                execute=False,
            )

        # When both do_split=False and do_tfcrop=False, warn that spw has no effect.
        res_notf = run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            spw="0~3",
            do_split=False,
            do_tfcrop=False,
            execute=False,
        )
        assert res_notf["data"]["spw"] == "0~3"
        assert any("no effect" in w for w in res_notf["warnings"])

        with pytest.raises(ComputationError, match="split"):
            run(
                ms_path=str(ms_fake),
                workdir=str(workdir),
                do_split=False,
                debug=True,
                debug_params={"split": {"keepflags": True}},
            )
        with pytest.raises(ComputationError, match="mstransform"):
            run(
                ms_path=str(ms_fake),
                workdir=str(workdir),
                do_split=False,
                debug=True,
                debug_params={"mstransform": {"keepflags": True}},
            )

    def test_spw_out_of_range_rejected_when_spectral_window_readable(self, tmp_path, monkeypatch):
        import contextlib

        from ms_inspect.exceptions import ComputationError
        from ms_modify import preflag

        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        @contextlib.contextmanager
        def fake_open_table(path, **kw):
            if str(path).endswith("SPECTRAL_WINDOW"):

                class _T:
                    def nrows(self):
                        return 4

                yield _T()
            else:
                raise OSError("unreadable")

        monkeypatch.setattr(preflag, "open_table", fake_open_table)
        with pytest.raises(ComputationError, match="out of range"):
            preflag.run(
                ms_path=str(ms_fake),
                workdir=str(workdir),
                cal_fields="3C147",
                spw="4",
                execute=False,
            )

    @pytest.mark.parametrize("spw_val", ["", "   "])
    def test_active_debug_tasks_without_spw_rejects_mstransform_and_allows_split(
        self, tmp_path, spw_val
    ):
        from ms_inspect.exceptions import ComputationError
        from ms_modify.preflag import run

        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        with pytest.raises(ComputationError, match="mstransform"):
            run(
                ms_path=str(ms_fake),
                workdir=str(workdir),
                cal_fields="3C147",
                spw=spw_val,
                do_split=True,
                debug=True,
                debug_params={"mstransform": {"keepflags": True}},
            )
        assert not (workdir / "preflag_cmds.txt").exists()
        assert not (workdir / "preflag.py").exists()

        res = run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            cal_fields="3C147",
            spw=spw_val,
            do_split=True,
            debug=True,
            debug_params={"split": {"keepflags": True}},
        )
        assert res["status"] == "ok"
        assert not any(
            "casatasks.split" in c or "casatasks.mstransform" in c
            for c in res["provenance"]["casa_calls"]
        )

    def test_active_debug_tasks_with_spw_rejects_split_and_protected_reindex(self, tmp_path):
        from ms_inspect.exceptions import ComputationError
        from ms_modify.preflag import run

        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")
        workdir = tmp_path / "work"
        workdir.mkdir()

        with pytest.raises(ComputationError, match="split"):
            run(
                ms_path=str(ms_fake),
                workdir=str(workdir),
                cal_fields="3C147",
                spw="1~4",
                do_split=True,
                debug=True,
                debug_params={"split": {"keepflags": True}},
            )

        with pytest.raises(ComputationError, match="may not override"):
            run(
                ms_path=str(ms_fake),
                workdir=str(workdir),
                cal_fields="3C147",
                spw="1~4",
                do_split=True,
                debug=True,
                debug_params={"mstransform": {"reindex": True}},
            )

        res = run(
            ms_path=str(ms_fake),
            workdir=str(workdir),
            cal_fields="3C147",
            spw="1~4",
            do_split=True,
            debug=True,
            debug_params={"mstransform": {"keepflags": True}},
        )
        assert res["status"] == "ok"

    def test_execute_true_casa_calls_records_only_actual_copy_task(self, tmp_path, monkeypatch):
        import sys
        import types
        from unittest.mock import MagicMock

        from ms_modify.preflag import run

        ms_fake = tmp_path / "fake.ms"
        ms_fake.mkdir()
        (ms_fake / "table.info").write_text("Type = Measurement Set\n")

        # Case 1: spw given -> mstransform runs, split must NOT be called or logged
        wd1 = tmp_path / "work_spw"
        wd1.mkdir()
        mt_calls: list[dict] = []

        def fake_mt(**kw):
            mt_calls.append(kw)
            Path(kw["outputvis"]).mkdir(exist_ok=True)

        fake_casa_1 = types.SimpleNamespace(
            flagdata=MagicMock(
                side_effect=lambda **kw: (
                    {"flagged": 5, "total": 100} if kw.get("mode") == "summary" else None
                )
            ),
            flagmanager=MagicMock(),
            mstransform=fake_mt,
            split=MagicMock(side_effect=AssertionError("split must not run when spw is set")),
        )
        monkeypatch.setitem(sys.modules, "casatasks", fake_casa_1)
        res1 = run(
            ms_path=str(ms_fake),
            workdir=str(wd1),
            cal_fields="3C147",
            spw="1~4",
            do_split=True,
            execute=True,
        )
        assert len(mt_calls) == 1
        assert mt_calls[0]["spw"] == "1~4"
        assert mt_calls[0]["reindex"] is False
        calls1 = res1["provenance"]["casa_calls"]
        assert any("casatasks.mstransform(" in c for c in calls1)
        assert not any("casatasks.split(" in c for c in calls1)
        import json

        from ms_inspect.util.stage_log import STAGE_LOG_NAME

        entries1 = [json.loads(ln) for ln in (wd1 / STAGE_LOG_NAME).read_text().splitlines() if ln]
        assert entries1[0]["measurement"]["spw"] == "1~4"

        # Case 2: spw whitespace-only -> split runs, mstransform must NOT be called or logged
        wd2 = tmp_path / "work_nospw"
        wd2.mkdir()
        sp_calls: list[dict] = []

        def fake_split(**kw):
            sp_calls.append(kw)
            Path(kw["outputvis"]).mkdir(exist_ok=True)

        fake_casa_2 = types.SimpleNamespace(
            flagdata=MagicMock(
                side_effect=lambda **kw: (
                    {"flagged": 5, "total": 100} if kw.get("mode") == "summary" else None
                )
            ),
            flagmanager=MagicMock(),
            mstransform=MagicMock(
                side_effect=AssertionError("mstransform must not run when spw is empty")
            ),
            split=fake_split,
        )
        monkeypatch.setitem(sys.modules, "casatasks", fake_casa_2)
        res2 = run(
            ms_path=str(ms_fake),
            workdir=str(wd2),
            cal_fields="3C147",
            spw="   ",
            do_split=True,
            execute=True,
        )
        assert len(sp_calls) == 1
        calls2 = res2["provenance"]["casa_calls"]
        assert any("casatasks.split(" in c for c in calls2)
        assert not any("casatasks.mstransform(" in c for c in calls2)
        entries2 = [json.loads(ln) for ln in (wd2 / STAGE_LOG_NAME).read_text().splitlines() if ln]
        assert entries2[0]["measurement"]["spw"] == ""

        # do_split=False script also records explicit spw in _record_stage measurement.
        wd3 = tmp_path / "work_inplace_spw"
        wd3.mkdir()
        run(
            ms_path=str(ms_fake),
            workdir=str(wd3),
            spw="2~5",
            do_split=False,
            execute=False,
        )
        assert "\"spw\": '2~5'" in (wd3 / "preflag.py").read_text()


# ---------------------------------------------------------------------------
# ms_online_flag_stats
# ---------------------------------------------------------------------------


class TestOnlineFlagStats:
    def _write_flag_file(self, tmp_path, content: str) -> Path:
        p = tmp_path / "online.flagonline.txt"
        p.write_text(textwrap.dedent(content))
        return p

    def test_missing_file_raises(self, tmp_path):
        from ms_inspect.exceptions import MSNotFoundError
        from ms_inspect.tools.online_flags import run

        with pytest.raises(MSNotFoundError):
            run(str(tmp_path / "nonexistent.txt"))

    def test_counts_commands(self, tmp_path):
        p = self._write_flag_file(
            tmp_path,
            """\
            mode='online' antenna='ea01' reason='OFFLINE'
            mode='online' antenna='ea02' reason='OFFLINE'
        """,
        )
        from ms_inspect.tools.online_flags import run

        result = run(str(p))
        assert result["data"]["n_commands"]["value"] == 2

    def test_reason_breakdown(self, tmp_path):
        p = self._write_flag_file(
            tmp_path,
            """\
            mode='online' antenna='ea01' reason='OFFLINE'
            mode='online' antenna='ea02' reason='NOT_ON_SOURCE'
            mode='online' antenna='ea03' reason='OFFLINE'
        """,
        )
        from ms_inspect.tools.online_flags import run

        result = run(str(p))
        breakdown = result["data"]["reason_breakdown"]["value"]
        assert breakdown["OFFLINE"] == 2
        assert breakdown["NOT_ON_SOURCE"] == 1

    def test_antenna_extraction(self, tmp_path):
        p = self._write_flag_file(
            tmp_path,
            """\
            mode='online' antenna='ea01' reason='OFFLINE'
            mode='online' antenna='ea03' reason='OFFLINE'
        """,
        )
        from ms_inspect.tools.online_flags import run

        result = run(str(p))
        ants = result["data"]["antennas_flagged"]["value"]
        assert "ea01" in ants
        assert "ea03" in ants
        assert result["data"]["n_antennas_flagged"]["value"] == 2

    def test_comment_lines_ignored(self, tmp_path):
        p = self._write_flag_file(
            tmp_path,
            """\
            # This is a comment
            mode='online' antenna='ea01' reason='OFFLINE'
        """,
        )
        from ms_inspect.tools.online_flags import run

        result = run(str(p))
        assert result["data"]["n_commands"]["value"] == 1

    def test_empty_file_returns_zero(self, tmp_path):
        p = self._write_flag_file(tmp_path, "")
        from ms_inspect.tools.online_flags import run

        result = run(str(p))
        assert result["data"]["n_commands"]["value"] == 0
        assert result["data"]["n_antennas_flagged"]["value"] == 0
