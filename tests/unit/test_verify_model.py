"""Unit tests for ms_verify_model classification + metrics (no CASA required)."""

from __future__ import annotations

import numpy as np

from ms_inspect.tools.verify_model import _indices, _model_metrics, classify

# Default thresholds mirroring the tool defaults.
_KW = dict(
    default_amp_tol=1e-5,
    default_phase_rms_deg=1e-3,
    default_amp_std_tol=1e-5,
    plausible_min_jy=0.1,
    plausible_max_jy=100.0,
    crosshand_ratio_thresh=0.001,
)


class TestClassify:
    def test_pinned_default_flagged(self):
        # amp ~1.0 with flat phase = untouched MODEL=1 Jy default
        status, ratio, reasons = classify(1.0, 0.0, 0.0, False, **_KW)
        assert status == "SUSPECT"
        assert any("default" in r for r in reasons)

    def test_real_one_jy_source_not_flagged(self):
        # A genuine ~1 Jy source has phase structure -> not pinned
        status, _, reasons = classify(1.0, 12.0, 0.0, False, **_KW)
        assert status == "COMPLETE"
        assert reasons == []

    def test_out_of_band_amp_flagged(self):
        status, _, reasons = classify(1e-4, 20.0, 0.0, False, **_KW)
        assert status == "SUSPECT"
        assert any("plausible band" in r for r in reasons)

    def test_polcal_with_polarization_ok(self):
        # cross/parallel ratio 0.06 > 0.001 -> polarization present
        status, ratio, reasons = classify(7.0, 15.0, 0.42, True, **_KW)
        assert status == "COMPLETE"
        assert ratio == round(0.42 / 7.0, 6)

    def test_polcal_missing_polarization_flagged(self):
        # Stokes-I model / clobbered: zero cross-hands on a pol-cal field
        status, ratio, reasons = classify(7.0, 15.0, 0.0, True, **_KW)
        assert status == "SUSPECT"
        assert any("no polarization" in r for r in reasons)
        assert ratio == 0.0

    def test_nonpolcal_zero_crosshand_not_flagged(self):
        # A Stokes-I flux/phase cal legitimately has zero cross-hands
        status, _, reasons = classify(7.0, 15.0, 0.0, False, **_KW)
        assert status == "COMPLETE"

    def test_polcal_no_crosshand_correlations_flagged(self):
        # MS without cross-hand correlations (cross_amp None) on a pol cal
        status, ratio, reasons = classify(7.0, 15.0, None, True, **_KW)
        assert status == "SUSPECT"
        assert ratio is None
        assert any("no cross-hand" in r for r in reasons)


class TestIndices:
    def test_parallel_and_cross_split(self):
        # RR,RL,LR,LL = 5,6,7,8
        codes = [5, 6, 7, 8]
        assert _indices(codes, {5, 8, 9, 12}) == [0, 3]
        assert _indices(codes, {6, 7, 10, 11}) == [1, 2]


class TestModelMetrics:
    def test_polarized_model_metrics(self):
        # [corr, chan, row]; corr order RR,RL,LR,LL
        n_chan, n_row = 2, 4
        data = np.zeros((4, n_chan, n_row), dtype=complex)
        data[0] = 5.0  # RR
        data[3] = 5.0  # LL
        data[1] = 0.5  # RL (Q/U)
        data[2] = 0.5  # LR
        flag = np.zeros((4, n_chan, n_row), dtype=bool)
        m = _model_metrics(data, flag, par_idx=[0, 3], cross_idx=[1, 2])
        assert m["par_amp"] == 5.0
        assert m["cross_amp"] == 0.5
        assert m["par_phase_rms"] == 0.0

    def test_stokes_i_only_zero_crosshands(self):
        data = np.zeros((4, 1, 3), dtype=complex)
        data[0] = 2.0
        data[3] = 2.0
        flag = np.zeros((4, 1, 3), dtype=bool)
        m = _model_metrics(data, flag, par_idx=[0, 3], cross_idx=[1, 2])
        assert m["par_amp"] == 2.0
        assert m["cross_amp"] == 0.0

    def test_all_flagged_returns_none(self):
        data = np.ones((4, 1, 2), dtype=complex)
        flag = np.ones((4, 1, 2), dtype=bool)
        m = _model_metrics(data, flag, par_idx=[0, 3], cross_idx=[1, 2])
        assert m["n_par"] == 0
        assert m["par_amp"] is None


def test_correlations_follow_ddid_polarization_row(real_ms_raw_copy):
    """POLARIZATION row 0 is not the row the data uses: the DDIDs point at row 1
    (RR LL); row 0 holds cross-hands only. Reading row 0 would take RR/LL as
    cross-hands."""
    from casatools import table

    from ms_inspect.tools.verify_model import run

    tb = table()
    tb.open(real_ms_raw_copy + "/POLARIZATION", nomodify=False)
    tb.copyrows(real_ms_raw_copy + "/POLARIZATION", startrowin=0, nrow=1)
    tb.putcell("CORR_TYPE", 0, np.array([6, 7], dtype=np.int32))  # RL LR
    tb.close()
    tb.open(real_ms_raw_copy + "/DATA_DESCRIPTION", nomodify=False)
    tb.putcol("POLARIZATION_ID", np.ones(tb.nrows(), dtype=np.int32))
    tb.close()

    out = run(real_ms_raw_copy, field="3C147")
    assert out["status"] == "ok", out
    entry = out["data"]["per_field"][0]
    assert entry["cross_amp"]["flag"] == "UNAVAILABLE"
    assert entry["par_amp"]["value"] > 0


class TestPartialBandPolClobber:
    """CR-6: Zero cross-hand samples retained (not stripped) + per-SpW partial clobber check."""

    def test_15_of_16_spws_zeroed_not_masked_by_one_polarized_spw(self, tmp_path):
        from unittest.mock import MagicMock, patch

        from ms_inspect.tools import verify_model

        ms_dir = tmp_path / "pol16.ms"
        ms_dir.mkdir()
        (ms_dir / "table.info").write_text("Type = Measurement Set\n")
        (ms_dir / "DATA_DESCRIPTION").mkdir()

        # 16 DDIDs/SpWs; RR,RL,LR,LL = [5,6,7,8] on each DDID.
        # SpW 0 has RL=LR=0.5 Jy; SpWs 1..15 were clobbered to RL=LR=0.0!
        def make_dd_sub(dd):
            sub = MagicMock()
            sub.nrows.return_value = 4
            data = np.zeros((4, 2, 4), dtype=complex)
            data[0] = 5.0 * np.exp(1j * 0.3)
            data[3] = 5.0 * np.exp(-1j * 0.3)
            if dd == 0:
                data[1] = 0.5
                data[2] = 0.5
            flag = np.zeros((4, 2, 4), dtype=bool)
            sub.getcol.side_effect = lambda col, **kw: data if col == "MODEL_DATA" else flag
            return sub

        field_sub = MagicMock()
        field_sub.nrows.return_value = 64
        field_sub.getcol.return_value = np.repeat(np.arange(16), 4)

        main_tb = MagicMock()
        main_tb.__enter__.return_value = main_tb
        main_tb.colnames.return_value = ["DATA", "MODEL_DATA", "FLAG"]

        def query_fn(expr):
            if "DATA_DESC_ID ==" in expr:
                dd = int(expr.split("DATA_DESC_ID ==")[1].strip())
                return make_dd_sub(dd)
            return field_sub

        main_tb.query.side_effect = query_fn

        field_tb = MagicMock()
        field_tb.__enter__.return_value = field_tb
        field_tb.getcol.return_value = ["3C286"]

        dd_tb = MagicMock()
        dd_tb.__enter__.return_value = dd_tb
        dd_tb.getcol.return_value = list(range(16))

        def fake_open(path, **kw):
            p = str(path)
            if p.endswith("FIELD"):
                return field_tb
            if p.endswith("DATA_DESCRIPTION"):
                return dd_tb
            return main_tb

        with (
            patch.object(verify_model, "open_table", side_effect=fake_open),
            patch.object(verify_model, "corr_codes_by_ddid", return_value=[[5, 6, 7, 8]] * 16),
        ):
            res = verify_model.run(str(ms_dir), field="3C286", polcal_fields="3C286")

        pf = res["data"]["per_field"][0]
        # Because 15/16 SpWs have RL=LR=0, median cross_amp is 0.0 (NOT 0.5!) and status is SUSPECT!
        assert pf["cross_amp"]["value"] == 0.0
        assert pf["status"]["flag"] == "SUSPECT"
        assert pf["unpolarized_spws"]["value"] == list(range(1, 16))
        assert res["completeness_summary"] == "SUSPECT"

    def test_1_of_16_spws_zeroed_flagged_suspect_on_polcal(self, tmp_path):
        from unittest.mock import MagicMock, patch

        from ms_inspect.tools import verify_model

        ms_dir = tmp_path / "pol_partial.ms"
        ms_dir.mkdir()
        (ms_dir / "table.info").write_text("Type = Measurement Set\n")
        (ms_dir / "DATA_DESCRIPTION").mkdir()

        # SpWs 0..14 polarized (RL=LR=0.5 Jy), SpW 15 clobbered to RL=LR=0.0!
        def make_dd_sub(dd):
            sub = MagicMock()
            sub.nrows.return_value = 4
            data = np.zeros((4, 2, 4), dtype=complex)
            data[0] = 5.0 * np.exp(1j * 0.3)
            data[3] = 5.0 * np.exp(-1j * 0.3)
            if dd != 15:
                data[1] = 0.5
                data[2] = 0.5
            flag = np.zeros((4, 2, 4), dtype=bool)
            sub.getcol.side_effect = lambda col, **kw: data if col == "MODEL_DATA" else flag
            return sub

        field_sub = MagicMock()
        field_sub.nrows.return_value = 64
        field_sub.getcol.return_value = np.repeat(np.arange(16), 4)

        main_tb = MagicMock()
        main_tb.__enter__.return_value = main_tb
        main_tb.colnames.return_value = ["DATA", "MODEL_DATA", "FLAG"]
        main_tb.query.side_effect = lambda expr: (
            make_dd_sub(int(expr.split("DATA_DESC_ID ==")[1].strip()))
            if "DATA_DESC_ID ==" in expr
            else field_sub
        )

        field_tb = MagicMock()
        field_tb.__enter__.return_value = field_tb
        field_tb.getcol.return_value = ["3C286"]

        dd_tb = MagicMock()
        dd_tb.__enter__.return_value = dd_tb
        dd_tb.getcol.return_value = list(range(16))

        def fake_open(path, **kw):
            p = str(path)
            if p.endswith("FIELD"):
                return field_tb
            if p.endswith("DATA_DESCRIPTION"):
                return dd_tb
            return main_tb

        with (
            patch.object(verify_model, "open_table", side_effect=fake_open),
            patch.object(verify_model, "corr_codes_by_ddid", return_value=[[5, 6, 7, 8]] * 16),
        ):
            res_pol = verify_model.run(str(ms_dir), field="3C286", polcal_fields="3C286")
            res_all = verify_model.run(str(ms_dir), field="3C286", polcal_fields="")

        pf_pol = res_pol["data"]["per_field"][0]
        assert pf_pol["cross_amp"]["value"] == 0.5
        assert pf_pol["unpolarized_spws"]["value"] == [15]
        assert pf_pol["status"]["flag"] == "SUSPECT"
        assert "partial-band" in pf_pol["status"]["note"]
        assert any("SpW(s) [15]" in w for w in res_pol["warnings"])

        # Non-polcal field is NOT flagged SUSPECT for cross-hands
        assert res_all["data"]["per_field"][0]["status"]["flag"] == "COMPLETE"

        # And when all 16 SpWs are polarized on polcal_fields, status is COMPLETE
        status_ok, _, reasons_ok = classify(
            5.0, 17.0, 0.5, True, unpolarized_spws=[], n_spws_checked=16, **_KW
        )
        assert status_ok == "COMPLETE" and reasons_ok == []

    def test_mixed_2corr_setup_and_4corr_polcal_ddids_counts_only_crosshand_ddids(self, tmp_path):
        """DDID 0 is 2-corr [RR,LL] setup SPW; DDID 1 is 4-corr [RR,RL,LR,LL] polarized SPW.
        n_spws_checked must count only DDID 1 (not falsely flag DDID 0 as unpolarized)."""
        from unittest.mock import MagicMock, patch

        from ms_inspect.tools import verify_model

        ms_dir = tmp_path / "mixed_pol_model.ms"
        ms_dir.mkdir()
        (ms_dir / "table.info").write_text("Type = Measurement Set\n")
        (ms_dir / "DATA_DESCRIPTION").mkdir()

        def make_dd_sub(dd):
            sub = MagicMock()
            sub.nrows.return_value = 4
            if dd == 0:
                data = np.full((2, 2, 4), 5.0 * np.exp(1j * 0.3), dtype=complex)
                flag = np.zeros((2, 2, 4), dtype=bool)
            else:
                data = np.zeros((4, 2, 4), dtype=complex)
                data[0] = 5.0 * np.exp(1j * 0.3)
                data[3] = 5.0 * np.exp(-1j * 0.3)
                data[1] = 0.5
                data[2] = 0.5
                flag = np.zeros((4, 2, 4), dtype=bool)
            sub.getcol.side_effect = lambda col, **kw: data if col == "MODEL_DATA" else flag
            return sub

        field_sub = MagicMock()
        field_sub.nrows.return_value = 8
        field_sub.getcol.return_value = np.array([0, 0, 0, 0, 1, 1, 1, 1])

        main_tb = MagicMock()
        main_tb.__enter__.return_value = main_tb
        main_tb.colnames.return_value = ["DATA", "MODEL_DATA", "FLAG"]
        main_tb.query.side_effect = lambda expr: (
            make_dd_sub(int(expr.split("DATA_DESC_ID ==")[1].strip()))
            if "DATA_DESC_ID ==" in expr
            else field_sub
        )

        field_tb = MagicMock()
        field_tb.__enter__.return_value = field_tb
        field_tb.getcol.return_value = ["3C286"]

        dd_tb = MagicMock()
        dd_tb.__enter__.return_value = dd_tb
        dd_tb.getcol.return_value = [0, 1]

        def fake_open(path, **kw):
            p = str(path)
            if p.endswith("FIELD"):
                return field_tb
            if p.endswith("DATA_DESCRIPTION"):
                return dd_tb
            return main_tb

        with (
            patch.object(verify_model, "open_table", side_effect=fake_open),
            patch.object(
                verify_model,
                "corr_codes_by_ddid",
                return_value=[[5, 8], [5, 6, 7, 8]],
            ),
        ):
            res = verify_model.run(str(ms_dir), field="3C286", polcal_fields="3C286")

        pf = res["data"]["per_field"][0]
        assert pf["status"]["flag"] == "COMPLETE"
        assert pf["cross_amp"]["value"] == 0.5
        assert pf["unpolarized_spws"]["value"] == []
        assert pf["n_spws_checked"]["value"] == 1


class TestDefaultModelPrecision:
    """Tight detection of unwritten CASA MODEL_DATA=1+0j without 1-Jy calibrator false positives."""

    def test_casa_float32_unwritten_default_flagged(self):
        data = np.zeros((4, 64, 16), dtype=np.complex64)
        data[0] = np.complex64(1.0 + 0.0j)
        data[3] = np.complex64(1.0 + 0.0j)
        flag = np.zeros((4, 64, 16), dtype=bool)
        m = _model_metrics(data, flag, par_idx=[0, 3], cross_idx=[1, 2])
        assert m["par_amp"] == 1.0
        assert m["par_amp_std"] == 0.0
        assert m["par_phase_rms"] == 0.0
        assert m["cross_amp"] == 0.0
        status, _, reasons = classify(
            m["par_amp"],
            m["par_phase_rms"],
            m["cross_amp"],
            False,
            par_amp_std=m["par_amp_std"],
            **_KW,
        )
        assert status == "SUSPECT"
        assert any("pinned at MODEL=1 Jy default" in r for r in reasons)

    def test_slightly_perturbed_float32_unity_still_flagged(self):
        data = np.full((2, 8, 4), np.complex64(1.0 + 1e-6j), dtype=np.complex64)
        flag = np.zeros((2, 8, 4), dtype=bool)
        m = _model_metrics(data, flag, par_idx=[0, 1], cross_idx=[])
        status, _, reasons = classify(
            m["par_amp"],
            m["par_phase_rms"],
            m["cross_amp"],
            False,
            par_amp_std=m["par_amp_std"],
            **_KW,
        )
        assert status == "SUSPECT"
        assert any("pinned at MODEL=1 Jy default" in r for r in reasons)

    def test_3c48_ka_band_1jy_with_spectral_slope_not_flagged(self):
        # 3C48 near 37 GHz: ~1.00 Jy median, flat 0-deg point-source phase,
        # steep spectral index ~ -1.2 across a 128 MHz (64-channel) SPW.
        freqs_ghz = np.linspace(36.936, 37.064, 64)
        flux = 1.0 * (freqs_ghz / 37.0) ** (-1.2)
        data = np.zeros((4, 64, 8), dtype=np.complex64)
        data[0] = flux[:, None]
        data[3] = flux[:, None]
        flag = np.zeros((4, 64, 8), dtype=bool)
        m = _model_metrics(data, flag, par_idx=[0, 3], cross_idx=[1, 2])
        assert abs(m["par_amp"] - 1.0) < 1e-3
        assert m["par_phase_rms"] == 0.0
        assert m["par_amp_std"] > 1e-4
        status, _, reasons = classify(
            m["par_amp"],
            m["par_phase_rms"],
            m["cross_amp"],
            False,
            par_amp_std=m["par_amp_std"],
            **_KW,
        )
        assert status == "COMPLETE"
        assert reasons == []

    def test_3c138_ka_band_0p96jy_single_channel_not_flagged(self):
        # 3C138 near 37 GHz (~0.96 Jy), even single-channel with zero phase & spread.
        data = np.full((2, 1, 8), np.complex64(0.96 + 0.0j), dtype=np.complex64)
        flag = np.zeros((2, 1, 8), dtype=bool)
        m = _model_metrics(data, flag, par_idx=[0, 1], cross_idx=[])
        status, _, reasons = classify(
            m["par_amp"],
            m["par_phase_rms"],
            m["cross_amp"],
            False,
            par_amp_std=m["par_amp_std"],
            **_KW,
        )
        assert status == "COMPLETE"
        assert reasons == []

    def test_single_channel_near_unity_point_sources_not_flagged(self):
        for jy in (0.9995, 1.0005):
            status, _, reasons = classify(jy, 0.0, 0.0, False, par_amp_std=0.0, **_KW)
            assert status == "COMPLETE"
            assert reasons == []

    def test_polarized_single_channel_1jy_calibrator_not_flagged_as_default(self):
        # Written polarized model at exact 1.000000 Jy has non-zero cross-hands;
        # CASA's unwritten default always has RL=LR=0+0j.
        status, ratio, reasons = classify(1.0, 0.0, 0.08, True, par_amp_std=0.0, **_KW)
        assert status == "COMPLETE"
        assert ratio == 0.08
        assert reasons == []

    def test_classify_backward_compat_without_par_amp_std(self):
        kw_legacy = {k: v for k, v in _KW.items() if k != "default_amp_std_tol"}
        status, _, reasons = classify(1.0, 0.0, 0.0, False, **kw_legacy)
        assert status == "SUSPECT"
        assert any("pinned at MODEL=1 Jy default" in r for r in reasons)

    def test_non_finite_and_extreme_complex64_no_runtime_warning(self):
        import warnings

        data = np.zeros((4, 2, 4), dtype=np.complex64)
        data[0, 0, 0] = np.complex64(np.nan + 0j)
        data[0, 0, 1] = np.complex64(np.inf + 0j)
        data[0, 0, 2] = np.complex64(1e38 + 1e38j)
        data[0, 0, 3] = np.complex64(5.0 + 0j)
        data[3] = np.complex64(5.0 + 0j)
        data[1, 0, 0] = np.complex64(np.nan + 0j)
        flag = np.zeros((4, 2, 4), dtype=bool)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", RuntimeWarning)
            m = _model_metrics(data, flag, par_idx=[0, 3], cross_idx=[1, 2])
        assert not caught
        assert np.isfinite(m["par_amp"])
        assert np.isfinite(m["par_amp_std"])
        assert np.isfinite(m["par_phase_rms"])
        assert np.isfinite(m["cross_amp"])

        status, _, reasons = classify(float("nan"), 0.0, 0.0, False, par_amp_std=0.0, **_KW)
        assert status == "SUSPECT"
        assert any("plausible band" in r for r in reasons)
        assert not any("default" in r for r in reasons)

    def test_run_surfaces_par_amp_std_and_uniform_all_flagged_schema(self, tmp_path):
        from unittest.mock import MagicMock, patch

        from ms_inspect.tools import verify_model

        ms_dir = tmp_path / "model_check.ms"
        ms_dir.mkdir()
        (ms_dir / "table.info").write_text("Type = Measurement Set\n")
        (ms_dir / "DATA_DESCRIPTION").mkdir()

        freqs = np.linspace(36.936, 37.064, 16)
        flux_3c48 = 1.0 * (freqs / 37.0) ** (-1.2)

        def make_dd_sub(fid):
            sub = MagicMock()
            sub.nrows.return_value = 4
            data = np.zeros((4, 16, 4), dtype=np.complex64)
            flag = np.zeros((4, 16, 4), dtype=bool)
            if fid == 0:  # unwritten 1+0j default
                data[0] = 1.0 + 0.0j
                data[3] = 1.0 + 0.0j
            elif fid == 1:  # 3C48 ~1.0 Jy with spectral slope
                data[0] = flux_3c48[:, None]
                data[3] = flux_3c48[:, None]
            else:  # all flagged
                data[0] = 1.0 + 0.0j
                data[3] = 1.0 + 0.0j
                flag[:] = True
            sub.getcol.side_effect = lambda col, **kw: data if col == "MODEL_DATA" else flag
            return sub

        field_sub = MagicMock()
        field_sub.nrows.return_value = 4
        field_sub.getcol.return_value = np.zeros(4, dtype=int)

        main_tb = MagicMock()
        main_tb.__enter__.return_value = main_tb
        main_tb.colnames.return_value = ["DATA", "MODEL_DATA", "FLAG"]

        def query_fn(expr):
            if "DATA_DESC_ID ==" in expr:
                fid = int(expr.split("FIELD_ID ==")[1].split("&&")[0].strip())
                return make_dd_sub(fid)
            return field_sub

        main_tb.query.side_effect = query_fn

        field_tb = MagicMock()
        field_tb.__enter__.return_value = field_tb
        field_tb.getcol.return_value = ["UNWRITTEN", "3C48", "ALLFLAG"]

        dd_tb = MagicMock()
        dd_tb.__enter__.return_value = dd_tb
        dd_tb.getcol.return_value = [0]

        def fake_open(path, **kw):
            p = str(path)
            if p.endswith("FIELD"):
                return field_tb
            if p.endswith("DATA_DESCRIPTION"):
                return dd_tb
            return main_tb

        with (
            patch.object(verify_model, "open_table", side_effect=fake_open),
            patch.object(verify_model, "corr_codes_by_ddid", return_value=[[5, 6, 7, 8]]),
        ):
            res = verify_model.run(str(ms_dir))

        thresholds = res["data"]["thresholds"]
        assert thresholds["default_amp_tol"] == 1e-5
        assert thresholds["default_phase_rms_deg"] == 1e-3
        assert thresholds["default_amp_std_tol"] == 1e-5

        by_name = {entry["field_name"]: entry for entry in res["data"]["per_field"]}
        assert by_name["UNWRITTEN"]["status"]["flag"] == "SUSPECT"
        assert "pinned at MODEL=1 Jy default" in by_name["UNWRITTEN"]["status"]["note"]
        assert by_name["UNWRITTEN"]["par_amp_std"]["value"] == 0.0

        assert by_name["3C48"]["status"]["flag"] == "COMPLETE"
        assert by_name["3C48"]["par_amp_std"]["value"] > 1e-5

        assert by_name["ALLFLAG"]["status"]["flag"] == "UNAVAILABLE"
        assert by_name["ALLFLAG"]["par_amp_std"]["flag"] == "UNAVAILABLE"
        assert set(by_name["ALLFLAG"].keys()) == set(by_name["3C48"].keys())


class TestVerifyModelServerSync:
    """Verify VerifyModelInput defaults and forwarding through ms_verify_model."""

    def test_verify_model_input_defaults_and_validation(self):
        import pytest
        from pydantic import ValidationError

        from ms_inspect.server import VerifyModelInput
        from ms_inspect.tools import verify_model

        inp = VerifyModelInput(ms_path="/data/test.ms")
        assert inp.spw == ""
        assert inp.default_amp_tol == 1e-5 == verify_model._DEFAULT_AMP_TOL
        assert inp.default_phase_rms_deg == 1e-3 == verify_model._DEFAULT_PHASE_RMS_DEG
        assert inp.default_amp_std_tol == 1e-5 == verify_model._DEFAULT_AMP_STD_TOL

        with pytest.raises(ValidationError):
            VerifyModelInput(ms_path="/data/test.ms", default_amp_std_tol=-1e-6)

    def test_ms_verify_model_forwards_defaults_and_override(self):
        import asyncio
        import inspect
        from unittest.mock import patch

        from ms_inspect import server as inspect_srv
        from ms_inspect.tools import verify_model

        captured: list[tuple[object, tuple, dict]] = []

        async def fake_run_tool(tool_fn, *args, **kwargs):
            captured.append((tool_fn, args, kwargs))
            return {"status": "ok"}

        with patch.object(inspect_srv, "_run_tool", side_effect=fake_run_tool):
            asyncio.run(
                inspect_srv.ms_verify_model(inspect_srv.VerifyModelInput(ms_path="/data/test.ms"))
            )
            asyncio.run(
                inspect_srv.ms_verify_model(
                    inspect_srv.VerifyModelInput(
                        ms_path="/data/test.ms",
                        spw="2~5",
                        default_amp_tol=2e-5,
                        default_phase_rms_deg=5e-3,
                        default_amp_std_tol=3e-5,
                    )
                )
            )

        sig = inspect.signature(verify_model.run)
        assert len(captured) == 2

        fn0, args0, kwargs0 = captured[0]
        assert fn0 is verify_model.run
        bound0 = sig.bind(*args0, **kwargs0)
        assert bound0.arguments["default_amp_tol"] == 1e-5
        assert bound0.arguments["default_phase_rms_deg"] == 1e-3
        assert bound0.arguments["default_amp_std_tol"] == 1e-5
        assert bound0.arguments["spw"] == ""

        fn1, args1, kwargs1 = captured[1]
        assert fn1 is verify_model.run
        bound1 = sig.bind(*args1, **kwargs1)
        assert bound1.arguments["default_amp_tol"] == 2e-5
        assert bound1.arguments["default_phase_rms_deg"] == 5e-3
        assert bound1.arguments["default_amp_std_tol"] == 3e-5
        assert bound1.arguments["spw"] == "2~5"


class TestVerifyModelSpwFilter:
    """Whole-SPW filtering via DATA_DESCRIPTION -> SPECTRAL_WINDOW_ID."""

    def _run_multi_spw(
        self,
        tmp_path,
        *,
        dd_to_spw: list[int],
        n_spw: int,
        corr_codes: list[list[int]],
        per_dd_data: dict[int, np.ndarray],
        field_names: list[str] | None = None,
        field_dds: dict[int, list[int]] | None = None,
        field: str = "",
        polcal_fields: str = "",
        spw: str = "",
    ):
        import re
        from unittest.mock import MagicMock, patch

        from ms_inspect.tools import verify_model

        ms_dir = tmp_path / "vm_spw.ms"
        ms_dir.mkdir(exist_ok=True)
        (ms_dir / "table.info").write_text("Type = Measurement Set\n")

        fnames = field_names or ["3C286"]
        f_dds = field_dds if field_dds is not None else {0: list(per_dd_data.keys())}

        def _query(expr: str):
            m_fid = re.search(r"FIELD_ID == (\d+)", expr)
            assert m_fid is not None, f"Unexpected TaQL: {expr}"
            fid = int(m_fid.group(1))

            m_dd = re.search(r"DATA_DESC_ID == (\d+)", expr)
            if m_dd is not None:
                dd = int(m_dd.group(1))
                data = per_dd_data[dd]
                flag = np.zeros_like(data, dtype=bool)
                sub = MagicMock()
                sub.nrows.return_value = data.shape[2]
                sub.getcol.side_effect = lambda col, **kw: data if col == "MODEL_DATA" else flag
                return sub

            m_in = re.search(r"DATA_DESC_ID IN \[([^\]]*)\]", expr)
            allowed = (
                {int(x.strip()) for x in m_in.group(1).split(",") if x.strip()}
                if m_in is not None
                else None
            )
            dds_here = [dd for dd in f_dds.get(fid, []) if allowed is None or dd in allowed]
            sub = MagicMock()
            sub.nrows.return_value = len(dds_here) * 4
            sub.getcol.return_value = np.repeat(np.array(dds_here, dtype=np.int32), 4)
            return sub

        main_tb = MagicMock()
        main_tb.__enter__.return_value = main_tb
        main_tb.colnames.return_value = ["DATA", "MODEL_DATA", "FLAG"]
        main_tb.query.side_effect = _query

        field_tb = MagicMock()
        field_tb.__enter__.return_value = field_tb
        field_tb.getcol.return_value = list(fnames)

        dd_tb = MagicMock()
        dd_tb.__enter__.return_value = dd_tb
        dd_tb.nrows.return_value = len(dd_to_spw)
        dd_tb.getcol.return_value = list(dd_to_spw)

        spw_tb = MagicMock()
        spw_tb.__enter__.return_value = spw_tb
        spw_tb.nrows.return_value = n_spw

        def fake_open(path, **kw):
            p = str(path)
            if p.endswith("/FIELD"):
                return field_tb
            if p.endswith("/DATA_DESCRIPTION"):
                return dd_tb
            if p.endswith("/SPECTRAL_WINDOW"):
                return spw_tb
            return main_tb

        with (
            patch.object(verify_model, "open_table", side_effect=fake_open),
            patch.object(verify_model, "corr_codes_by_ddid", return_value=corr_codes),
        ):
            return verify_model.run(str(ms_dir), field=field, polcal_fields=polcal_fields, spw=spw)

    def test_spw_filters_non_identity_ddids_before_pooling_and_pol_check(self, tmp_path):
        # DDID 0 -> SPW 0 (unwritten 1+0j default, RL=LR=0);
        # DDID 1 -> SPW 5 (polarized 5 Jy, RL=LR=0.5);
        # DDID 2 -> SPW 6 (polarized 5 Jy, RL=LR=0.5).
        d_unwritten = np.zeros((4, 2, 4), dtype=complex)
        d_unwritten[0] = 1.0 + 0.0j
        d_unwritten[3] = 1.0 + 0.0j

        d_pol = np.zeros((4, 2, 4), dtype=complex)
        d_pol[0] = 5.0 * np.exp(1j * 0.3)
        d_pol[3] = 5.0 * np.exp(-1j * 0.3)
        d_pol[1] = 0.5
        d_pol[2] = 0.5

        common = dict(
            dd_to_spw=[0, 5, 6],
            n_spw=8,
            corr_codes=[[5, 6, 7, 8]] * 3,
            per_dd_data={0: d_unwritten, 1: d_pol, 2: d_pol},
            field="3C286",
            polcal_fields="3C286",
        )

        # Unfiltered catches SPW 0 as unpolarized SUSPECT.
        res_all = self._run_multi_spw(tmp_path, spw="", **common)
        assert res_all["data"]["spw"] == ""
        assert res_all["data"]["per_field"][0]["status"]["flag"] == "SUSPECT"
        assert res_all["data"]["per_field"][0]["unpolarized_spws"]["value"] == [0]

        # Scoped to SPWs 5~6 passes COMPLETE with n_spws_checked=2 and unpolarized_spws=[].
        res_sub = self._run_multi_spw(tmp_path, spw=" 5~6 ", **common)
        assert res_sub["data"]["spw"] == "5~6"
        pf = res_sub["data"]["per_field"][0]
        assert pf["status"]["flag"] == "COMPLETE"
        assert pf["par_amp"]["value"] == 5.0
        assert pf["cross_amp"]["value"] == 0.5
        assert pf["n_spws_checked"]["value"] == 2
        assert pf["unpolarized_spws"]["value"] == []
        assert any("spw='5~6'" in c for c in res_sub["provenance"]["casa_calls"])

        # Wildcard '0,*' behaves as unfiltered all-SPWs.
        res_wc = self._run_multi_spw(tmp_path, spw="0,*", **common)
        assert res_wc["data"]["spw"] == "0,*"
        assert res_wc["data"]["per_field"][0]["unpolarized_spws"]["value"] == [0]

    def test_rejects_colon_oob_unmatched_ddids_and_handles_empty_field_spw_rows(self, tmp_path):
        import pytest

        from ms_inspect.exceptions import ComputationError

        d_pol = np.zeros((4, 2, 4), dtype=complex)
        d_pol[0] = 5.0 * np.exp(1j * 0.2)
        d_pol[3] = 5.0 * np.exp(-1j * 0.2)
        d_pol[1] = 0.5
        d_pol[2] = 0.5

        base = dict(
            dd_to_spw=[0, 5],
            n_spw=8,
            corr_codes=[[5, 6, 7, 8]] * 2,
            per_dd_data={0: d_pol, 1: d_pol},
        )

        # Rejects ':chan' with whole-SpW suggestion, even when field matches nothing.
        with pytest.raises(ComputationError, match="spw='5'"):
            self._run_multi_spw(tmp_path, field="TYPO", spw="5:2~10", **base)
        with pytest.raises(ComputationError, match="out of range"):
            self._run_multi_spw(tmp_path, field="TYPO", spw="99,*", **base)

        # SPW 7 exists in SPECTRAL_WINDOW (n_spw=8) but has no DATA_DESCRIPTION row.
        with pytest.raises(ComputationError, match="matched no DATA_DESCRIPTION rows"):
            self._run_multi_spw(tmp_path, field="3C286", spw="7", **base)

        # Field has rows in SPW 0 only, user selects SPW 5 -> UNAVAILABLE + warning (never COMPLETE).
        res_empty = self._run_multi_spw(
            tmp_path,
            field_names=["3C286"],
            field_dds={0: [0]},
            field="3C286",
            spw="5",
            **base,
        )
        assert res_empty["data"]["per_field"] == []
        assert res_empty["completeness_summary"] == "UNAVAILABLE"
        assert any("No rows in spw='5' for field(s): 3C286" in w for w in res_empty["warnings"])

        # Out-of-range corr_idx for a DDID warns and skips cleanly instead of IndexError.
        res_bad_dd = self._run_multi_spw(
            tmp_path,
            dd_to_spw=[0, 5],
            n_spw=8,
            corr_codes=[[5, 6, 7, 8]],  # only DDID 0 present!
            per_dd_data={0: d_pol, 1: d_pol},
            field="3C286",
            spw="",
        )
        assert res_bad_dd["status"] == "ok"
        assert any("DATA_DESC_ID 1" in w for w in res_bad_dd["warnings"])

        # Explicit multi-field where one field has rows in spw and one does not -> PARTIAL.
        res_part = self._run_multi_spw(
            tmp_path,
            field_names=["3C286", "SETUP"],
            field_dds={0: [1], 1: [0]},
            field="3C286,SETUP",
            spw="5",
            **base,
        )
        assert res_part["completeness_summary"] == "PARTIAL"
        assert [p["field_name"] for p in res_part["data"]["per_field"]] == ["3C286"]
        assert any("No rows in spw='5' for field(s): SETUP" in w for w in res_part["warnings"])

        # Unselected field='' skips 0-row setup field without downgrading completeness.
        res_unselected = self._run_multi_spw(
            tmp_path,
            field_names=["3C286", "SETUP"],
            field_dds={0: [1], 1: [0]},
            field="",
            spw="5",
            **base,
        )
        assert res_unselected["completeness_summary"] == "COMPLETE"
        assert [p["field_name"] for p in res_unselected["data"]["per_field"]] == ["3C286"]

        # 9-arg positional compatibility preserved on verify_model.run().
        import inspect

        from ms_inspect.tools import verify_model

        params = list(inspect.signature(verify_model.run).parameters.keys())
        assert params[:9] == [
            "ms_path",
            "field",
            "polcal_fields",
            "default_amp_tol",
            "default_phase_rms_deg",
            "plausible_min_jy",
            "plausible_max_jy",
            "crosshand_ratio_thresh",
            "max_rows",
        ]
        assert params[9:] == ["default_amp_std_tol", "spw"]
