"""
Unit tests for ms_gaincal.

This tool had no dedicated unit-test file at all before this — see
tests/unit/test_bandpass.py's module docstring for the shared reason
(check_spw_coverage needs a real MS, tests/unit/conftest.py, to be
exercised for real rather than silently falling back).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ms_modify.gaincal import run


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
                str(tmp_path / "nodir" / "gain.g"),
                str(tmp_path / "nodir"),
            )


class TestScriptGeneration:
    def test_writes_script(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / "gain.g")
        result = run(real_ms_raw, "3C147", "", caltable, str(workdir), execute=False)
        assert result["status"] == "ok"
        script_path = Path(result["data"]["script_path"]["value"])
        assert script_path.exists()
        assert "field='3C147'" in script_path.read_text()

    def test_gainfield_written_when_given(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        prior = workdir / "gain.fluxscaled"
        prior.mkdir()
        result = run(
            real_ms_raw,
            "3C147",
            "",
            str(workdir / "pcal1.g"),
            str(workdir),
            gaintable=[str(prior)],
            interp=["linear"],
            gainfield=["J1331+3030"],
            execute=False,
        )
        text = Path(result["data"]["script_path"]["value"]).read_text()
        assert "gainfield=['J1331+3030']," in text

    def test_gainfield_omitted_by_default(self, real_ms_raw, tmp_path):
        # Scripts for calls that pass no gainfield stay as they were.
        workdir = _make_workdir(tmp_path)
        result = run(real_ms_raw, "3C147", "", str(workdir / "gain.g"), str(workdir))
        text = Path(result["data"]["script_path"]["value"]).read_text()
        assert "gainfield=" not in text

    def test_uvrange_written_when_given(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        result = run(
            real_ms_raw, "3C147", "", str(workdir / "g.G"), str(workdir), uvrange="<40klambda"
        )
        assert "    uvrange='<40klambda'," in (workdir / "gaincal_g_G.py").read_text()
        assert result["data"]["uvrange"] == "<40klambda"

    def test_uvrange_omitted_by_default(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        run(real_ms_raw, "3C147", "", str(workdir / "g.G"), str(workdir))
        assert "uvrange=" not in (workdir / "gaincal_g_G.py").read_text()

    def test_uvrange_by_field_limits_only_the_named_field(self, real_ms_raw, tmp_path, monkeypatch):
        import casatasks

        workdir = _make_workdir(tmp_path)
        caltable = workdir / "gain.G"
        calls = []

        def fake_gaincal(**kw):
            calls.append((kw["field"], kw.get("uvrange", ""), kw["append"]))
            caltable.mkdir(exist_ok=True)

        monkeypatch.setattr(casatasks, "gaincal", fake_gaincal)
        # The generated script sets environment variables; keep them out of other tests.
        monkeypatch.setattr(os, "environ", dict(os.environ))
        args = (real_ms_raw, "3C147,J0555+3948,J0203+1134", "", str(caltable), str(workdir))
        by_field = {"3C147": "<40klambda"}
        want = [("J0555+3948,J0203+1134", "", False), ("3C147", "<40klambda", True)]

        run(*args, uvrange_by_field=by_field)
        script = (workdir / "gaincal_gain_G.py").read_text()
        exec(compile(script, "gaincal_gain_G.py", "exec"), {"__name__": "__main__"})
        assert calls == want

        calls.clear()
        run(*args, uvrange_by_field=by_field, execute=True)
        assert calls == want

    def test_uvrange_by_field_only_field_is_one_plain_solve(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        run(
            real_ms_raw,
            "3C147",
            "",
            str(workdir / "g.G"),
            str(workdir),
            uvrange_by_field={"3C147": "<40klambda"},
        )
        text = (workdir / "gaincal_g_G.py").read_text()
        assert "    uvrange='<40klambda'," in text
        assert "append=" not in text

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"uvrange_by_field": {"3C48": "<40klambda"}}, "not in field"),
            ({"uvrange_by_field": {"3C147": "<40klambda"}, "uvrange": "<5klambda"}, "not both"),
            (
                {
                    "uvrange_by_field": {"3C147": "<40klambda"},
                    "debug": True,
                    "debug_params": {"gaincal": {"uvrange": ""}},
                },
                "may not override",
            ),
        ],
    )
    def test_uvrange_by_field_bad_calls_raise(self, real_ms_raw, tmp_path, kwargs, match):
        from ms_inspect.exceptions import ComputationError

        workdir = _make_workdir(tmp_path)
        with pytest.raises(ComputationError, match=match):
            run(real_ms_raw, "3C147,J0555+3948", "", str(workdir / "g.G"), str(workdir), **kwargs)

    def test_gainfield_length_mismatch_raises(self, real_ms_raw, tmp_path):
        from ms_inspect.exceptions import ComputationError

        workdir = _make_workdir(tmp_path)
        prior = workdir / "gain.fluxscaled"
        prior.mkdir()
        with pytest.raises(ComputationError, match="gainfield length"):
            run(
                real_ms_raw,
                "3C147",
                "",
                str(workdir / "pcal1.g"),
                str(workdir),
                gaintable=[str(prior)],
                gainfield=["a", "b"],
            )


class TestSpwCoverageWiring:
    def test_warning_surfaces_when_solve_field_misses_a_spw(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / "gain.g")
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
        caltable = str(workdir / "gain.g")
        result = run(real_ms_raw, "3C147", "", caltable, str(workdir), execute=False)
        assert not any("SpW coverage gap" in w for w in result["warnings"])
