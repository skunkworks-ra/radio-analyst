"""
Unit tests for ms_generate_priorcals and ms_verify_priorcals.

No CASA required. Tests cover:
- priorcals.run: script generation, workdir validation
- priorcals_check.run: table existence and validation logic
"""

from __future__ import annotations

from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# ms_generate_priorcals
# ---------------------------------------------------------------------------


class TestGeneratePriorcals:
    def _make_ms(self, tmp_path) -> Path:
        ms = tmp_path / "test.ms"
        ms.mkdir()
        (ms / "table.info").write_text("Type = Measurement Set\n")
        return ms

    def test_missing_workdir_raises(self, tmp_path):
        from ms_inspect.exceptions import ComputationError
        from ms_modify.priorcals import run

        ms = self._make_ms(tmp_path)
        with pytest.raises(ComputationError, match="workdir does not exist"):
            run(str(ms), str(tmp_path / "nodir"))

    def test_execute_false_writes_script(self, tmp_path):
        from ms_modify.priorcals import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        result = run(str(ms), str(workdir), execute=False)
        assert result["status"] == "ok"
        assert (workdir / "priorcals.py").exists()

    def test_script_contains_all_four_gencal_calls(self, tmp_path):
        from ms_modify.priorcals import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        run(str(ms), str(workdir), execute=False)
        script = (workdir / "priorcals.py").read_text()
        for caltype in ("gc", "opac", "rq", "antpos"):
            assert f'caltype="{caltype}"' in script or f"caltype='{caltype}'" in script

    def test_script_contains_ms_path(self, tmp_path):
        from ms_modify.priorcals import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        run(str(ms), str(workdir), execute=False)
        script = (workdir / "priorcals.py").read_text()
        assert str(ms) in script

    def test_response_includes_expected_tables(self, tmp_path):
        from ms_modify.priorcals import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        result = run(str(ms), str(workdir), execute=False)
        expected = result["data"]["expected_tables"]["value"]
        assert any("gain_curves.gc" in t for t in expected)
        assert any("opacities.opac" in t for t in expected)

    def test_script_computes_opacity_from_weather(self, tmp_path):
        """opac must be computed from the WEATHER subtable via plotweather and
        passed to gencal(caltype='opac', parameter=...). A bare gencal opac call
        with no parameter always yields a 0-row table, so the script must gate on
        WEATHER and supply the computed zenith opacities."""
        from ms_modify.priorcals import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        run(str(ms), str(workdir), execute=False)
        script = (workdir / "priorcals.py").read_text()
        assert "plotweather" in script
        assert "WEATHER" in script
        assert "parameter=_tau" in script

    def test_script_gates_rq_on_syspower(self, tmp_path):
        """rq generation must be gated on SYSPOWER subtable presence (WIDAR
        evidence), not an observation-date cutoff — date proxies misclassify
        2010-11 commissioning-era WIDAR data."""
        from ms_modify.priorcals import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        run(str(ms), str(workdir), execute=False)
        script = (workdir / "priorcals.py").read_text()
        assert "SYSPOWER" in script
        assert "MJD" not in script


# ---------------------------------------------------------------------------
# ms_verify_priorcals — _check_table logic
# ---------------------------------------------------------------------------


class TestVerifyPriorcals:
    def _make_ms(self, tmp_path) -> Path:
        ms = tmp_path / "test.ms"
        ms.mkdir()
        (ms / "table.info").write_text("Type = Measurement Set\n")
        return ms

    def test_missing_workdir_raises(self, tmp_path):
        from ms_inspect.exceptions import ComputationError
        from ms_inspect.tools.priorcals_check import run

        ms = self._make_ms(tmp_path)
        with pytest.raises(ComputationError, match="workdir does not exist"):
            run(str(ms), str(tmp_path / "nodir"))

    def test_missing_tables_reported(self, tmp_path):
        from ms_inspect.tools.priorcals_check import _check_table

        result = _check_table(str(tmp_path / "nonexistent.gc"))
        assert not result["exists"]
        assert not result["valid"]
        assert result["n_rows"] == 0

    def test_all_missing_reports_n_missing(self, tmp_path):
        from ms_inspect.tools.priorcals_check import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        result = run(str(ms), str(workdir), table_names=["gain_curves.gc", "antpos.ap"])
        assert result["data"]["n_missing"]["value"] == 2
        assert not result["data"]["all_valid"]["value"]

    def test_custom_table_names_respected(self, tmp_path):
        from ms_inspect.tools.priorcals_check import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        result = run(str(ms), str(workdir), table_names=["gain_curves.gc"])
        assert result["data"]["n_checked"]["value"] == 1

    def test_default_checks_four_tables(self, tmp_path):
        from ms_inspect.tools.priorcals_check import run

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        result = run(str(ms), str(workdir))
        assert result["data"]["n_checked"]["value"] == 4

    def test_telescope_vla_formatted_and_unwrapped_on_wire(self, tmp_path):
        from unittest.mock import patch

        from ms_inspect.tools import priorcals_check
        from ms_inspect.util.formatting import wire_envelope
        from ms_inspect.util.telescope import profile_from_name

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()

        with patch.object(
            priorcals_check, "resolve_telescope", return_value=profile_from_name("EVLA")
        ):
            res = priorcals_check.run(str(ms), str(workdir), table_names=["gain_curves.gc"])

        assert res["data"]["telescope"] == {"value": "VLA", "flag": "COMPLETE"}
        assert res["completeness_summary"] == "COMPLETE"
        assert any("OBSERVATION" in c for c in res["provenance"]["casa_calls"])
        assert any("Run priorcals.py first" in w for w in res["warnings"])

        wire = wire_envelope(res)
        assert wire["data"]["telescope"] == "VLA"
        assert "telescope" not in wire["field_flags"]
        assert wire["completeness_summary"] == "COMPLETE"

    def test_telescope_non_vla_meerkat_warning_and_wire(self, tmp_path):
        from unittest.mock import patch

        from ms_inspect.tools import priorcals_check
        from ms_inspect.util.formatting import wire_envelope
        from ms_inspect.util.telescope import profile_from_name

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()

        with patch.object(
            priorcals_check, "resolve_telescope", return_value=profile_from_name("MeerKAT")
        ):
            res = priorcals_check.run(str(ms), str(workdir), table_names=["gain_curves.gc"])

        assert res["data"]["telescope"] == {"value": "MeerKAT", "flag": "COMPLETE"}
        assert res["completeness_summary"] == "COMPLETE"
        assert any("OBSERVATION" in c for c in res["provenance"]["casa_calls"])
        assert any("MeerKAT" in w and "expected" in w for w in res["warnings"])
        assert not any("Run priorcals.py first" in w for w in res["warnings"])

        wire = wire_envelope(res)
        assert wire["data"]["telescope"] == "MeerKAT"
        assert "telescope" not in wire["field_flags"]
        assert wire["completeness_summary"] == "COMPLETE"

    def test_telescope_unrecognised_returns_unavailable_field_and_wire_flag(self, tmp_path):
        from unittest.mock import patch

        from ms_inspect.tools import priorcals_check
        from ms_inspect.util.formatting import wire_envelope

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()

        with patch.object(priorcals_check, "resolve_telescope", return_value=None):
            res = priorcals_check.run(str(ms), str(workdir), table_names=["gain_curves.gc"])

        tel = res["data"]["telescope"]
        assert tel["value"] is None
        assert tel["flag"] == "UNAVAILABLE"
        assert "TELESCOPE_NAME" in tel["note"]
        assert res["completeness_summary"] == "UNAVAILABLE"
        assert any("OBSERVATION" in c for c in res["provenance"]["casa_calls"])
        assert any("Could not resolve telescope" in w for w in res["warnings"])

        wire = wire_envelope(res)
        assert wire["data"]["telescope"] is None
        assert wire["field_flags"]["telescope"]["flag"] == "UNAVAILABLE"
        assert wire["completeness_summary"] == "UNAVAILABLE"

    def test_telescope_read_exception_returns_unavailable_field_and_wire_flag(self, tmp_path):
        from unittest.mock import patch

        from ms_inspect.tools import priorcals_check
        from ms_inspect.util.formatting import wire_envelope

        ms = self._make_ms(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()

        with patch.object(
            priorcals_check, "resolve_telescope", side_effect=RuntimeError("OBSERVATION corrupt")
        ):
            res = priorcals_check.run(str(ms), str(workdir), table_names=["gain_curves.gc"])

        tel = res["data"]["telescope"]
        assert tel["value"] is None
        assert tel["flag"] == "UNAVAILABLE"
        assert "OBSERVATION corrupt" in tel["note"]
        assert res["completeness_summary"] == "UNAVAILABLE"
        assert any("OBSERVATION" in c for c in res["provenance"]["casa_calls"])
        assert any("OBSERVATION corrupt" in w for w in res["warnings"])

        wire = wire_envelope(res)
        assert wire["data"]["telescope"] is None
        assert wire["field_flags"]["telescope"]["flag"] == "UNAVAILABLE"
        assert wire["completeness_summary"] == "UNAVAILABLE"


def test_priorcals_records_stage_when_all_priors_skip(tmp_path):
    """Non-VLA telescopes where all 4 gencal tables skip must still write a
    'priorcals' stage_log.jsonl entry so ms_workflow_status marks priorcals done."""
    from unittest.mock import patch

    from ms_inspect.util.stage_log import completed_stages, read_stage_log
    from ms_modify import priorcals

    ms = tmp_path / "meerkat.ms"
    ms.mkdir()
    (ms / "table.info").write_text("Type = Measurement Set\n")
    workdir = tmp_path / "work"
    workdir.mkdir()

    # Check script template contains empty-priorcals fallback
    priorcals.run(str(ms), str(workdir), execute=False)
    script = (workdir / "priorcals.py").read_text()
    assert 'measurement={"n_priorcals": 0, "skipped": skipped}' in script

    # Check execute=True writes stage_log.jsonl entry when every table skips
    with patch.object(priorcals, "_table_nrows", return_value=0):
        import sys
        import types

        fake_casatasks = types.SimpleNamespace(
            gencal=lambda **kw: (_ for _ in ()).throw(RuntimeError("not VLA"))
        )
        with patch.dict(sys.modules, {"casatasks": fake_casatasks}):
            res = priorcals.run(str(ms), str(workdir), execute=True)

    assert res["status"] == "ok"
    assert res["data"]["n_priorcals"] == 0
    entries = read_stage_log(str(workdir))
    assert "priorcals" in completed_stages(entries)
    assert entries[-1]["stage"] == "priorcals"
    assert entries[-1]["measurement"]["n_priorcals"] == 0
