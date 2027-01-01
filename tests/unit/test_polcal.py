"""
Unit tests for ms_polcal.

This tool had no dedicated unit-test file at all before this — see
tests/unit/test_bandpass.py's module docstring for the shared reason
(check_spw_coverage needs a real MS, tests/unit/conftest.py, to be
exercised for real rather than silently falling back). polcal has no spw
selection of its own — it always solves on every SpW the field carries, so
the guardrail call passes spw='' unconditionally (see polcal.py's own
comment at the check_spw_coverage call site).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ms_modify.polcal import run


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
                str(tmp_path / "nodir" / "pol.df"),
                str(tmp_path / "nodir"),
                poltype="Df",
            )


class TestScriptGeneration:
    def test_writes_script(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / "pol.df")
        result = run(real_ms_raw, "3C147", caltable, str(workdir), poltype="Df", execute=False)
        assert result["status"] == "ok"
        script_path = Path(result["data"]["script_path"]["value"])
        assert script_path.exists()
        assert "field='3C147'" in script_path.read_text()
        assert "gainfield=" not in script_path.read_text()

    def test_gainfield_written_when_given(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        prior = workdir / "gain.G"
        prior.mkdir()
        result = run(
            real_ms_raw,
            "3C147",
            str(workdir / "pol.df"),
            str(workdir),
            poltype="Df",
            gaintable=[str(prior)],
            gainfield=["3C147"],
            execute=False,
        )
        text = Path(result["data"]["script_path"]["value"]).read_text()
        assert "gainfield=['3C147']," in text

    def test_gainfield_length_mismatch_raises(self, real_ms_raw, tmp_path):
        from ms_inspect.exceptions import ComputationError

        workdir = _make_workdir(tmp_path)
        prior = workdir / "gain.G"
        prior.mkdir()
        with pytest.raises(ComputationError, match="gainfield length"):
            run(
                real_ms_raw,
                "3C147",
                str(workdir / "pol.df"),
                str(workdir),
                poltype="Df",
                gaintable=[str(prior)],
                gainfield=[],
            )


class TestSpwCoverageWiring:
    def test_warning_surfaces_when_solve_field_misses_a_spw(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / "pol.df")
        result = run(
            real_ms_raw,
            "J1331+3030",
            caltable,
            str(workdir),
            poltype="Df",
            target_fields="3C147",
            execute=False,
        )
        assert any("SpW coverage gap" in w for w in result["warnings"])

    def test_no_warning_when_solve_field_covers_every_spw(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / "pol.df")
        result = run(real_ms_raw, "3C147", caltable, str(workdir), poltype="Df", execute=False)
        assert not any("SpW coverage gap" in w for w in result["warnings"])


class TestScriptSafety:
    def test_build_script_docstring_matches_script_filename(self, tmp_path):
        from ms_modify.polcal import _build_script, _script_path

        caltable = str(tmp_path / "pol.df")
        expected_name = _script_path(tmp_path, caltable).name
        assert expected_name == "polcal_pol_df.py"
        script = _build_script(
            ms_str="/tmp/x.ms",
            caltable=caltable,
            workdir=str(tmp_path),
            field="3C147",
            poltype="Df",
            solint="inf",
            combine="scan",
            refant="ea01",
            gaintable=[],
            interp=[],
            parang=True,
        )
        assert f"Run with: python {expected_name}" in script

    def test_build_script_compiles_with_adversarial_caltable_and_field(self):
        """Quotes, backslashes, braces, triple quotes, and newlines compile cleanly."""
        import warnings

        from ms_modify.polcal import _build_script

        adv_caltable = '/tmp/work/p\'a"b\\x1{x}"""\n.df'
        adv_field = 'f\'a"b\\x1{x}"""\n'
        script = _build_script(
            ms_str="/tmp/x.ms",
            caltable=adv_caltable,
            workdir="/tmp/work",
            field=adv_field,
            poltype="Df",
            solint="inf",
            combine="scan",
            refant="ea01",
            gaintable=[],
            interp=[],
            parang=True,
        )
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            compile(script, "<polcal_test>", "exec")
        assert f'print("Done. Caltable written to:", {adv_caltable!r})' in script
