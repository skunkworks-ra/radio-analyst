"""
Unit tests for ms_initial_bandpass.

Tests cover the execute=False script-generation path, with a focus on the
applycal_field / applymode plumbing added to decouple the Step 3 applycal
field from the solve field (it previously hardwired field='', which
corrupted the FLAG state of non-BP calibrators).

These tests deliberately exercise real CASA metadata reads via the shared
`real_ms_raw` fixture (tests/unit/conftest.py) — run() calls
check_spw_coverage() even under execute=False, and that call must be
exercised for real, not routed through its swallow-and-degrade fallback
against a table.info-only stub.
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest

from ms_modify import debug_mode
from ms_modify import initial_bandpass as ib_mod
from ms_modify.exceptions import InitialBandpassFailedError
from ms_modify.initial_bandpass import _build_script, run


def _make_workdir(tmp_path) -> Path:
    workdir = tmp_path / "work"
    workdir.mkdir()
    return workdir


def _make_fake_casatasks(
    monkeypatch,
    *,
    fail_task: str | None = None,
) -> list[tuple[str, dict]]:
    """Install a stub casatasks module recording (task_name, kwargs) calls."""
    calls: list[tuple[str, dict]] = []

    def _make_task(name: str, *, creates_caltable: bool):
        def _task(**kwargs):
            calls.append((name, dict(kwargs)))
            if fail_task == name:
                raise RuntimeError(f"{name} failed")
            if creates_caltable:
                Path(kwargs["caltable"]).mkdir(exist_ok=True)

        return _task

    stub = types.ModuleType("casatasks")
    stub.gaincal = _make_task("gaincal", creates_caltable=True)
    stub.bandpass = _make_task("bandpass", creates_caltable=True)
    stub.applycal = _make_task("applycal", creates_caltable=False)
    monkeypatch.setitem(sys.modules, "casatasks", stub)
    return calls


def _exec_script_with_stubs(script: str, monkeypatch) -> list[tuple[str, dict]]:
    """Compile and execute a generated script against stubbed casatasks."""
    calls = _make_fake_casatasks(monkeypatch)
    code = compile(script, "<initial_bandpass>", "exec")
    saved_env = dict(os.environ)
    try:
        exec(code, {})
    finally:
        for k in list(os.environ):
            if k not in saved_env:
                del os.environ[k]
        for k, v in saved_env.items():
            if os.environ.get(k) != v:
                os.environ[k] = v
    return calls


def _build_sample_script(tmp_path: Path, uvrange: str | None) -> str:
    workdir = _make_workdir(tmp_path)
    ms_dir = tmp_path / "cal.ms"
    ms_dir.mkdir(exist_ok=True)
    return _build_script(
        ms_str=str(ms_dir),
        workdir=str(workdir),
        init_gain_table=str(workdir / "init_gain.g"),
        bp_table=str(workdir / "BP0.b"),
        bp_field="3C147",
        applycal_field="3C147",
        ref_ant="ea05",
        bp_scan="",
        all_spw="",
        priorcals=[],
        min_bl_per_ant=4,
        uvrange=uvrange,  # type: ignore[arg-type]
        applymode="calflagstrict",
    )


# ---------------------------------------------------------------------------
# Validation / required arguments
# ---------------------------------------------------------------------------


class TestValidation:
    def test_missing_workdir_raises(self, real_ms_raw, tmp_path):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError, match="workdir does not exist"):
            run(real_ms_raw, "3C147", "3C147", "ea05", str(tmp_path / "nodir"))

    def test_applycal_field_is_required(self):
        # No default for applycal_field — calling without it is a TypeError.
        import inspect

        sig = inspect.signature(run)
        assert sig.parameters["applycal_field"].default is inspect.Parameter.empty

    def test_applymode_defaults_to_calflagstrict(self):
        import inspect

        sig = inspect.signature(run)
        assert sig.parameters["applymode"].default == "calflagstrict"


# ---------------------------------------------------------------------------
# execute=False script generation
# ---------------------------------------------------------------------------


class TestScriptGeneration:
    def test_writes_script(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        result = run(real_ms_raw, "3C147", "3C147", "ea05", str(workdir), execute=False)
        assert result["status"] == "ok"
        assert (workdir / "initial_bandpass.py").exists()

    def test_solve_uses_bp_field_applycal_uses_applycal_field(self, real_ms_raw, tmp_path):
        # The whole point of #2: gaincal/bandpass solve on bp_field, but the
        # Step 3 applycal must apply only to applycal_field.
        workdir = _make_workdir(tmp_path)
        run(real_ms_raw, "3C147", "J1331+3030", "ea05", str(workdir), execute=False)
        script = (workdir / "initial_bandpass.py").read_text()

        # Split at the applycal call so we can attribute field= occurrences.
        solve_part, _, applycal_part = script.partition("applycal(")
        assert "field='3C147'" in solve_part  # gaincal + bandpass
        assert "field='J1331+3030'" in applycal_part  # Step 3 applycal
        assert "field='3C147'" not in applycal_part

    def test_applycal_field_empty_is_honored(self, real_ms_raw, tmp_path):
        # field='' (all fields) is a valid, deliberate choice — not the default.
        workdir = _make_workdir(tmp_path)
        run(real_ms_raw, "3C147", "", "ea05", str(workdir), execute=False)
        script = (workdir / "initial_bandpass.py").read_text()
        _, _, applycal_part = script.partition("applycal(")
        assert "field=''" in applycal_part

    def test_default_applymode_in_script(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        run(real_ms_raw, "3C147", "3C147", "ea05", str(workdir), execute=False)
        script = (workdir / "initial_bandpass.py").read_text()
        assert "applymode='calflagstrict'" in script

    def test_calflag_applymode_override_in_script(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        run(
            real_ms_raw,
            "3C147",
            "3C147",
            "ea05",
            str(workdir),
            applymode="calflag",
            execute=False,
        )
        script = (workdir / "initial_bandpass.py").read_text()
        assert "applymode='calflag'" in script
        assert "applymode='calflagstrict'" not in script

    def test_uvrange_written_to_both_solves_and_compiles(self, real_ms_raw, tmp_path, monkeypatch):
        workdir = _make_workdir(tmp_path)
        result = run(
            real_ms_raw,
            "3C147",
            "3C147",
            "ea05",
            str(workdir),
            uvrange="  >1klambda  ",
            execute=False,
        )
        assert result["status"] == "ok"
        assert result["data"]["uvrange"] == ">1klambda"

        script = (workdir / "initial_bandpass.py").read_text()
        calls = _exec_script_with_stubs(script, monkeypatch)
        assert [name for name, _ in calls] == ["gaincal", "bandpass", "applycal"]
        assert calls[0][1]["uvrange"] == ">1klambda"
        assert calls[1][1]["uvrange"] == ">1klambda"
        assert "uvrange" not in calls[2][1]

    @pytest.mark.parametrize("uvrange", ["", "   ", "\t\n"])
    def test_empty_and_whitespace_uvrange_omitted(
        self, real_ms_raw, tmp_path, monkeypatch, uvrange
    ):
        workdir = _make_workdir(tmp_path)
        result = run(
            real_ms_raw,
            "3C147",
            "3C147",
            "ea05",
            str(workdir),
            uvrange=uvrange,
            execute=False,
        )
        assert "uvrange" not in result["data"]

        script = (workdir / "initial_bandpass.py").read_text()
        assert "uvrange=" not in script
        calls = _exec_script_with_stubs(script, monkeypatch)
        assert [name for name, _ in calls] == ["gaincal", "bandpass", "applycal"]
        assert all("uvrange" not in kw for _, kw in calls)


# ---------------------------------------------------------------------------
# CASA-free script generation & execute=True parity for uvrange
# ---------------------------------------------------------------------------


class TestBuildScriptUvrange:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (">1klambda", ">1klambda"),
            ("<40klambda", "<40klambda"),
            ("0~50klambda", "0~50klambda"),
            ("  >1klambda  ", ">1klambda"),
            ('>1"klambda', '>1"klambda'),
            (">1'klambda", ">1'klambda"),
            (">1'2\"\\klambda", ">1'2\"\\klambda"),
        ],
    )
    def test_non_empty_uvrange_compiles_and_reaches_solves_only(
        self, tmp_path, monkeypatch, raw, expected
    ):
        script = _build_sample_script(tmp_path, raw)
        calls = _exec_script_with_stubs(script, monkeypatch)
        assert [name for name, _ in calls] == ["gaincal", "bandpass", "applycal"]
        assert calls[0][1]["uvrange"] == expected
        assert calls[1][1]["uvrange"] == expected
        assert "uvrange" not in calls[2][1]

    @pytest.mark.parametrize("uvrange", ["", "   ", "\t\n", None])
    def test_blank_uvrange_omitted(self, tmp_path, monkeypatch, uvrange):
        script = _build_sample_script(tmp_path, uvrange)
        assert "uvrange=" not in script
        calls = _exec_script_with_stubs(script, monkeypatch)
        assert [name for name, _ in calls] == ["gaincal", "bandpass", "applycal"]
        assert all("uvrange" not in kw for _, kw in calls)

    def test_debug_inject_composes_with_uvrange(self, tmp_path, monkeypatch):
        script = _build_sample_script(tmp_path, ">1klambda")
        injected = debug_mode.inject(
            script,
            {"gaincal": {"minsnr": 2.0}, "bandpass": {"uvrange": "<20klambda"}},
        )
        calls = _exec_script_with_stubs(injected, monkeypatch)
        assert [name for name, _ in calls] == ["gaincal", "bandpass", "applycal"]
        assert calls[0][1]["uvrange"] == ">1klambda"
        assert calls[0][1]["minsnr"] == 2.0
        assert calls[1][1]["uvrange"] == "<20klambda"
        assert "uvrange" not in calls[2][1]


class TestExecuteUvrangeParity:
    def _patch_casa_free_run(self, tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
        ms_dir = tmp_path / "cal.ms"
        ms_dir.mkdir()
        workdir = _make_workdir(tmp_path)
        monkeypatch.setattr(ib_mod, "validate_ms_path", lambda _p: ms_dir)
        monkeypatch.setattr(
            "ms_inspect.util.spw_coverage.check_spw_coverage",
            lambda *_args, **_kwargs: [],
        )
        return ms_dir, workdir

    def test_non_empty_uvrange_execute_and_script_parity(self, tmp_path, monkeypatch):
        ms_dir, workdir = self._patch_casa_free_run(tmp_path, monkeypatch)
        execute_calls = _make_fake_casatasks(monkeypatch)

        result = run(
            str(ms_dir),
            "3C147",
            "J1331+3030",
            "ea05",
            str(workdir),
            uvrange="  >1klambda  ",
            execute=True,
        )
        assert result["status"] == "ok"
        assert result["data"]["uvrange"] == ">1klambda"
        casa_calls = result["provenance"]["casa_calls"]
        assert any("gaincal" in c and "uvrange='>1klambda'" in c for c in casa_calls)
        assert any("bandpass" in c and "uvrange='>1klambda'" in c for c in casa_calls)
        assert [name for name, _ in execute_calls] == ["gaincal", "bandpass", "applycal"]
        assert execute_calls[0][1]["uvrange"] == ">1klambda"
        assert execute_calls[1][1]["uvrange"] == ">1klambda"
        assert "uvrange" not in execute_calls[2][1]

        script = (workdir / "initial_bandpass.py").read_text()
        script_calls = _exec_script_with_stubs(script, monkeypatch)
        assert script_calls == execute_calls

    @pytest.mark.parametrize("uvrange", ["", "   ", "\t\n", None])
    def test_blank_uvrange_omitted_in_execute_and_script(self, tmp_path, monkeypatch, uvrange):
        ms_dir, workdir = self._patch_casa_free_run(tmp_path, monkeypatch)
        execute_calls = _make_fake_casatasks(monkeypatch)

        result = run(
            str(ms_dir),
            "3C147",
            "3C147",
            "ea05",
            str(workdir),
            uvrange=uvrange,  # type: ignore[arg-type]
            execute=True,
        )
        assert "uvrange" not in result["data"]
        assert all("uvrange=" not in c for c in result["provenance"]["casa_calls"])
        assert all("uvrange" not in kw for _, kw in execute_calls)

        script = (workdir / "initial_bandpass.py").read_text()
        assert "uvrange=" not in script
        script_calls = _exec_script_with_stubs(script, monkeypatch)
        assert script_calls == execute_calls

    def test_debug_mode_inject_file_and_wrap_parity(self, tmp_path, monkeypatch):
        ms_dir, workdir = self._patch_casa_free_run(tmp_path, monkeypatch)
        execute_calls = _make_fake_casatasks(monkeypatch)

        result = run(
            str(ms_dir),
            "3C147",
            "3C147",
            "ea05",
            str(workdir),
            uvrange=">1klambda",
            execute=True,
            debug=True,
            debug_params={"gaincal": {"minsnr": 2.0}, "bandpass": {"uvrange": "<20klambda"}},
        )
        assert result["status"] == "ok"
        assert execute_calls[0][1]["uvrange"] == ">1klambda"
        assert execute_calls[0][1]["minsnr"] == 2.0
        assert execute_calls[1][1]["uvrange"] == "<20klambda"
        assert "uvrange" not in execute_calls[2][1]

        script = (workdir / "initial_bandpass.py").read_text()
        script_calls = _exec_script_with_stubs(script, monkeypatch)
        assert script_calls == execute_calls

    @pytest.mark.parametrize("failing_task", ["gaincal", "bandpass"])
    def test_exception_diagnostic_includes_uvrange(self, tmp_path, monkeypatch, failing_task):
        ms_dir, workdir = self._patch_casa_free_run(tmp_path, monkeypatch)
        _make_fake_casatasks(monkeypatch, fail_task=failing_task)

        with pytest.raises(InitialBandpassFailedError, match=r"uvrange='>1klambda'"):
            run(
                str(ms_dir),
                "3C147",
                "3C147",
                "ea05",
                str(workdir),
                uvrange="  >1klambda  ",
                execute=True,
            )


class TestWholeSpwValidationCasaFree:
    def _setup(self, tmp_path: Path, monkeypatch, n_spw: int | None = None) -> tuple[Path, Path]:
        import contextlib

        ms_dir = tmp_path / "cal.ms"
        ms_dir.mkdir()
        workdir = _make_workdir(tmp_path)
        monkeypatch.setattr(ib_mod, "validate_ms_path", lambda _p: ms_dir)
        monkeypatch.setattr(
            "ms_inspect.util.spw_coverage.check_spw_coverage",
            lambda *_args, **_kwargs: [],
        )
        if n_spw is not None:

            @contextlib.contextmanager
            def _fake_open_table(path, **_kw):
                if str(path).endswith("SPECTRAL_WINDOW"):

                    class _Tb:
                        def nrows(self):
                            return n_spw

                    yield _Tb()
                else:
                    raise OSError("unreadable")

            monkeypatch.setattr(ib_mod, "open_table", _fake_open_table)
        return ms_dir, workdir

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
    def test_rejects_chan_and_malformed_all_spw_without_writing_script(
        self, tmp_path, monkeypatch, bad_spw, match
    ):
        from ms_inspect.exceptions import ComputationError

        ms_dir, workdir = self._setup(tmp_path, monkeypatch)
        with pytest.raises(ComputationError, match=match):
            run(
                str(ms_dir),
                "3C147",
                "3C147",
                "ea05",
                str(workdir),
                all_spw=bad_spw,
                execute=False,
            )
        assert not (workdir / "initial_bandpass.py").exists()

    def test_validates_bounds_against_spectral_window_and_allows_valid_whole_spw(
        self, tmp_path, monkeypatch
    ):
        from ms_inspect.exceptions import ComputationError

        ms_dir, workdir = self._setup(tmp_path, monkeypatch, n_spw=2)

        for oob in ("2", "0~2", "99,*"):
            with pytest.raises(ComputationError, match="out of range"):
                run(
                    str(ms_dir),
                    "3C147",
                    "3C147",
                    "ea05",
                    str(workdir),
                    all_spw=oob,
                    execute=False,
                )
        assert not (workdir / "initial_bandpass.py").exists()

        for good in ("", "*", "0", "0~1", "0,1"):
            res = run(
                str(ms_dir),
                "3C147",
                "3C147",
                "ea05",
                str(workdir),
                all_spw=good,
                execute=False,
            )
            assert res["status"] == "ok"


# ---------------------------------------------------------------------------
# Response envelope
# ---------------------------------------------------------------------------


class TestResponse:
    def test_response_records_applycal_field_and_applymode(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        result = run(
            real_ms_raw,
            "3C147",
            "J1331+3030",
            "ea05",
            str(workdir),
            applymode="calflag",
            execute=False,
        )
        data = result["data"]
        assert data["bp_field"] == "3C147"
        assert data["applycal_field"] == "J1331+3030"
        assert data["applymode"] == "calflag"


# ---------------------------------------------------------------------------
# SpW-coverage guardrail (real CASA metadata, not the swallow-and-degrade
# fallback — see module docstring)
# ---------------------------------------------------------------------------


class TestSpwCoverageWiring:
    def test_warning_surfaces_when_solve_field_misses_a_spw(self, real_ms_raw, tmp_path):
        # Solve on J1331+3030 (spw0 only, per the fixture); the explicit
        # target 3C147 was observed on spw0+spw1. That's a real gap —
        # check_spw_coverage must find it against real metadata, and run()
        # must surface it in the top-level response, not swallow it.
        workdir = _make_workdir(tmp_path)
        result = run(
            real_ms_raw,
            "J1331+3030",
            "J1331+3030",
            "ea05",
            str(workdir),
            target_fields="3C147",
            execute=False,
        )
        assert any("SpW coverage gap" in w for w in result["warnings"])

    def test_no_warning_when_solve_field_covers_every_spw(self, real_ms_raw, tmp_path):
        # 3C147 was observed on both spw0 and spw1, so it covers everything
        # the (intent-inferred) target J1331+3030 needs. No warning is the
        # correct real answer here, not an accident of a fallback.
        workdir = _make_workdir(tmp_path)
        result = run(real_ms_raw, "3C147", "3C147", "ea05", str(workdir), execute=False)
        assert not any("SpW coverage gap" in w for w in result["warnings"])
