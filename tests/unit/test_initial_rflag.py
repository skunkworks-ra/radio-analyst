"""
Unit tests for ms_apply_initial_rflag.

No CASA required. Tests cover:
- _build_script: generated driver script content (two direct flagdata passes)
- run: workdir validation, script file creation, the MODEL_DATA guard

`run()` now opens the MS to check for MODEL_DATA before writing a script (the
whole tool computes on datacolumn='residual' = CORRECTED - MODEL, which is
meaningless without it — T8). `open_table` is monkeypatched throughout this
class (MODEL_DATA present by default; the one negative test overrides it) so
the guard's two branches are exercised without a real MS or casatools ever
actually running, consistent with the rest of this suite.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest

from ms_modify.initial_rflag import _build_script


@contextmanager
def _fake_table(colnames: list[str]):
    class _T:
        def colnames(self):
            return colnames

    yield _T()


# ---------------------------------------------------------------------------
# _build_script
# ---------------------------------------------------------------------------


class TestBuildScript:
    def test_contains_rflag(self):
        script = _build_script("/data/x.ms", "0", 5.0, 5.0, 4.0, 4.0)
        assert "rflag" in script

    def test_contains_tfcrop(self):
        script = _build_script("/data/x.ms", "0", 5.0, 5.0, 4.0, 4.0)
        assert "tfcrop" in script

    def test_datacolumn_is_residual(self):
        script = _build_script("/data/x.ms", "0", 5.0, 5.0, 4.0, 4.0)
        assert 'datacolumn="residual"' in script

    def test_field_embedded(self):
        script = _build_script("/data/x.ms", "3C147", 5.0, 5.0, 4.0, 4.0)
        assert "3C147" in script

    def test_custom_thresholds_embedded(self):
        script = _build_script("/data/x.ms", "0", 3.5, 4.5, 2.0, 2.5)
        assert "3.5" in script
        assert "4.5" in script
        assert "2.0" in script
        assert "2.5" in script

    def test_no_list_mode(self):
        # The whole point of the fix: never use flagdata(mode='list') — it
        # aborts with KeyError 'nreport' in CASA 6.7.5. The list-mode call is
        # the only place that uses inpfile, so its absence proves the switch.
        script = _build_script("/data/x.ms", "0", 5.0, 5.0, 4.0, 4.0)
        assert "inpfile" not in script

    def test_uses_action_apply(self):
        # Direct (non-list) flagdata calls must pass action='apply'.
        script = _build_script("/data/x.ms", "0", 5.0, 5.0, 4.0, 4.0)
        assert 'action="apply"' in script

    def test_saves_flag_version_once(self):
        script = _build_script("/data/x.ms", "0", 5.0, 5.0, 4.0, 4.0)
        assert "flagmanager" in script
        assert "before_initial_rflag" in script

    def test_flagbackup_false_on_passes(self):
        script = _build_script("/data/x.ms", "0", 5.0, 5.0, 4.0, 4.0)
        assert "flagbackup=False" in script
        assert "flagbackup=True" not in script


# ---------------------------------------------------------------------------
# initial_rflag.run
# ---------------------------------------------------------------------------


class TestInitialRflagRun:
    @pytest.fixture(autouse=True)
    def _model_data_present(self, monkeypatch):
        """MODEL_DATA present by default; the one negative test overrides this."""
        from ms_modify import initial_rflag

        monkeypatch.setattr(
            initial_rflag,
            "open_table",
            lambda path, **kw: _fake_table(["DATA", "CORRECTED_DATA", "MODEL_DATA"]),
        )

    def _make_ms(self, tmp_path) -> Path:
        ms = tmp_path / "test.ms"
        ms.mkdir()
        (ms / "table.info").write_text("Type = Measurement Set\n")
        return ms

    def test_missing_workdir_raises(self, tmp_path):
        from ms_inspect.exceptions import ComputationError
        from ms_modify.initial_rflag import run

        ms = self._make_ms(tmp_path)
        with pytest.raises(ComputationError, match="workdir does not exist"):
            run(str(ms), str(tmp_path / "nodir"), "3C147")

    def test_empty_field_raises(self, tmp_path):
        from ms_inspect.exceptions import ComputationError
        from ms_modify.initial_rflag import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        with pytest.raises(ComputationError, match="field is required"):
            run(str(ms), str(workdir), "", execute=False)

    def test_execute_false_writes_script(self, tmp_path):
        from ms_modify.initial_rflag import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        result = run(str(ms), str(workdir), "3C147", execute=False)
        assert result["status"] == "ok"
        assert (workdir / "initial_rflag.py").exists()
        # The retired cmds file must no longer be written.
        assert not (workdir / "initial_rflag_cmds.txt").exists()

    def test_script_contains_residual(self, tmp_path):
        from ms_modify.initial_rflag import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        run(str(ms), str(workdir), "3C147", execute=False)
        script = (workdir / "initial_rflag.py").read_text()
        assert "residual" in script

    def test_script_not_list_mode(self, tmp_path):
        from ms_modify.initial_rflag import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        run(str(ms), str(workdir), "3C147", execute=False)
        script = (workdir / "initial_rflag.py").read_text()
        assert 'mode="list"' not in script

    def test_response_includes_thresholds(self, tmp_path):
        from ms_modify.initial_rflag import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        result = run(
            str(ms), str(workdir), "3C147", timedevscale=3.5, freqdevscale=4.5, execute=False
        )
        assert result["data"]["rflag_timedevscale"] == 3.5
        assert result["data"]["rflag_freqdevscale"] == 4.5

    def test_custom_thresholds_in_script(self, tmp_path):
        from ms_modify.initial_rflag import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        run(str(ms), str(workdir), "3C147", timedevscale=7.0, freqdevscale=8.0, execute=False)
        script = (workdir / "initial_rflag.py").read_text()
        assert "7.0" in script
        assert "8.0" in script

    def test_re_run_overwrites_files(self, tmp_path):
        """Deterministic filenames mean re-running replaces previous output."""
        from ms_modify.initial_rflag import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        run(str(ms), str(workdir), "3C147", execute=False)
        mtime1 = (workdir / "initial_rflag.py").stat().st_mtime_ns
        run(str(ms), str(workdir), "3C147", execute=False)
        mtime2 = (workdir / "initial_rflag.py").stat().st_mtime_ns
        assert mtime2 >= mtime1

    def test_missing_model_data_refuses_to_write_script(self, tmp_path, monkeypatch):
        """Refuses to write the script when MODEL_DATA is absent, before
        CASA can reject it."""
        from ms_inspect.exceptions import ComputationError
        from ms_modify import initial_rflag

        monkeypatch.setattr(
            initial_rflag,
            "open_table",
            lambda path, **kw: _fake_table(["DATA", "CORRECTED_DATA"]),
        )
        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        with pytest.raises(ComputationError, match="MODEL_DATA column not present"):
            initial_rflag.run(str(ms), str(workdir), "3C147", execute=False)
        assert not (workdir / "initial_rflag.py").exists()


def test_skip_no_model_records_the_skip_and_flags_nothing(tmp_path):
    """A non-flux bandpass calibrator has only the 1 Jy default model: the caller
    skips the residual rflag, and the stage log says so instead of staying empty."""
    import json

    from ms_inspect.util.stage_log import STAGE_LOG_NAME
    from ms_modify.initial_rflag import run

    ms = tmp_path / "cal.ms"
    ms.mkdir()
    (ms / "table.info").write_text("Type = Measurement Set\n")
    wd = tmp_path / "work"
    wd.mkdir()

    res = run(str(ms), str(wd), "J0319+4130", skip_no_model=True)

    assert res["data"]["mode"] == "skipped_no_model"
    assert res["data"]["flags_applied"]["value"] is False
    assert not (wd / "initial_rflag.py").exists()
    lines = [json.loads(x) for x in (wd / STAGE_LOG_NAME).read_text().splitlines()]
    assert [e["stage"] for e in lines] == ["initial_rflag"]
    assert lines[0]["measurement"]["mode"] == "skipped_no_model"
    assert lines[0]["measurement"]["field"] == "J0319+4130"
    assert lines[0]["measurement"]["spw"] == ""
    assert res["data"]["spw"] == ""


class TestInitialRflagSpwAndParity:
    @pytest.fixture(autouse=True)
    def _model_data_present(self, monkeypatch):
        from ms_modify import initial_rflag

        monkeypatch.setattr(
            initial_rflag,
            "open_table",
            lambda path, **kw: _fake_table(["DATA", "CORRECTED_DATA", "MODEL_DATA"]),
        )

    def _make_ms(self, tmp_path) -> Path:
        ms = tmp_path / "test.ms"
        ms.mkdir()
        (ms / "table.info").write_text("Type = Measurement Set\n")
        return ms

    def test_spw_script_naming_avoids_clobber_and_preserves_default(self, tmp_path):
        from ms_modify.initial_rflag import run

        ms = self._make_ms(tmp_path)
        wd = tmp_path / "work"
        wd.mkdir()

        r_default = run(str(ms), str(wd), "3C147", spw="", execute=False)
        p_default = Path(r_default["data"]["script_path"]["value"])
        assert p_default.name == "initial_rflag.py"
        assert "Run with: python initial_rflag.py" in p_default.read_text()

        r_range = run(str(ms), str(wd), "['3C147']", spw=" 0~3 ", execute=False)
        p_range = Path(r_range["data"]["script_path"]["value"])
        assert p_range.name.startswith("initial_rflag_spw")
        assert p_range != p_default
        assert f"Run with: python {p_range.name}" in p_range.read_text()
        assert r_range["data"]["field"]["value"] == "3C147"
        assert r_range["data"]["spw"] == "0~3"

        r_chan = run(str(ms), str(wd), "3C147", spw="0:5~58,1:5~58", execute=False)
        p_chan = Path(r_chan["data"]["script_path"]["value"])
        assert p_chan != p_range and p_chan != p_default
        text = p_chan.read_text()
        assert "spw = '0:5~58,1:5~58'" in text
        assert 'flagdata(vis=ms_path, mode="summary", field=field, spw=spw)' in text
        assert any(p_chan.name in w for w in r_chan["warnings"])

    def test_skip_no_model_normalizes_field_and_spw(self, tmp_path):
        import json

        from ms_inspect.util.stage_log import STAGE_LOG_NAME
        from ms_modify.initial_rflag import run

        ms = self._make_ms(tmp_path)
        wd = tmp_path / "work"
        wd.mkdir()

        res = run(
            str(ms),
            str(wd),
            "['J0319+4130']",
            skip_no_model=True,
            spw=" 2~9:5~58 ",
        )
        assert res["data"]["field"]["value"] == "J0319+4130"
        assert res["data"]["spw"] == "2~9:5~58"
        entries = [json.loads(ln) for ln in (wd / STAGE_LOG_NAME).read_text().splitlines() if ln]
        assert entries[0]["measurement"] == {
            "mode": "skipped_no_model",
            "field": "J0319+4130",
            "spw": "2~9:5~58",
            "flagged_fraction": None,
        }

    @pytest.mark.parametrize("summary_ret", [{"flagged": 12, "total": 100}, {"total": 0}, {}, None])
    def test_execute_true_and_script_summary_scoping_and_none_safety(
        self, tmp_path, monkeypatch, summary_ret
    ):
        import json
        import os
        import sys
        import types

        from ms_inspect.util.stage_log import STAGE_LOG_NAME
        from ms_modify.initial_rflag import run

        ms = self._make_ms(tmp_path)
        wd = tmp_path / "work"
        wd.mkdir()
        calls: list[dict] = []

        def fake_flagdata(**kw):
            calls.append(dict(kw))
            if kw.get("mode") == "summary":
                return summary_ret
            return None

        monkeypatch.setitem(
            sys.modules,
            "casatasks",
            types.SimpleNamespace(flagdata=fake_flagdata, flagmanager=lambda **kw: None),
        )
        res = run(str(ms), str(wd), "3C147", spw="0:5~58", execute=True)
        assert res["status"] == "ok"
        assert res["data"]["spw"] == "0:5~58"
        assert [(c["mode"], c["field"], c["spw"]) for c in calls] == [
            ("rflag", "3C147", "0:5~58"),
            ("tfcrop", "3C147", "0:5~58"),
            ("summary", "3C147", "0:5~58"),
        ]
        entries = [json.loads(ln) for ln in (wd / STAGE_LOG_NAME).read_text().splitlines() if ln]
        expected_frac = 0.12 if summary_ret == {"flagged": 12, "total": 100} else None
        assert entries[-1]["measurement"] == {
            "field": "3C147",
            "spw": "0:5~58",
            "flagged_fraction": expected_frac,
        }

        # Execute the generated script too and verify identical measurement.
        calls.clear()
        monkeypatch.setattr(os, "environ", dict(os.environ))
        script = Path(res["data"]["script_path"]["value"]).read_text()
        exec(compile(script, "<initial_rflag>", "exec"), {"__name__": "__main__"})
        assert [(c["mode"], c["field"], c["spw"]) for c in calls] == [
            ("rflag", "3C147", "0:5~58"),
            ("tfcrop", "3C147", "0:5~58"),
            ("summary", "3C147", "0:5~58"),
        ]
        entries2 = [json.loads(ln) for ln in (wd / STAGE_LOG_NAME).read_text().splitlines() if ln]
        assert entries2[-1]["measurement"] == entries[-1]["measurement"]

    def test_adversarial_field_and_spw_compile_without_syntax_warning(self):
        import warnings

        script = _build_script(
            "/data/x.ms",
            'f\'a"b\\x1"""\n',
            5.0,
            5.0,
            4.0,
            4.0,
            workdir="/tmp/w",
            spw='0:5~58"""\\x1\n',
        )
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            compile(script, "<initial_rflag_adv>", "exec")

    def test_server_schema_order_and_spw_forwarding(self, tmp_path, monkeypatch):
        import asyncio

        from ms_modify import initial_rflag, server

        fields = list(server.ApplyInitialRflagInput.model_fields)
        assert fields[fields.index("field") + 1] == "spw"
        assert fields[-2:] == ["debug", "debug_params"]

        captured: dict = {}

        async def fake_run_tool(fn, *args, **kwargs):
            captured["fn"] = fn
            captured["kwargs"] = kwargs
            return '{"status": "ok"}'

        monkeypatch.setattr(server, "_run_tool", fake_run_tool)
        params = server.ApplyInitialRflagInput(
            ms_path=str(tmp_path / "x.ms"),
            workdir=str(tmp_path),
            field="3C147",
            spw="0:5~58",
        )
        asyncio.run(server.ms_apply_initial_rflag(params))
        assert captured["fn"] is initial_rflag.run
        assert captured["kwargs"]["spw"] == "0:5~58"
