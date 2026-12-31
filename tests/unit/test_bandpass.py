"""
Unit tests for ms_bandpass.

This tool had no dedicated unit-test file at all before this — its
execute=False path (including the SpW-coverage guardrail it shares with
initial_bandpass/gaincal/polcal) was exercised only incidentally, through
test_stage_log_wiring.py's AST-level checks, against a fake MS that made
check_spw_coverage silently take its except-Exception fallback rather than
run for real. See tests/unit/conftest.py for the real MS fixture and
tests/unit/test_initial_bandpass.py for the sibling tool's version of this
same fix.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ms_modify.bandpass import run


def _make_workdir(tmp_path) -> Path:
    workdir = tmp_path / "work"
    workdir.mkdir()
    return workdir


class TestValidation:
    def test_missing_workdir_raises(self, real_ms_raw, tmp_path):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError, match="workdir does not exist"):
            run(
                real_ms_raw,
                "3C147",
                "",
                str(tmp_path / "nodir" / "bandpass.b"),
                str(tmp_path / "nodir"),
            )


class TestScriptGeneration:
    def test_writes_script(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / "bandpass.b")
        result = run(real_ms_raw, "3C147", "", caltable, str(workdir), execute=False)
        assert result["status"] == "ok"
        script_path = Path(result["data"]["script_path"]["value"])
        assert script_path.exists()
        assert "field='3C147'" in script_path.read_text()

    def test_uvrange_written_only_when_given(self, real_ms_raw, tmp_path):
        workdir = tmp_path / "work"
        workdir.mkdir()
        run(real_ms_raw, "3C147", "", str(workdir / "a.B"), str(workdir), uvrange="<40klambda")
        run(real_ms_raw, "3C147", "", str(workdir / "b.B"), str(workdir))
        assert "    uvrange='<40klambda'," in (workdir / "bandpass_a_B.py").read_text()
        assert "uvrange=" not in (workdir / "bandpass_b_B.py").read_text()


class TestSpwCoverageWiring:
    def test_warning_surfaces_when_solve_field_misses_a_spw(self, real_ms_raw, tmp_path):
        # J1331+3030 was only observed on spw0; the explicit target 3C147
        # needs spw0+spw1 — a real, detectable gap.
        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / "bandpass.b")
        result = run(
            real_ms_raw,
            "J1331+3030",
            "",
            caltable,
            str(workdir),
            target_fields="3C147",
            execute=False,
        )
        assert any("SpW coverage gap" in w for w in result["warnings"])

    def test_no_warning_when_solve_field_covers_every_spw(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / "bandpass.b")
        result = run(real_ms_raw, "3C147", "", caltable, str(workdir), execute=False)
        assert not any("SpW coverage gap" in w for w in result["warnings"])


def _make_stub_ms(tmp_path: Path) -> Path:
    ms = tmp_path / "stub.ms"
    ms.mkdir()
    (ms / "table.info").write_text("Type = Measurement Set\n")
    return ms


class TestUvrangeExecuteParityAndScriptSafetyCasaFree:
    def test_whitespace_uvrange_normalized_and_omitted(self, tmp_path, monkeypatch):
        import sys
        import types

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "bp.B"

        res = run(str(ms), "3C147", "", str(caltable), str(workdir), uvrange="   ", execute=False)
        assert res["data"]["uvrange"] == ""
        assert "uvrange=" not in (workdir / "bandpass_bp_B.py").read_text()

        calls: list[dict] = []

        def fake_bp(**kw):
            calls.append(dict(kw))
            caltable.mkdir(exist_ok=True)

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(bandpass=fake_bp))
        res_exec = run(
            str(ms), "3C147", "", str(caltable), str(workdir), uvrange="   ", execute=True
        )
        assert res_exec["data"]["uvrange"] == ""
        assert len(calls) == 1
        assert "uvrange" not in calls[0]
        assert not any("uvrange=" in c for c in res_exec["provenance"]["casa_calls"])

    def test_uvrange_stripped_and_recorded_in_casa_calls_and_script(self, tmp_path, monkeypatch):
        import sys
        import types

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "bp.B"
        calls: list[dict] = []

        def fake_bp(**kw):
            calls.append(dict(kw))
            caltable.mkdir(exist_ok=True)

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(bandpass=fake_bp))
        res = run(
            str(ms),
            "3C147",
            "",
            str(caltable),
            str(workdir),
            uvrange=" <40klambda ",
            execute=True,
        )
        assert res["data"]["uvrange"] == "<40klambda"
        assert "    uvrange='<40klambda'," in (workdir / "bandpass_bp_B.py").read_text()
        assert len(calls) == 1
        assert calls[0]["uvrange"] == "<40klambda"
        assert any(
            "casatasks.bandpass(" in c and "uvrange='<40klambda'" in c
            for c in res["provenance"]["casa_calls"]
        )

    def test_execute_archives_existing_caltable_and_preserves_pathguard_error(
        self, tmp_path, monkeypatch
    ):
        import sys
        import types

        import ms_modify.bandpass as mod
        from ms_inspect.exceptions import CASANotAvailableError

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "bp.B"
        caltable.mkdir()
        (caltable / "marker.txt").write_text("prior")

        # Missing casatasks must not archive existing caltable.
        monkeypatch.setitem(sys.modules, "casatasks", None)
        with pytest.raises(CASANotAvailableError):
            run(str(ms), "3C147", "", str(caltable), str(workdir), execute=True)
        assert (caltable / "marker.txt").read_text() == "prior"
        assert not (workdir / "bp.B.attempt1").exists()

        # Successful execute archives prior attempt before calling bandpass.
        def fake_bp(**kw):
            assert not caltable.exists()
            assert (workdir / "bp.B.attempt1" / "marker.txt").read_text() == "prior"
            caltable.mkdir()

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(bandpass=fake_bp))
        res = run(str(ms), "3C147", "", str(caltable), str(workdir), execute=True)
        assert res["status"] == "ok"

        # Pathguard RuntimeError propagates rather than being wrapped as BandpassFailedError.
        monkeypatch.setattr(
            mod,
            "_safe_rm_table",
            lambda _p: (_ for _ in ()).throw(RuntimeError("Refusing to touch MS")),
        )
        with pytest.raises(RuntimeError, match="Refusing to touch MS"):
            run(str(ms), "3C147", "", str(caltable), str(workdir), execute=True)

    @pytest.mark.parametrize("name", ["b'a\"b\\xc{d}.B", 'b"""x.B'])
    def test_adversarial_caltable_compiles_and_executes_cleanly(
        self, tmp_path, monkeypatch, capsys, name
    ):
        import os
        import sys
        import types
        import warnings

        from ms_modify.bandpass import _build_script

        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / name)
        script = _build_script(
            ms_str=str(tmp_path / "stub.ms"),
            caltable=caltable,
            workdir=str(workdir),
            field="3C147",
            spw="",
            solint="inf",
            combine="scan",
            refant="ea01",
            minsnr=3.0,
            minblperant=4,
            fillgaps=0,
            solnorm=False,
            gaintable=[],
            interp=[],
            parang=True,
            uvrange="   ",
        )
        assert "uvrange=" not in script
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            code = compile(script, "<bandpass>", "exec")

        def fake_bp(**kw):
            Path(kw["caltable"]).mkdir(exist_ok=True)

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(bandpass=fake_bp))
        monkeypatch.setattr(os, "environ", dict(os.environ))
        capsys.readouterr()
        exec(code, {"__name__": "__main__"})
        assert f"Done. Caltable written to: {caltable}" in capsys.readouterr().out


class TestWholeSpwValidationCasaFree:
    @pytest.mark.parametrize(
        ("bad_spw", "match"),
        [
            ("0:5~58", r"spw='0'"),
            ("0:5~58,1:10~20", r"spw='0~1'"),
            ("*:5~58", r"spw=''"),
            ("3~1", r"Reversed"),
            ("0:5~58;1:5~58", r"multiple ':'"),
            ("!0", r"Negation"),
        ],
    )
    def test_rejects_chan_and_malformed_spw_without_writing_script(self, tmp_path, bad_spw, match):
        from ms_inspect.exceptions import ComputationError

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "bp.B"

        with pytest.raises(ComputationError, match=match):
            run(str(ms), "3C147", bad_spw, str(caltable), str(workdir), execute=False)
        assert not (workdir / "bandpass_bp_B.py").exists()

    def test_validates_bounds_against_spectral_window_and_allows_valid_whole_spw(
        self, tmp_path, monkeypatch
    ):
        import contextlib

        import ms_modify.bandpass as bp_mod
        from ms_inspect.exceptions import ComputationError

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "bp.B"

        @contextlib.contextmanager
        def _fake_open_table(path, **_kw):
            if str(path).endswith("SPECTRAL_WINDOW"):

                class _Tb:
                    def nrows(self):
                        return 2

                yield _Tb()
            else:
                raise OSError("unreadable")

        monkeypatch.setattr(bp_mod, "open_table", _fake_open_table)

        for oob in ("2", "0~2", "99,*"):
            with pytest.raises(ComputationError, match="out of range"):
                run(str(ms), "3C147", oob, str(caltable), str(workdir), execute=False)
        assert not (workdir / "bandpass_bp_B.py").exists()

        for good in ("", "*", "0", "0~1", "0,1"):
            res = run(str(ms), "3C147", good, str(caltable), str(workdir), execute=False)
            assert res["status"] == "ok"
            assert res["data"]["spw"] == good
