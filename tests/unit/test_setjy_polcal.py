"""
Unit tests for ms_setjy_polcal (script-generation path; no execute=True).

The execute=True probe runs CASA setjy and is integration-only. These tests
cover the execute=False path: pol terms fit from the catalogue, and the
self-contained probe→fit→apply script that is emitted.

They deliberately exercise a real read of the observed band
(_read_band_range_ghz, real_ms_raw — see tests/unit/conftest.py), rather than
a fake `table.info`-only MS. Against the fake MS, that read always failed and
silently fell back to "fits will use the full catalogue range (NOT
per-band)" — a real scientific-correctness feature (spix/polindex/polangle
are per-band local expansions, not global fits) with zero coverage of it
ever actually engaging. _read_band_range_ghz reads the whole
SPECTRAL_WINDOW table, not a per-field selection, so it doesn't care that
the fixture's fields are 3C147/J1331+3030 rather than the "3C286" catalogue
name used for lookup below — those are two independent things (MS band vs.
catalogue entry).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from ms_modify.setjy_polcal import run


def _make_workdir(tmp_path) -> Path:
    workdir = tmp_path / "work"
    workdir.mkdir()
    return workdir


class TestRunValidation:
    def test_missing_workdir_raises(self, real_ms_raw, tmp_path):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError, match="workdir does not exist"):
            run(real_ms_raw, "3C286", str(tmp_path / "nodir"), reffreq_ghz=1.5)

    def test_unknown_calibrator_raises(self, real_ms_raw, tmp_path):
        from ms_inspect.exceptions import ComputationError

        workdir = _make_workdir(tmp_path)
        with pytest.raises(ComputationError, match="lookup failed"):
            run(real_ms_raw, "J9999+0000", str(workdir), reffreq_ghz=1.5)

    @pytest.mark.parametrize("cal_name", ["3C84", "J0319+4130", "OQ208"])
    def test_unpolarized_leakage_calibrator_raises_clear_error(
        self, real_ms_raw, tmp_path, cal_name
    ):
        from ms_inspect.exceptions import ComputationError

        workdir = _make_workdir(tmp_path)
        with pytest.raises(ComputationError, match=r"unpolarized.*should not be passed"):
            run(real_ms_raw, cal_name, str(workdir), reffreq_ghz=5.5)

    def test_3c147_unpolarized_lband_raises_clear_error(self, real_ms_raw, tmp_path):
        from ms_inspect.exceptions import ComputationError

        workdir = _make_workdir(tmp_path)
        # real_ms_raw spans 1.0-2.016 GHz where 3C147 has 0 polarization-angle nodes.
        with pytest.raises(ComputationError, match=r"unpolarized.*should not be passed"):
            run(real_ms_raw, "3C147", str(workdir), reffreq_ghz=1.5)


def _run(real_ms_raw, tmp_path, **kw):
    workdir = _make_workdir(tmp_path)
    kw.setdefault("reffreq_ghz", 1.5)
    result = run(real_ms_raw, "3C286", str(workdir), **kw)
    script = (workdir / "setjy_polcal.py").read_text()
    return result, script


class TestScriptGeneration:
    def test_3c286_succeeds_without_catalogue_flux(self, real_ms_raw, tmp_path):
        # 3C286's 2019 epoch has no Stokes I; the tool must still produce a script.
        result, _ = _run(real_ms_raw, tmp_path)
        assert result["status"] == "ok"
        assert result["data"]["stokes_i_source"].startswith("Perley-Butler 2017")

    def test_script_is_valid_python(self, real_ms_raw, tmp_path):
        _, script = _run(real_ms_raw, tmp_path)
        ast.parse(script)  # raises SyntaxError if malformed

    def test_script_probes_perley_butler_and_applies_manual(self, real_ms_raw, tmp_path):
        _, script = _run(real_ms_raw, tmp_path)
        # Probe with PB virtual model, then apply the manual polarized model.
        assert (
            "standard='Perley-Butler 2017'" in script or 'standard="Perley-Butler 2017"' in script
        )
        assert "usescratch=False" in script  # probe
        assert 'standard="manual"' in script  # apply
        assert "usescratch=True" in script  # apply writes MODEL_DATA
        assert "spwsforfield" in script  # SPW auto-discovery
        assert "np.linalg.lstsq" in script  # in-script Stokes I fit

    def test_pol_coeffs_embedded_as_literals(self, real_ms_raw, tmp_path):
        result, script = _run(real_ms_raw, tmp_path)
        # The polindex/polangle from the catalogue must appear in the script.
        c0 = result["data"]["polindex_c0"]
        assert f"{c0}" in script or "polindex = [" in script

    def test_min_chunk_mhz_threaded(self, real_ms_raw, tmp_path):
        result, script = _run(real_ms_raw, tmp_path, min_chunk_mhz=16.0)
        assert result["data"]["min_chunk_mhz"] == 16.0
        assert "min_chunk_mhz = 16.0" in script

    def test_polcoeffs_match_2019_lband(self, real_ms_raw, tmp_path):
        # ~9.8% pol, PA ~33° near 1.5 GHz from the 2019 table.
        result, _ = _run(real_ms_raw, tmp_path)
        assert result["data"]["polindex_c0"] == pytest.approx(0.099, abs=0.01)


class TestBandRangeWiring:
    """The real point of #2 in the audit: _read_band_range_ghz must be
    exercised for real, not silently degrade to the whole-catalogue-range
    fallback. real_ms_raw's two SPWs span 1.0-2.016 GHz."""

    def test_no_band_read_fallback_warning(self, real_ms_raw, tmp_path):
        result, _ = _run(real_ms_raw, tmp_path)
        assert not any("NOT per-band" in w for w in result["warnings"])

    def test_reffreq_inside_the_real_band_does_not_warn(self, real_ms_raw, tmp_path):
        result, _ = _run(real_ms_raw, tmp_path)
        assert not any("outside the observed band" in w for w in result["warnings"])

    def test_reffreq_outside_the_real_band_warns_with_real_bounds(self, real_ms_raw, tmp_path):
        # 5.0 GHz is nowhere near this fixture's real 1.0-2.016 GHz SPWs.
        result, _ = _run(real_ms_raw, tmp_path, reffreq_ghz=5.0)
        matches = [w for w in result["warnings"] if "outside the observed band" in w]
        assert len(matches) == 1
        assert "1.000" in matches[0]
        assert "2.016" in matches[0]

    def test_reffreq_defaults_to_the_band_centre(self, real_ms_raw, tmp_path):
        result, _ = _run(real_ms_raw, tmp_path, reffreq_ghz=None)
        lo, hi = result["data"]["band_range_ghz"]
        assert result["data"]["reffreq_ghz"] == pytest.approx((lo + hi) / 2.0)
        assert result["data"]["reffreq_source"].startswith("band centre")

    def test_spw_parameter_restricts_band_and_script_probe(self, real_ms_raw, tmp_path):
        (tmp_path / "all").mkdir()
        (tmp_path / "spw0").mkdir()
        result_all, _ = _run(real_ms_raw, tmp_path / "all", reffreq_ghz=None)
        result_spw0, script_spw0 = _run(real_ms_raw, tmp_path / "spw0", spw="0", reffreq_ghz=None)
        lo_all, hi_all = result_all["data"]["band_range_ghz"]
        lo_0, hi_0 = result_spw0["data"]["band_range_ghz"]
        assert hi_0 < hi_all
        assert lo_0 >= lo_all
        assert "allowed_spws = [0]" in script_spw0

    def test_full_stokes_filter_excludes_2corr_xband_setup_spw(self, tmp_path):
        from unittest.mock import MagicMock, patch

        import numpy as np

        from ms_modify import setjy_polcal

        spw_tb = MagicMock()
        spw_tb.__enter__.return_value = spw_tb
        spw_tb.nrows.return_value = 3
        spw_tb.getcell.side_effect = lambda col, i: (
            np.array([8.4e9, 8.6e9]) if i == 0 else np.array([1.3e9 + 0.2e9 * i, 1.4e9 + 0.2e9 * i])
        )
        dd_tb = MagicMock()
        dd_tb.__enter__.return_value = dd_tb
        dd_tb.getcol.return_value = [0, 1, 2]

        def fake_open(path, **kw):
            return dd_tb if str(path).endswith("DATA_DESCRIPTION") else spw_tb

        with (
            patch.object(setjy_polcal, "open_table", side_effect=fake_open),
            patch(
                "ms_inspect.util.selection.corr_codes_by_ddid",
                return_value=[[5, 8], [5, 6, 7, 8], [5, 6, 7, 8]],
            ),
        ):
            lo, hi = setjy_polcal._read_band_range_ghz(str(tmp_path / "obs.ms"))
            spws = setjy_polcal._select_polcal_spw_ids(str(tmp_path / "obs.ms"))

        assert spws == [1, 2]
        assert lo == pytest.approx(1.5, abs=1e-3)
        assert hi == pytest.approx(1.8, abs=1e-3)

    def test_explicit_spw_intersects_full_pol_warns_dropped_and_errors_when_empty(self, tmp_path):
        from unittest.mock import MagicMock, patch

        import numpy as np

        from ms_inspect.exceptions import ComputationError
        from ms_modify import setjy_polcal

        ms = tmp_path / "obs.ms"
        ms.mkdir()
        (ms / "table.info").write_text("Type = Measurement Set\n")
        wd = _make_workdir(tmp_path)

        spw_tb = MagicMock()
        spw_tb.__enter__.return_value = spw_tb
        spw_tb.nrows.return_value = 3
        spw_tb.getcell.side_effect = lambda col, i: (
            np.array([8.4e9, 8.6e9]) if i == 0 else np.array([1.0e9 + 0.3e9 * i, 1.3e9 + 0.3e9 * i])
        )
        dd_tb = MagicMock()
        dd_tb.__enter__.return_value = dd_tb
        dd_tb.getcol.return_value = [0, 1, 2]

        def fake_open(path, **kw):
            if str(path).endswith("DATA_DESCRIPTION"):
                return dd_tb
            if str(path).endswith("SPECTRAL_WINDOW"):
                return spw_tb
            raise OSError("no obs table")

        with (
            patch.object(setjy_polcal, "open_table", side_effect=fake_open),
            patch(
                "ms_inspect.util.selection.corr_codes_by_ddid",
                return_value=[[5, 8], [5, 6, 7, 8], [5, 6, 7, 8]],
            ),
        ):
            # Explicit spw="0~2" intersects with full_pol {1, 2} -> drops 2-corr SPW 0.
            assert setjy_polcal._select_polcal_spw_ids(str(ms), spw="0~2") == [1, 2]
            lo, hi = setjy_polcal._read_band_range_ghz(str(ms), spw="0~2")
            assert lo == pytest.approx(1.3, abs=1e-3)
            assert hi == pytest.approx(1.9, abs=1e-3)

            res = setjy_polcal.run(str(ms), "3C286", str(wd), spw="0~2", reffreq_ghz=None)
            assert res["data"]["spw"] == "1~2"
            assert any("non-full-Stokes SpW(s) 0" in w and "1~2" in w for w in res["warnings"])
            script = Path(res["data"]["script_path"]["value"]).read_text()
            assert "allowed_spws = [1, 2]" in script
            assert "    spw='1~2'," in script
            assert "\"spw\": '1~2'" in script

            # Explicit spw="1~2" (all full-Stokes) -> no dropped warning.
            res_clean = setjy_polcal.run(str(ms), "3C286", str(wd), spw="1~2", reffreq_ghz=1.5)
            assert not any("non-full-Stokes" in w for w in res_clean["warnings"])

            # Explicit spw="0" (only 2-corr SPW) -> ComputationError everywhere (never swallowed).
            with pytest.raises(ComputationError, match="no full-Stokes"):
                setjy_polcal._select_polcal_spw_ids(str(ms), spw="0")
            with pytest.raises(ComputationError, match="no full-Stokes"):
                setjy_polcal._read_band_range_ghz(str(ms), spw="0")
            with pytest.raises(ComputationError, match="no full-Stokes"):
                setjy_polcal.run(str(ms), "3C286", str(wd), spw="0", reffreq_ghz=1.5)

            # Out-of-range spw="99" -> ComputationError (never swallowed into NOT per-band).
            with pytest.raises(ComputationError, match="out of range"):
                setjy_polcal.run(str(ms), "3C286", str(wd), spw="99", reffreq_ghz=1.5)

    def test_2corr_only_ms_allows_explicit_spw_and_rejects_chan_syntax(self, tmp_path):
        import warnings
        from unittest.mock import MagicMock, patch

        import numpy as np

        from ms_inspect.exceptions import ComputationError
        from ms_modify import setjy_polcal

        ms = tmp_path / "twocorr.ms"
        ms.mkdir()
        (ms / "table.info").write_text("Type = Measurement Set\n")
        wd = _make_workdir(tmp_path)

        spw_tb = MagicMock()
        spw_tb.__enter__.return_value = spw_tb
        spw_tb.nrows.return_value = 2
        spw_tb.getcell.side_effect = lambda col, i: (
            np.array([1.0e9, 1.5e9]) if i == 0 else np.array([1.5e9, 2.0e9])
        )
        dd_tb = MagicMock()
        dd_tb.__enter__.return_value = dd_tb
        dd_tb.getcol.return_value = [0, 1]

        def fake_open(path, **kw):
            if str(path).endswith("DATA_DESCRIPTION"):
                return dd_tb
            if str(path).endswith("SPECTRAL_WINDOW"):
                return spw_tb
            raise OSError("no obs table")

        with (
            patch.object(setjy_polcal, "open_table", side_effect=fake_open),
            patch(
                "ms_inspect.util.selection.corr_codes_by_ddid",
                return_value=[[5, 8], [5, 8]],
            ),
        ):
            # 2-corr-only MS has empty full_pol -> explicit spw='0' works cleanly.
            res = setjy_polcal.run(str(ms), "3C286", str(wd), spw="0", reffreq_ghz=1.25)
            assert res["status"] == "ok"
            assert res["data"]["spw"] == "0"

            # :chan is rejected with a whole-SpW suggestion.
            with pytest.raises(ComputationError, match=r"spw='0'"):
                setjy_polcal.run(str(ms), "3C286", str(wd), spw="0:5~58", reffreq_ghz=1.25)

        # Adversarial calibrator/field compile cleanly under SyntaxWarning as error.
        script = setjy_polcal._build_script(
            "/tmp/x.ms",
            'f\'a"b\\x1"""\n',
            '3C286"""\\x1\n',
            1.5,
            [0.1],
            [0.5],
            32.0,
            workdir=str(wd),
            spw="1~2",
        )
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            compile(script, "<setjy_polcal_adv>", "exec")


class TestMixedPolParityExecuteAndServerForwardingCasaFree:
    @staticmethod
    def _make_stub_ms(tmp_path: Path, name: str = "obs.ms") -> Path:
        ms = tmp_path / name
        ms.mkdir()
        (ms / "table.info").write_text("Type = Measurement Set\n")
        return ms

    @staticmethod
    def _patch_ms_tables(spw_freqs: list[list[float]], corr_codes: list[list[int]]):
        from unittest.mock import MagicMock, patch

        import numpy as np

        from ms_modify import setjy_polcal

        spw_tb = MagicMock()
        spw_tb.__enter__.return_value = spw_tb
        spw_tb.nrows.return_value = len(spw_freqs)
        spw_tb.getcell.side_effect = lambda _col, i: np.array(spw_freqs[i], dtype=float)

        dd_tb = MagicMock()
        dd_tb.__enter__.return_value = dd_tb
        dd_tb.getcol.return_value = list(range(len(spw_freqs)))

        def fake_open(path, **_kw):
            if str(path).endswith("DATA_DESCRIPTION"):
                return dd_tb
            if str(path).endswith("SPECTRAL_WINDOW"):
                return spw_tb
            raise OSError("no obs table")

        return (
            patch.object(setjy_polcal, "open_table", side_effect=fake_open),
            patch("ms_inspect.util.selection.corr_codes_by_ddid", return_value=corr_codes),
        )

    def test_spw_empty_vs_wildcard_parity_across_mixed_all4_and_2corr_ms(self, tmp_path):
        from ms_modify import setjy_polcal

        # 1. Mixed 2-corr (SPW 0, 8.4-8.6 GHz) + 4-corr (SPWs 1,2, 1.3-1.9 GHz) MS:
        #    spw="", spw="*", and spw="0,*" all restrict to "1~2" and never omit spw=.
        ms_mix = self._make_stub_ms(tmp_path, "mixed.ms")
        p_open, p_corr = self._patch_ms_tables(
            [[8.4e9, 8.6e9], [1.3e9, 1.6e9], [1.6e9, 1.9e9]],
            [[5, 8], [5, 6, 7, 8], [5, 6, 7, 8]],
        )
        with p_open, p_corr:
            results = {}
            scripts = {}
            for sel in ("", "*", "0,*"):
                wd = tmp_path / f"wd_mix_{sel.replace('*', 'star').replace(',', '_') or 'empty'}"
                wd.mkdir()
                res = setjy_polcal.run(str(ms_mix), "3C286", str(wd), spw=sel, reffreq_ghz=None)
                results[sel] = res
                scripts[sel] = Path(res["data"]["script_path"]["value"]).read_text()

            for sel in ("", "*", "0,*"):
                res = results[sel]
                script = scripts[sel]
                assert res["data"]["spw"] == "1~2"
                assert res["data"]["band_range_ghz"] == pytest.approx([1.3, 1.9], abs=1e-3)
                assert any(
                    "MS includes non-full-Stokes SpW(s) 0" in w and "1~2" in w
                    for w in res["warnings"]
                )
                assert not any("Explicit spw=''" in w for w in res["warnings"])
                assert "allowed_spws = [1, 2]" in script
                assert "    spw='1~2'," in script
                assert "\"spw\": '1~2'" in script

            assert results[""]["data"]["spw"] == results["*"]["data"]["spw"]
            assert results[""]["data"]["band_range_ghz"] == results["*"]["data"]["band_range_ghz"]

        # 2. All-4-corr MS: spw="" and spw="*" both keep effective_spw="" and omit spw=.
        ms_full = self._make_stub_ms(tmp_path, "all4.ms")
        p_open2, p_corr2 = self._patch_ms_tables(
            [[1.0e9, 1.5e9], [1.5e9, 2.0e9]],
            [[5, 6, 7, 8], [5, 6, 7, 8]],
        )
        with p_open2, p_corr2:
            for sel in ("", "*"):
                wd = tmp_path / f"wd_all4_{'star' if sel == '*' else 'empty'}"
                wd.mkdir()
                res = setjy_polcal.run(str(ms_full), "3C286", str(wd), spw=sel, reffreq_ghz=1.5)
                script = Path(res["data"]["script_path"]["value"]).read_text()
                assert res["data"]["spw"] == ""
                assert not any("non-full-Stokes" in w for w in res["warnings"])
                manual_block = script.split("# --- Apply the full polarized manual model ---", 1)[1]
                assert "spw=" not in manual_block
                assert "\"spw\": ''" in script

        # 3. 2-corr-only MS: spw="" and spw="*" both return (None, []) / effective_spw="".
        ms_2c = self._make_stub_ms(tmp_path, "only2.ms")
        p_open3, p_corr3 = self._patch_ms_tables(
            [[1.0e9, 1.5e9], [1.5e9, 2.0e9]],
            [[5, 8], [5, 8]],
        )
        with p_open3, p_corr3:
            for sel in ("", "*", "0,*"):
                assert setjy_polcal._select_polcal_spw_ids_and_dropped(str(ms_2c), spw=sel) == (
                    None,
                    [],
                )
                wd = tmp_path / f"wd_2c_{sel.replace('*', 'star').replace(',', '_') or 'empty'}"
                wd.mkdir()
                res = setjy_polcal.run(str(ms_2c), "3C286", str(wd), spw=sel, reffreq_ghz=1.5)
                script = Path(res["data"]["script_path"]["value"]).read_text()
                assert res["data"]["spw"] == ""
                assert "allowed_spws = None" in script
                manual_block = script.split("# --- Apply the full polarized manual model ---", 1)[1]
                assert "spw=" not in manual_block

    def test_execute_true_passes_effective_spw_to_setjy_and_stage_log(self, tmp_path, monkeypatch):
        import contextlib
        import json
        import sys
        import types

        import numpy as np

        from ms_inspect.util.stage_log import STAGE_LOG_NAME
        from ms_modify import setjy_polcal

        spw_freqs = [[8.4e9, 8.6e9], [1.3e9, 1.6e9], [1.6e9, 1.9e9]]

        class _FakeMsmd:
            def spwsforfield(self, _field):
                return [0, 1, 2]

            def chanfreqs(self, sid):
                return np.linspace(spw_freqs[sid][0], spw_freqs[sid][1], 64)

        @contextlib.contextmanager
        def _fake_open_msmd(_ms):
            yield _FakeMsmd()

        monkeypatch.setattr("ms_inspect.util.casa_context.open_msmd", _fake_open_msmd)

        # Case A: Mixed 2-corr+4-corr MS with spw="" -> manual setjy & stage_log get spw="1~2".
        ms_mix = self._make_stub_ms(tmp_path, "exec_mixed.ms")
        wd_mix = tmp_path / "wd_exec_mix"
        wd_mix.mkdir()
        calls_mix: list[dict] = []

        def _fake_setjy(**kw):
            calls_mix.append(dict(kw))
            if kw.get("standard") == "Perley-Butler 2017":
                return {"0": {"0": {"fluxd": [14.5, 0.0, 0.0, 0.0]}}}
            return {}

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(setjy=_fake_setjy))
        p_open, p_corr = self._patch_ms_tables(spw_freqs, [[5, 8], [5, 6, 7, 8], [5, 6, 7, 8]])
        with p_open, p_corr:
            res = setjy_polcal.run(
                str(ms_mix), "3C286", str(wd_mix), spw="", reffreq_ghz=None, execute=True
            )

        assert res["status"] == "ok"
        assert res["data"]["executed"] is True
        assert res["data"]["spw"] == "1~2"
        probe_calls = [c for c in calls_mix if c["standard"] == "Perley-Butler 2017"]
        manual_calls = [c for c in calls_mix if c["standard"] == "manual"]
        assert probe_calls and all(not c["spw"].startswith("0:") for c in probe_calls)
        assert len(manual_calls) == 1
        assert manual_calls[0]["spw"] == "1~2"

        entries = [
            json.loads(ln) for ln in (wd_mix / STAGE_LOG_NAME).read_text().splitlines() if ln
        ]
        assert len(entries) == 1
        assert entries[0]["stage"] == "setjy_polcal"
        assert entries[0]["measurement"]["spw"] == "1~2"
        assert entries[0]["measurement"]["field"] == "3C286"

        # Case B: All-4-corr MS with spw="" -> manual setjy omits spw and stage_log records "".
        ms_all4 = self._make_stub_ms(tmp_path, "exec_all4.ms")
        wd_all4 = tmp_path / "wd_exec_all4"
        wd_all4.mkdir()
        calls_all4: list[dict] = []

        def _fake_setjy_all4(**kw):
            calls_all4.append(dict(kw))
            if kw.get("standard") == "Perley-Butler 2017":
                return {"0": {"0": {"fluxd": [14.5, 0.0, 0.0, 0.0]}}}
            return {}

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(setjy=_fake_setjy_all4))
        p_open4, p_corr4 = self._patch_ms_tables(
            [[1.3e9, 1.6e9], [1.6e9, 1.9e9]],
            [[5, 6, 7, 8], [5, 6, 7, 8]],
        )

        class _FakeMsmdAll4:
            def spwsforfield(self, _field):
                return [0, 1]

            def chanfreqs(self, sid):
                return np.linspace(1.3e9 + 0.3e9 * sid, 1.6e9 + 0.3e9 * sid, 64)

        @contextlib.contextmanager
        def _fake_open_msmd_all4(_ms):
            yield _FakeMsmdAll4()

        monkeypatch.setattr("ms_inspect.util.casa_context.open_msmd", _fake_open_msmd_all4)
        with p_open4, p_corr4:
            res4 = setjy_polcal.run(
                str(ms_all4), "3C286", str(wd_all4), spw="", reffreq_ghz=1.6, execute=True
            )

        assert res4["data"]["spw"] == ""
        manual_all4 = [c for c in calls_all4 if c["standard"] == "manual"]
        assert len(manual_all4) == 1
        assert "spw" not in manual_all4[0]
        entries4 = [
            json.loads(ln) for ln in (wd_all4 / STAGE_LOG_NAME).read_text().splitlines() if ln
        ]
        assert entries4[0]["measurement"]["spw"] == ""

    def test_server_ms_setjy_polcal_forwards_spw(self, tmp_path, monkeypatch):
        import asyncio

        from ms_modify import server, setjy_polcal

        captured: dict = {}

        async def _fake_run_tool(fn, *args, **kwargs):
            captured["fn"] = fn
            captured["args"] = args
            captured["kwargs"] = kwargs
            return {"tool": "ms_setjy_polcal", "status": "ok", "data": {"spw": kwargs.get("spw")}}

        monkeypatch.setattr(server, "_run_tool", _fake_run_tool)
        params = server.SetjyPolcalInput(
            ms_path=str(tmp_path / "obs.ms"),
            field="3C286",
            workdir=str(tmp_path),
            spw="1~2",
        )
        asyncio.run(server.ms_setjy_polcal(params))
        assert captured["fn"] is setjy_polcal.run
        assert captured["kwargs"]["spw"] == "1~2"

    @pytest.mark.parametrize(
        ("field_spws", "allowed_spws"),
        [
            ([], None),
            ([0], [1, 2]),
            ([0, 1], []),
        ],
    )
    def test_build_script_empty_selections_raises_runtime_error_before_fit(
        self, tmp_path, monkeypatch, field_spws, allowed_spws
    ):
        import sys
        import types

        import numpy as np

        from ms_modify import setjy_polcal

        script = setjy_polcal._build_script(
            ms_str=str(tmp_path / "obs.ms"),
            field="3C286",
            calibrator="3C286",
            reffreq_ghz=1.5,
            polindex=[0.1, 0.0],
            polangle=[0.5, 0.0],
            min_chunk_mhz=32.0,
            workdir=str(tmp_path),
            spw="1~2",
            allowed_spws=allowed_spws,
        )

        class _FakeMsmd:
            def open(self, _p):
                pass

            def spwsforfield(self, _f):
                return list(field_spws)

            def chanfreqs(self, _s):
                return np.linspace(1.4e9, 1.5e9, 16)

            def close(self):
                pass

        setjy_called = False

        def _never_setjy(**_kw):
            nonlocal setjy_called
            setjy_called = True
            return {}

        monkeypatch.setitem(sys.modules, "casatools", types.SimpleNamespace(msmetadata=_FakeMsmd))
        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(setjy=_never_setjy))

        with pytest.raises(RuntimeError, match="no spectral window chunks"):
            exec(compile(script, "<setjy_polcal_empty>", "exec"), {})
        assert not setjy_called
