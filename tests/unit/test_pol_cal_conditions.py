"""
Unit tests for the CASA-free logic in tools/pol_cal_conditions.py.

What these cover: the two pure decision helpers — the frequency-dependent
effective role of a catalogued source, and the Df poltype derived from source
knowledge alone — plus the constants the tool ships as provenance.

What they do NOT cover: anything that opens an MS. The field enumeration,
the PA-spread ranking, and the absence of the gate fields on a real payload
are exercised in tests/integration/test_tools.py::TestPolCalConditionsReal.
"""

from __future__ import annotations

import math

from ms_inspect.tools.pol_cal_conditions import (
    PA_SPREAD_NRAO_RECOMMENDED_DEG,
    PA_SPREAD_PRACTICAL_FLOOR_DEG,
    _df_poltype_from_source_knowledge,
)
from ms_inspect.util.pol_calibrators import (
    LOW_POL_FRAC_PCT,
    effective_role_at_band,
    lookup_pol,
)


class TestEffectiveRoleAtBand:
    def test_uncatalogued_source_is_unknown(self):
        assert effective_role_at_band(None, 1.5) == "unknown"

    def test_unreadable_band_is_unknown(self):
        entry = lookup_pol("3C286")
        assert entry is not None
        assert effective_role_at_band(entry, float("nan")) == "unknown"

    def test_3c286_is_polarized_at_l_band(self):
        """3C286 has ~10% polarization with a defined EVPA — angle-cal regime."""
        entry = lookup_pol("3C286")
        assert entry is not None
        assert effective_role_at_band(entry, 1.5) == "angle_known_pol"

    def test_3c84_is_a_zero_pol_leakage_cal_at_l_band(self):
        """NRAO: 3C84 is 'low polarization (<1%)' at the low bands."""
        entry = lookup_pol("3C84")
        assert entry is not None
        assert effective_role_at_band(entry, 1.5) == "leakage_zero_pol"

    def test_role_is_frequency_dependent_for_3c147(self):
        """3C147 is low-pol below ~10 GHz and polarized above it — not a fixed role."""
        entry = lookup_pol("3C147")
        assert entry is not None
        low = effective_role_at_band(entry, 1.5)
        high = effective_role_at_band(entry, 22.0)
        assert low == "leakage_zero_pol"
        assert high != "leakage_zero_pol"


class TestDfPoltypeFromSourceKnowledge:
    def test_zero_pol_source_gives_df(self):
        poltype, basis = _df_poltype_from_source_knowledge("leakage_zero_pol")
        assert poltype == "Df"
        assert "leakage_zero_pol" in basis

    def test_polarized_catalogue_source_gives_df_qu_before_xf(self):
        for role in ("angle_known_pol", "known_pol"):
            poltype, basis = _df_poltype_from_source_knowledge(role)
            assert poltype == "Df+QU"
            assert role in basis

    def test_unknown_pol_source_gives_df_qu(self):
        poltype, basis = _df_poltype_from_source_knowledge("unknown")
        assert poltype == "Df+QU"
        assert "solved jointly" in basis

    def test_poltype_does_not_depend_on_pa_coverage(self):
        """The helper takes no PA argument at all — coverage cannot change the poltype.

        This is the regression the rename was for: the old code returned None
        below a PA threshold, which conflated 'how well constrained' with
        'which poltype applies'.
        """
        import inspect

        params = inspect.signature(_df_poltype_from_source_knowledge).parameters
        assert list(params) == ["role_at_band"]

    def test_unrecognised_role_returns_none_with_a_stated_reason(self):
        poltype, basis = _df_poltype_from_source_knowledge("something_new")
        assert poltype is None
        assert "something_new" in basis


class TestConstants:
    def test_reference_levels_are_ordered_and_finite(self):
        assert math.isfinite(PA_SPREAD_NRAO_RECOMMENDED_DEG)
        assert math.isfinite(PA_SPREAD_PRACTICAL_FLOOR_DEG)
        assert PA_SPREAD_PRACTICAL_FLOOR_DEG < PA_SPREAD_NRAO_RECOMMENDED_DEG

    def test_low_pol_cut_matches_the_nrao_wording(self):
        assert LOW_POL_FRAC_PCT == 1.0


class TestCircularPaSpanAndWrapping:
    """CR-1: Northern-transit +-180 deg branch cut and feed-PA wrapping."""

    def test_circular_span_cases(self):
        import pytest

        from ms_inspect.tools.geometry import circular_span_deg

        # Single point / identical angles -> 0.0
        assert circular_span_deg([45.0]) == pytest.approx(0.0)
        assert circular_span_deg([45.0, 45.0]) == pytest.approx(0.0)
        # Southern transit -> 60.0
        assert circular_span_deg([-30.0, 0.0, 30.0]) == pytest.approx(60.0)
        # Northern meridian branch-cut (+177 to -177) -> 6.0, NOT 354.0
        assert circular_span_deg([177.0, -177.0]) == pytest.approx(6.0)
        # Wide multi-scan northern track -> 200.0
        assert circular_span_deg([80.0, 130.0, 177.0, -177.0, -130.0, -80.0]) == pytest.approx(
            200.0
        )

    def test_pa_spread_deg_northern_transit_at_vla(self):
        """3C84 (+41.51 deg) transiting north of VLA (+34.079 deg) crosses +-180 deg."""
        from astropy.time import Time

        from ms_inspect.tools.pol_cal_conditions import _pa_spread_deg

        vla_lat = 34.078749
        vla_lon = -107.618283
        dec_3c84_rad = math.radians(41.5117)
        # Pick an arbitrary UTC epoch and align RA to local apparent sidereal time
        # so two scans sit at HA = -1.5 deg and HA = +1.5 deg across transit.
        import astropy.units as u

        t0 = Time("2024-06-01T12:00:00", scale="utc")
        lst_rad = float(t0.sidereal_time("apparent", vla_lon * u.deg).rad)
        ra_rad = lst_rad
        # Sidereal offset ~ +-360 s (~ +-1.5 deg HA)
        mjd_s_mid = float(t0.mjd) * 86400.0
        t_list = [mjd_s_mid - 360.0, mjd_s_mid + 360.0]

        spread = _pa_spread_deg(ra_rad, dec_3c84_rad, t_list, vla_lat, vla_lon)
        assert spread is not None
        assert 5.0 < spread < 35.0  # True short arc across transit, never ~335-355 deg!

        # Fewer than 2 scans returns None
        assert _pa_spread_deg(ra_rad, dec_3c84_rad, [mjd_s_mid], vla_lat, vla_lon) is None

    def test_wrap_angle_pm180_feed_pa(self):
        import pytest

        from ms_inspect.tools.geometry import wrap_angle_pm180

        # ALT-AZ offset is -90 deg: pa_sky = -150 -> -240 wraps to +120.0
        assert wrap_angle_pm180(-150.0 - 90.0) == pytest.approx(120.0)
        # Boundary -180 maps to +180 in (-180, +180]
        assert wrap_angle_pm180(-90.0 - 90.0) == pytest.approx(180.0)
        assert wrap_angle_pm180(180.0) == pytest.approx(180.0)
        # -179.5 stays -179.5
        assert wrap_angle_pm180(-89.5 - 90.0) == pytest.approx(-179.5)
        # -180.5 wraps to +179.5
        assert wrap_angle_pm180(-90.5 - 90.0) == pytest.approx(179.5)

    def test_run_parallactic_angle_vs_time_northern_transit_and_feed_wrap(self, tmp_path):
        from unittest.mock import patch

        import astropy.units as u
        from astropy.time import Time

        from ms_inspect.tools import geometry

        ms_dir = tmp_path / "north.ms"
        ms_dir.mkdir()
        (ms_dir / "table.info").write_text("Type = Measurement Set\n")

        vla_lat, vla_lon, vla_h = 34.078749, -107.618283, 2124.0
        dec_3c147 = math.radians(49.852)
        t0 = Time("2024-06-01T12:00:00", scale="utc")
        ra_rad = float(t0.sidereal_time("apparent", vla_lon * u.deg).rad)
        mjd_s = float(t0.mjd) * 86400.0
        scans = [
            {
                "scan": 1,
                "field_id": 0,
                "t_start_mjd_s": mjd_s - 400.0,
                "t_mid_mjd_s": mjd_s - 300.0,
                "t_end_mjd_s": mjd_s - 200.0,
            },
            {
                "scan": 2,
                "field_id": 0,
                "t_start_mjd_s": mjd_s + 200.0,
                "t_mid_mjd_s": mjd_s + 300.0,
                "t_end_mjd_s": mjd_s + 400.0,
            },
        ]

        with (
            patch.object(
                geometry, "_read_field_coords", return_value=(["3C147"], [(ra_rad, dec_3c147)], [])
            ),
            patch.object(geometry, "_read_scan_times_and_fields", return_value=(scans, [])),
            patch.object(
                geometry, "_read_array_centre", return_value=(vla_lat, vla_lon, vla_h, [])
            ),
            patch.object(geometry, "_read_mount_types", return_value=["ALT-AZ"]),
        ):
            res = geometry.run_parallactic_angle_vs_time(str(ms_dir))

        f0 = res["data"]["fields"][0]
        # Scan 1 (HA < 0, east of northern transit) has PA_sky near -175 deg;
        # Scan 2 (HA > 0, west of northern transit) jumps across +-180 to +175 deg!
        assert f0["pa_sky_start_deg"]["value"] < -150.0
        assert f0["pa_sky_end_deg"]["value"] > 150.0
        # Circular span across northern transit is small (~10 deg), NOT ~350 deg!
        assert 5.0 < f0["pa_sky_range_deg"]["value"] < 35.0
        assert f0["pa_feed_range_deg"]["value"] == f0["pa_sky_range_deg"]["value"]
        # Feed PA is wrapped into (-180, +180] (+95.08 deg) rather than dropping to -264.92 deg!
        assert -180.0 < f0["pa_feed_start_deg"]["value"] <= 180.0
        assert -180.0 < f0["pa_feed_end_deg"]["value"] <= 180.0


def test_band_centre_prefers_full_stokes_science_spws_over_setup_spw0(tmp_path):
    """VLA setup SPW 0 at X-band (8.5 GHz, 2-corr RR/LL) must not override L-band
    (1.5 GHz, 4-corr RR/RL/LR/LL) science SPWs when reading band_centre_ghz."""
    from unittest.mock import MagicMock, patch

    import numpy as np

    from ms_inspect.tools import pol_cal_conditions

    spw_tb = MagicMock()
    spw_tb.__enter__.return_value = spw_tb
    spw_tb.nrows.return_value = 3
    spw_tb.getcell.side_effect = lambda col, i: (
        np.array([8.4e9, 8.6e9]) if i == 0 else np.array([1.4e9 + 0.1e9 * i, 1.5e9 + 0.1e9 * i])
    )

    dd_tb = MagicMock()
    dd_tb.__enter__.return_value = dd_tb
    dd_tb.getcol.return_value = [0, 1, 2]

    def fake_open(path, **kw):
        return dd_tb if str(path).endswith("DATA_DESCRIPTION") else spw_tb

    with (
        patch.object(pol_cal_conditions, "open_table", side_effect=fake_open),
        patch(
            "ms_inspect.util.selection.corr_codes_by_ddid",
            return_value=[[5, 8], [5, 6, 7, 8], [5, 6, 7, 8]],
        ),
    ):
        ghz, calls = pol_cal_conditions._read_band_centre_ghz(str(tmp_path / "obs.ms"))

    assert len(calls) >= 1
    assert 1.5 <= ghz <= 1.7  # L-band science median (~1.6 GHz), NOT X-band 8.5 GHz!


def test_pol_cal_conditions_skips_zero_scan_fields_and_prefers_3c286(tmp_path):
    """0-scan FIELD rows must be skipped; among observed Cat A angle cals,
    prefer CALIBRATE_POL_ANGLE intent, stable_pa=True (3C286), and non-flaring."""
    from unittest.mock import MagicMock, patch

    from ms_inspect.tools import pol_cal_conditions

    ms_dir = tmp_path / "multi_angle.ms"
    ms_dir.mkdir()
    (ms_dir / "table.info").write_text("Type = Measurement Set\n")

    # fid 0: 3C48 (0 scans, unobserved SDM leftover)
    # fid 1: 3C138 (2 scans, flaring K/Ka/Q note, no POL_ANGLE intent)
    # fid 2: 3C286 (1 scan, stable_pa=True, CALIBRATE_POL_ANGLE intent)
    names = ["3C48", "3C138", "3C286"]
    coords = [(0.42, 0.58), (1.40, 0.29), (3.54, 0.53)]
    scan_midpoints = {1: [5.1e9, 5.1e9 + 600.0], 2: [5.1e9 + 1200.0]}

    msmd_mock = MagicMock()
    msmd_mock.__enter__.return_value = msmd_mock
    msmd_mock.intentsforfield.side_effect = lambda fid: (
        ["CALIBRATE_POL_ANGLE#ON_SOURCE"] if fid == 2 else ["CALIBRATE_FLUX#ON_SOURCE"]
    )

    with (
        patch.object(pol_cal_conditions, "_read_band_centre_ghz", return_value=(6.0, [])),
        patch.object(
            pol_cal_conditions,
            "_read_fields",
            return_value=(names, coords, scan_midpoints, []),
        ),
        patch.object(
            pol_cal_conditions, "_read_array_centre", return_value=(34.08, -107.62, 2124.0, [])
        ),
        patch.object(pol_cal_conditions, "open_msmd", return_value=msmd_mock),
    ):
        res = pol_cal_conditions.run(str(ms_dir))

    ang = res["data"]["pol_angle_calibrator"]
    assert ang["available"] is True
    assert ang["field_name"] == "3C286"
    assert ang["source"] == "3C286"


def test_correlator_config_ignores_unreferenced_polarization_rows(tmp_path):
    """A 2-corr split MS whose POLARIZATION subtable still holds an unreferenced
    4-corr row must report full_stokes=False."""
    from unittest.mock import MagicMock, patch

    from ms_inspect.tools import spectral

    ms_dir = tmp_path / "split_2corr.ms"
    ms_dir.mkdir()
    (ms_dir / "table.info").write_text("Type = Measurement Set\n")
    (ms_dir / "POLARIZATION").mkdir()
    (ms_dir / "DATA_DESCRIPTION").mkdir()

    msmd_mock = MagicMock()
    msmd_mock.__enter__.return_value = msmd_mock
    msmd_mock.fieldnames.return_value = ["SRC"]
    msmd_mock.scannumbers.return_value = [1]
    msmd_mock.nspw.return_value = 1
    msmd_mock.timesforscan.return_value = [5.1e9, 5.1e9 + 10.0, 5.1e9 + 20.0]

    with (
        patch.object(
            spectral,
            "_read_polarization_table",
            return_value=({0: [5, 8], 1: [5, 6, 7, 8]}, []),
        ),
        patch.object(
            spectral,
            "_read_data_description_table",
            return_value=({0: (0, 0)}, []),
        ),
        patch.object(spectral, "open_msmd", return_value=msmd_mock),
    ):
        res = spectral.run_correlator_config(str(ms_dir))

    assert res["data"]["full_stokes"]["value"] is False
    assert res["data"]["polarization_basis"]["value"] == "circular"
    assert any("unreferenced" in w for w in res["warnings"])
