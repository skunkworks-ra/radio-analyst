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


class TestSpin2PaSpread:
    """Spin-2 modulo-180 PA span, non-finite guards, and bundled IERS offline behavior."""

    def test_spin2_pa_span_two_and_multi_scan_cases(self):
        import pytest

        from ms_inspect.tools.pol_cal_conditions import _spin2_pa_span_deg

        # Degenerate / single-point cases
        assert _spin2_pa_span_deg([]) == pytest.approx(0.0)
        assert _spin2_pa_span_deg([45.0]) == pytest.approx(0.0)
        assert _spin2_pa_span_deg([45.0, 45.0]) == pytest.approx(0.0)

        # 2-scan cases (including 180-deg spin-2 degeneracy)
        assert _spin2_pa_span_deg([-88.0, 85.0]) == pytest.approx(7.0)
        assert _spin2_pa_span_deg([-90.0, 90.0]) == pytest.approx(0.0)
        assert _spin2_pa_span_deg([0.0, 180.0]) == pytest.approx(0.0)
        assert _spin2_pa_span_deg([-45.0, 45.0]) == pytest.approx(90.0)
        assert _spin2_pa_span_deg([-177.0, 177.0]) == pytest.approx(6.0)
        assert _spin2_pa_span_deg([-30.0, 30.0]) == pytest.approx(60.0)

        # 3+ scan cases
        assert _spin2_pa_span_deg([-88.0, -85.0, 85.0]) == pytest.approx(10.0)
        assert _spin2_pa_span_deg([-30.0, 0.0, 30.0]) == pytest.approx(60.0)
        assert _spin2_pa_span_deg([-60.0, 0.0, 60.0]) == pytest.approx(120.0)
        assert _spin2_pa_span_deg([-89.0, 0.0, 89.0]) == pytest.approx(91.0)

    def test_pa_spread_deg_zenith_crossing_two_vs_three_scans(self):
        """A near-zenith source with 2 scans at PA ~ -88 and +85 deg has <15 deg
        spin-2 leverage; adding a transit scan near PA = 0 deg raises leverage >60 deg."""
        import astropy.units as u
        from astropy.time import Time

        from ms_inspect.tools.pol_cal_conditions import _pa_spread_deg
        from ms_inspect.util.conversions import bundled_iers

        vla_lat = 34.078749
        vla_lon = -107.618283
        dec_rad = math.radians(34.0)  # just south of VLA zenith

        t0 = Time("2024-06-01T12:00:00", scale="utc")
        with bundled_iers():
            ra_rad = float(t0.sidereal_time("apparent", vla_lon * u.deg, model="IAU2000B").rad)
        mjd_s0 = float(t0.mjd) * 86400.0

        # HA ~ -5 deg (PA ~ -87.5 deg) and HA ~ +3 deg (PA ~ +87.3 deg)
        t_pre = mjd_s0 - 1200.0
        t_post = mjd_s0 + 720.0

        spread_2 = _pa_spread_deg(ra_rad, dec_rad, [t_pre, t_post], vla_lat, vla_lon)
        assert spread_2 is not None
        assert spread_2 < 15.0  # Spin-2 catches near-180-deg degeneracy (not ~175 deg!)

        # Adding transit scan at HA = 0 (PA = 0 deg) gives orthogonal Q/U leverage
        spread_3 = _pa_spread_deg(ra_rad, dec_rad, [t_pre, mjd_s0, t_post], vla_lat, vla_lon)
        assert spread_3 is not None
        assert spread_3 > 60.0

    def test_pa_spread_deg_non_finite_and_equatorial_guards(self):
        from ms_inspect.tools.pol_cal_conditions import _pa_spread_deg

        t0 = 5.2e9
        t_pair = [t0, t0 + 3600.0]

        # Valid equatorial pair returns 0.0; single valid timestamp returns None
        assert _pa_spread_deg(1.0, 0.5, t_pair, 34.0, -107.0, equatorial=True) == 0.0
        assert _pa_spread_deg(1.0, 0.5, [t0], 34.0, -107.0, equatorial=True) is None

        # Non-finite coordinates / array location must return None even when equatorial=True
        for bad in (float("nan"), float("inf"), float("-inf")):
            assert _pa_spread_deg(bad, 0.5, t_pair, 34.0, -107.0, equatorial=True) is None
            assert _pa_spread_deg(1.0, bad, t_pair, 34.0, -107.0, equatorial=True) is None
            assert _pa_spread_deg(1.0, 0.5, t_pair, bad, -107.0, equatorial=True) is None
            assert _pa_spread_deg(1.0, 0.5, t_pair, 34.0, bad, equatorial=True) is None
            assert _pa_spread_deg(bad, 0.5, t_pair, 34.0, -107.0, equatorial=False) is None

        # Non-finite / non-numeric timestamps are ignored in equatorial mode too
        bad_times = [t0, float("nan"), float("inf"), "not-a-time", True, None]
        assert _pa_spread_deg(1.0, 0.5, bad_times, 34.0, -107.0, equatorial=True) is None

    def test_pa_spread_deg_uses_bundled_iers_offline_future_date(self, monkeypatch):
        from astropy.time import Time
        from astropy.utils import iers

        from ms_inspect.tools.pol_cal_conditions import _pa_spread_deg

        observed_auto_download: list[bool] = []
        observed_max_age: list[object] = []
        orig_sidereal = Time.sidereal_time

        def spy_sidereal(self, *args, **kwargs):
            observed_auto_download.append(iers.conf.auto_download)
            observed_max_age.append(iers.conf.auto_max_age)
            return orig_sidereal(self, *args, **kwargs)

        monkeypatch.setattr(Time, "sidereal_time", spy_sidereal)

        # Far-future date beyond bundled IERS predictions must succeed offline
        t_future = Time("2035-06-01T12:00:00", scale="utc")
        mjd_s = float(t_future.mjd) * 86400.0
        spread = _pa_spread_deg(
            ra_rad=1.5,
            dec_rad=math.radians(15.0),
            t_mid_mjd_s_list=[mjd_s, mjd_s + 7200.0],
            lat_deg=34.078749,
            lon_deg=-107.618283,
        )

        assert spread is not None
        assert spread > 0.0
        assert len(observed_auto_download) == 2
        assert all(v is False for v in observed_auto_download)
        assert all(v is None for v in observed_max_age)


def _make_stub_ms(tmp_path, name: str = "obs.ms"):
    ms_dir = tmp_path / name
    ms_dir.mkdir()
    (ms_dir / "table.info").write_text("Type = Measurement Set\n")
    return ms_dir


class TestMountHandling:
    """ANTENNA.MOUNT reading (including FLAG_ROW), classification, and CompletionFlags."""

    def test_classify_mounts_variants(self):
        from ms_inspect.tools.pol_cal_conditions import _classify_mounts

        empty = _classify_mounts(["", "   "])
        assert empty.primary_mount is None
        assert not (empty.is_all_equatorial or empty.is_mixed_equatorial or empty.is_approx_mount)
        assert empty.warnings == ()

        std = _classify_mounts(["ALT-AZ", "altaz", "ALT_AZ"])
        assert not (std.is_all_equatorial or std.is_mixed_equatorial or std.is_approx_mount)
        assert std.warnings == ()

        eq = _classify_mounts(["equatorial", " EQUATORIAL "])
        assert eq.is_all_equatorial is True
        assert eq.primary_mount == "EQUATORIAL"
        assert any("Equatorial" in w for w in eq.warnings)

        for mount in ("ALT-AZ+NASMYTH-R", "ALT-AZ+BWG-L", "X-Y", "SPACE"):
            info = _classify_mounts([mount])
            assert info.is_all_equatorial is False
            assert info.is_approx_mount is True
            assert mount in info.non_standard_mounts
            assert any(mount in w for w in info.warnings)

        mixed = _classify_mounts(["ALT-AZ", "EQUATORIAL"])
        assert mixed.is_all_equatorial is False
        assert mixed.is_mixed_equatorial is True
        assert any("1/2 equatorial" in w for w in mixed.warnings)

    def test_read_mount_types_respects_flag_row_and_fallbacks(self, tmp_path):
        from unittest.mock import MagicMock, patch

        import numpy as np

        from ms_inspect.tools import pol_cal_conditions

        tb = MagicMock()
        tb.__enter__.return_value = tb

        # Flagged bogus equatorial row is ignored when unflagged rows remain
        tb.getcol.side_effect = lambda col: (
            np.array(["ALT-AZ", "ALT-AZ", "EQUATORIAL"])
            if col == "MOUNT"
            else np.array([False, False, True], dtype=bool)
        )
        with patch.object(pol_cal_conditions, "open_table", return_value=tb):
            assert pol_cal_conditions._read_mount_types(str(tmp_path / "a.ms")) == [
                "ALT-AZ",
                "ALT-AZ",
            ]

        # When all rows are flagged, fall back to all non-empty mount entries
        tb.getcol.side_effect = lambda col: (
            [b"EQUATORIAL", "EQUATORIAL"] if col == "MOUNT" else np.array([True, True], dtype=bool)
        )
        with patch.object(pol_cal_conditions, "open_table", return_value=tb):
            assert pol_cal_conditions._read_mount_types(str(tmp_path / "a.ms")) == [
                "EQUATORIAL",
                "EQUATORIAL",
            ]

    def test_run_mount_modes_and_completion_flags(self, tmp_path):
        from unittest.mock import MagicMock, patch

        from ms_inspect.tools import pol_cal_conditions

        ms_dir = _make_stub_ms(tmp_path, "mounts.ms")
        names = ["3C286", "3C84"]
        coords = [(3.54, 0.53), (0.87, 0.72)]
        t0 = 5.2e9
        scan_midpoints = {0: [t0], 1: [t0, t0 + 3600.0, t0 + 7200.0]}

        msmd_mock = MagicMock()
        msmd_mock.__enter__.return_value = msmd_mock
        msmd_mock.intentsforfield.return_value = []

        def _run_with_mounts(mounts: list[str]) -> dict:
            with (
                patch.object(pol_cal_conditions, "_read_band_centre_ghz", return_value=(1.5, [])),
                patch.object(
                    pol_cal_conditions,
                    "_read_fields",
                    return_value=(names, coords, scan_midpoints, []),
                ),
                patch.object(
                    pol_cal_conditions,
                    "_read_array_centre",
                    return_value=(34.08, -107.62, 2124.0, []),
                ),
                patch.object(pol_cal_conditions, "_read_mount_types", return_value=mounts),
                patch.object(pol_cal_conditions, "open_msmd", return_value=msmd_mock),
            ):
                return pol_cal_conditions.run(str(ms_dir))

        # Equatorial mount -> 0.0 deg for multi-scan, None for 1-scan, COMPLETE + note + warning
        res_eq = _run_with_mounts(["EQUATORIAL", "EQUATORIAL"])
        leak_eq = res_eq["data"]["leakage_calibrator"]
        assert leak_eq["pa_spread_deg"]["value"] == 0.0
        assert leak_eq["pa_spread_deg"]["flag"] == "COMPLETE"
        assert "Equatorial" in leak_eq["pa_spread_deg"]["note"]
        assert any("Equatorial" in w for w in res_eq["warnings"])
        cand_by_name = {c["name"]: c for c in res_eq["data"]["leakage_cal_candidates"]}
        assert cand_by_name["3C84"]["pa_spread_deg"] == 0.0
        assert cand_by_name["3C286"]["pa_spread_deg"] is None

        # Non-standard rotating mounts (Nasmyth, X-Y) -> non-zero + INFERRED + note + warning
        for non_std in ("ALT-AZ+NASMYTH-R", "X-Y"):
            res_ns = _run_with_mounts([non_std])
            pa_ns = res_ns["data"]["leakage_calibrator"]["pa_spread_deg"]
            assert pa_ns["value"] is not None and pa_ns["value"] > 0.0
            assert pa_ns["flag"] == "INFERRED"
            assert non_std in pa_ns["note"]
            assert any(non_std in w for w in res_ns["warnings"])

        # Mixed ALT-AZ + EQUATORIAL -> non-zero + PARTIAL + note + warning
        res_mix = _run_with_mounts(["ALT-AZ", "EQUATORIAL"])
        pa_mix = res_mix["data"]["leakage_calibrator"]["pa_spread_deg"]
        assert pa_mix["value"] is not None and pa_mix["value"] > 0.0
        assert pa_mix["flag"] == "PARTIAL"
        assert "Mixed mount" in pa_mix["note"]
        assert any("Mixed antenna mount" in w for w in res_mix["warnings"])

        # Standard ALT_AZ -> non-zero + COMPLETE + no mount warnings
        res_std = _run_with_mounts(["ALT_AZ", "ALT-AZ"])
        pa_std = res_std["data"]["leakage_calibrator"]["pa_spread_deg"]
        assert pa_std["value"] is not None and pa_std["value"] > 0.0
        assert pa_std["flag"] == "COMPLETE"
        assert res_std["warnings"] == []


class TestPolLeakageIntentFallback:
    """POL_LEAKAGE and POL_ANGLE intent fallback with catalogued and uncatalogued fields."""

    def _run_case(self, tmp_path, names, intents_by_fid, band_ghz: float = 1.5):
        from unittest.mock import MagicMock, patch

        from ms_inspect.tools import pol_cal_conditions

        ms_dir = _make_stub_ms(tmp_path, "intent_fallback.ms")
        t0 = 5.2e9
        coords = [(3.54, 0.53) for _ in names]
        scan_midpoints = {i: [t0, t0 + 3600.0, t0 + 7200.0] for i in range(len(names))}

        msmd_mock = MagicMock()
        msmd_mock.__enter__.return_value = msmd_mock
        msmd_mock.intentsforfield.side_effect = lambda fid: intents_by_fid.get(fid, [])

        with (
            patch.object(pol_cal_conditions, "_read_band_centre_ghz", return_value=(band_ghz, [])),
            patch.object(
                pol_cal_conditions, "_read_fields", return_value=(names, coords, scan_midpoints, [])
            ),
            patch.object(
                pol_cal_conditions, "_read_array_centre", return_value=(34.08, -107.62, 2124.0, [])
            ),
            patch.object(pol_cal_conditions, "_read_mount_types", return_value=["ALT-AZ"]),
            patch.object(pol_cal_conditions, "open_msmd", return_value=msmd_mock),
        ):
            return pol_cal_conditions.run(str(ms_dir))

    def test_catalogued_angle_cal_with_pol_leakage_intent_populates_catalogue_entry(self, tmp_path):
        for idx, field_name in enumerate(("3C286", "J1331+3030")):
            sub_dir = tmp_path / f"case_{idx}"
            sub_dir.mkdir()
            res = self._run_case(
                sub_dir,
                [field_name],
                {0: ["CALIBRATE_POL_ANGLE#ON_SOURCE", "CALIBRATE_POL_LEAKAGE#ON_SOURCE"]},
                band_ghz=1.5,
            )
            leak = res["data"]["leakage_calibrator"]
            cand = res["data"]["leakage_cal_candidates"][0]

            assert leak["available"] is True
            assert leak["source"] == field_name
            assert leak["category"] == "A"
            assert leak["effective_role_at_band"] == "angle_known_pol"
            assert leak["effective_role_at_band"] == cand["effective_role_at_band"]
            assert cand["in_pol_catalogue"] is True
            assert res["data"]["recommended_df_poltype"] == "Df+QU"
            assert "angle_known_pol" in res["data"]["recommended_df_poltype_basis"]
            assert any("CALIBRATE_POL_LEAKAGE" in w and "3C286" in w for w in res["warnings"])
            assert not any("not in catalogue" in w for w in res["warnings"])

    def test_dedicated_leakage_intent_field_preferred_over_angle_cal(self, tmp_path):
        res = self._run_case(
            tmp_path,
            ["3C286", "J1822-0938"],
            {
                0: ["CALIBRATE_POL_ANGLE#ON_SOURCE", "CALIBRATE_POL_LEAKAGE#ON_SOURCE"],
                1: ["CALIBRATE_POL_LEAKAGE#ON_SOURCE"],
            },
            band_ghz=1.5,
        )
        leak = res["data"]["leakage_calibrator"]
        assert leak["available"] is True
        assert leak["field_id"] == 1
        assert leak["source"] == "J1822-0938"
        assert leak["category"] is None
        assert leak["effective_role_at_band"] == "unknown"
        assert res["data"]["recommended_df_poltype"] == "Df+QU"
        assert "not known" in res["data"]["recommended_df_poltype_basis"]
        assert any("not in catalogue" in w for w in res["warnings"])

    def test_3c48_at_l_band_with_pol_leakage_intent_is_zero_pol_df(self, tmp_path):
        res = self._run_case(
            tmp_path,
            ["3C286", "3C48"],
            {
                0: ["CALIBRATE_POL_ANGLE#ON_SOURCE"],
                1: ["CALIBRATE_POL_LEAKAGE#ON_SOURCE"],
            },
            band_ghz=1.5,
        )
        leak = res["data"]["leakage_calibrator"]
        assert leak["source"] == "3C48"
        assert leak["category"] == "A"
        assert leak["effective_role_at_band"] == "leakage_zero_pol"
        assert res["data"]["recommended_df_poltype"] == "Df"
        assert not any("not in catalogue" in w for w in res["warnings"])

    def test_catalogued_non_angle_field_with_pol_angle_intent_warning(self, tmp_path):
        res = self._run_case(
            tmp_path,
            ["3C147"],
            {0: ["CALIBRATE_POL_ANGLE#ON_SOURCE"]},
            band_ghz=1.5,
        )
        assert res["data"]["pol_angle_calibrator"]["available"] is False
        assert any("3C147" in w and "not a pol-angle standard" in w for w in res["warnings"])
        assert not any("not in the pol calibrator catalogue" in w for w in res["warnings"])


class TestBandCentreActiveDdids:
    """Active DATA_DESC_ID filtering in _read_band_centre_ghz for mstransform(reindex=False)."""

    def _run_band_centre(
        self,
        tmp_path,
        spw_freqs: dict[int, list[float]],
        dd_spws: list[int],
        corr_codes: list[list[int]] | Exception,
        main_ddids: list[int] | None,
    ) -> tuple[float, list[str]]:
        from unittest.mock import MagicMock, patch

        import numpy as np

        from ms_inspect.tools import pol_cal_conditions

        spw_tb = MagicMock()
        spw_tb.__enter__.return_value = spw_tb
        spw_tb.nrows.return_value = len(spw_freqs)
        spw_tb.getcell.side_effect = lambda col, i: np.array(spw_freqs[i], dtype=float)

        dd_tb = MagicMock()
        dd_tb.__enter__.return_value = dd_tb
        dd_tb.getcol.return_value = dd_spws

        main_tb = MagicMock()
        main_tb.__enter__.return_value = main_tb
        if main_ddids is None:
            main_tb.nrows.return_value = 0
        else:
            arr = np.array(main_ddids, dtype=np.int32)
            main_tb.nrows.return_value = len(arr)
            main_tb.getcol.side_effect = lambda col, startrow=0, nrow=-1: (
                arr[startrow : startrow + nrow] if nrow >= 0 else arr[startrow:]
            )

        ms_str = str(tmp_path / "split.ms")

        def fake_open(path, **kw):
            s = str(path)
            if s.endswith("/DATA_DESCRIPTION"):
                return dd_tb
            if s.endswith("/SPECTRAL_WINDOW"):
                return spw_tb
            return main_tb

        corr_patch = (
            patch("ms_inspect.util.selection.corr_codes_by_ddid", side_effect=corr_codes)
            if isinstance(corr_codes, Exception)
            else patch("ms_inspect.util.selection.corr_codes_by_ddid", return_value=corr_codes)
        )
        with (
            patch.object(pol_cal_conditions, "open_table", side_effect=fake_open),
            corr_patch,
        ):
            return pol_cal_conditions._read_band_centre_ghz(ms_str)

    def test_mstransform_reindex_false_multiband_uses_active_ddids_only(self, tmp_path):
        ghz, calls = self._run_band_centre(
            tmp_path,
            spw_freqs={
                0: [1.4e9, 1.5e9],
                1: [1.5e9, 1.6e9],
                2: [5.9e9, 6.0e9],
                3: [6.0e9, 6.1e9],
            },
            dd_spws=[0, 1, 2, 3],
            corr_codes=[[5, 6, 7, 8]] * 4,
            main_ddids=[2, 3, 2, 3],
        )
        assert 5.95 <= ghz <= 6.05
        assert any("DATA_DESC_ID" in c for c in calls)

    def test_mstransform_reindex_false_two_corr_split_ignores_inactive_full_stokes(self, tmp_path):
        ghz, _ = self._run_band_centre(
            tmp_path,
            spw_freqs={0: [8.4e9, 8.6e9], 1: [1.4e9, 1.6e9]},
            dd_spws=[0, 1],
            corr_codes=[[5, 6, 7, 8], [5, 8]],
            main_ddids=[1, 1, 1],
        )
        assert 1.45 <= ghz <= 1.55

    def test_duplicate_spw_ddids_filters_by_active_ddid(self, tmp_path):
        # DDID 0 -> SPW 0 (2-corr, active); DDID 1 -> SPW 0 (4-corr, inactive);
        # DDID 2 -> SPW 1 (4-corr, active).
        ghz, _ = self._run_band_centre(
            tmp_path,
            spw_freqs={0: [1.4e9, 1.6e9], 1: [5.9e9, 6.1e9]},
            dd_spws=[0, 0, 1],
            corr_codes=[[5, 8], [5, 6, 7, 8], [5, 6, 7, 8]],
            main_ddids=[0, 2, 0, 2],
        )
        assert 5.95 <= ghz <= 6.05

    def test_corr_codes_failure_still_filters_active_spws(self, tmp_path):
        ghz, _ = self._run_band_centre(
            tmp_path,
            spw_freqs={
                0: [1.4e9, 1.6e9],
                1: [1.5e9, 1.7e9],
                2: [5.9e9, 6.1e9],
                3: [6.0e9, 6.2e9],
            },
            dd_spws=[0, 1, 2, 3],
            corr_codes=RuntimeError("POLARIZATION unreadable"),
            main_ddids=[2, 3],
        )
        assert 6.0 <= ghz <= 6.1

    def test_empty_main_falls_back_to_unfiltered_data_description(self, tmp_path):
        ghz, _ = self._run_band_centre(
            tmp_path,
            spw_freqs={0: [8.4e9, 8.6e9], 1: [1.4e9, 1.6e9]},
            dd_spws=[0, 1],
            corr_codes=[[5, 8], [5, 6, 7, 8]],
            main_ddids=None,
        )
        assert 1.45 <= ghz <= 1.55

    def test_read_active_ddids_chunking_early_exit_and_guards(self, tmp_path, monkeypatch):
        from unittest.mock import MagicMock, patch

        import numpy as np

        from ms_inspect.tools import pol_cal_conditions

        monkeypatch.setattr(pol_cal_conditions, "_DATA_DESC_CHUNK_ROWS", 4)
        ms_str = str(tmp_path / "chunked.ms")

        # expected_n_dd == 0 skips opening MAIN altogether
        opener = MagicMock()
        with patch.object(pol_cal_conditions, "open_table", opener):
            assert pol_cal_conditions._read_active_ddids(ms_str, expected_n_dd=0) is None
        opener.assert_not_called()

        # Early exit after chunk 1 once all 3 DDIDs are observed (chunk 2 never read)
        data = np.array([0, 0, 1, 1, 1, 2, 2, 2, 0, 1, 2, 0], dtype=np.int32)
        calls: list[tuple[int, int]] = []
        tb = MagicMock()
        tb.__enter__.return_value = tb
        tb.nrows.return_value = len(data)

        def fake_getcol(col, startrow=0, nrow=-1):
            calls.append((startrow, nrow))
            return data[startrow : startrow + nrow]

        tb.getcol.side_effect = fake_getcol
        with patch.object(pol_cal_conditions, "open_table", return_value=tb):
            active = pol_cal_conditions._read_active_ddids(ms_str, expected_n_dd=3)
        assert active == {0, 1, 2}
        assert calls == [(0, 4), (4, 4)]

        # Failed second chunk returns None (never a truncated partial set)
        tb_fail = MagicMock()
        tb_fail.__enter__.return_value = tb_fail
        tb_fail.nrows.return_value = 8

        def fail_second(col, startrow=0, nrow=-1):
            if startrow > 0:
                raise RuntimeError("corrupt chunk")
            return np.array([0, 0, 0, 0], dtype=np.int32)

        tb_fail.getcol.side_effect = fail_second
        with patch.object(pol_cal_conditions, "open_table", return_value=tb_fail):
            assert pol_cal_conditions._read_active_ddids(ms_str, expected_n_dd=2) is None

        # Non-int / bool nrows returns None safely
        for bad_nrows in (MagicMock(), True):
            tb_bad = MagicMock()
            tb_bad.__enter__.return_value = tb_bad
            tb_bad.nrows.return_value = bad_nrows
            with patch.object(pol_cal_conditions, "open_table", return_value=tb_bad):
                assert pol_cal_conditions._read_active_ddids(ms_str, expected_n_dd=2) is None


class TestPolCalConditionsSpwFilter:
    """Whole-SPW filtering of band centre, scan midpoints, warnings, and server wiring."""

    def test_rejects_channel_syntax_and_invalid_spw(self, tmp_path):
        from unittest.mock import MagicMock, patch

        import pytest

        from ms_inspect.exceptions import ComputationError
        from ms_inspect.tools import pol_cal_conditions

        ms_dir = _make_stub_ms(tmp_path, "spw_err.ms")
        spw_tb = MagicMock()
        spw_tb.__enter__.return_value = spw_tb
        spw_tb.nrows.return_value = 4

        with patch.object(pol_cal_conditions, "open_table", return_value=spw_tb):
            with pytest.raises(ComputationError, match="spw='2'"):
                pol_cal_conditions.run(str(ms_dir), spw="2:5~58")
            with pytest.raises(ComputationError, match="Negation"):
                pol_cal_conditions.run(str(ms_dir), spw="!0")
            with pytest.raises(ComputationError, match="out of range"):
                pol_cal_conditions.run(str(ms_dir), spw="99")
            with pytest.raises(ComputationError, match="out of range"):
                pol_cal_conditions.run(str(ms_dir), spw="99,*")

    def test_band_centre_selected_spws_hierarchy_and_warnings(self, tmp_path):
        from unittest.mock import MagicMock, patch

        import numpy as np

        from ms_inspect.tools import pol_cal_conditions

        # SPW 0: 8.5 GHz (2-corr active); SPW 1: 1.5 GHz (4-corr active);
        # SPW 2: 6.0 GHz (4-corr active); SPW 3: 15.0 GHz (4-corr inactive).
        spw_freqs = {
            0: [8.4e9, 8.6e9],
            1: [1.4e9, 1.6e9],
            2: [5.9e9, 6.1e9],
            3: [14.9e9, 15.1e9],
        }
        spw_tb = MagicMock()
        spw_tb.__enter__.return_value = spw_tb
        spw_tb.nrows.return_value = 4
        spw_tb.getcell.side_effect = lambda col, i: np.array(spw_freqs[i], dtype=float)

        dd_tb = MagicMock()
        dd_tb.__enter__.return_value = dd_tb
        dd_tb.getcol.return_value = [0, 1, 2, 3]

        main_arr = np.array([0, 1, 2], dtype=np.int32)
        main_tb = MagicMock()
        main_tb.__enter__.return_value = main_tb
        main_tb.nrows.return_value = len(main_arr)
        main_tb.getcol.side_effect = lambda col, startrow=0, nrow=-1: (
            main_arr[startrow : startrow + nrow] if nrow >= 0 else main_arr[startrow:]
        )

        def fake_open(path, **kw):
            s = str(path)
            if s.endswith("/DATA_DESCRIPTION"):
                return dd_tb
            if s.endswith("/SPECTRAL_WINDOW"):
                return spw_tb
            return main_tb

        codes = [[5, 8], [5, 6, 7, 8], [5, 6, 7, 8], [5, 6, 7, 8]]
        ms_str = str(tmp_path / "mb.ms")

        # Full-pol SPW 1 preferred over 2-corr SPW 0 when both selected -> 1.5 GHz, no warning.
        warns: list[str] = []
        with (
            patch.object(pol_cal_conditions, "open_table", side_effect=fake_open),
            patch("ms_inspect.util.selection.corr_codes_by_ddid", return_value=codes),
        ):
            ghz, calls = pol_cal_conditions._read_band_centre_ghz(
                ms_str, selected_spws={0, 1}, warnings=warns
            )
        assert 1.45 <= ghz <= 1.55
        assert warns == []
        assert any("spw='0~1'" in c for c in calls)

        # Selecting ONLY 2-corr active SPW 0 -> 8.5 GHz + explicit full-Stokes warning.
        warns_2c: list[str] = []
        with (
            patch.object(pol_cal_conditions, "open_table", side_effect=fake_open),
            patch("ms_inspect.util.selection.corr_codes_by_ddid", return_value=codes),
        ):
            ghz_0, _ = pol_cal_conditions._read_band_centre_ghz(
                ms_str, selected_spws={0}, warnings=warns_2c
            )
        assert 8.45 <= ghz_0 <= 8.55
        assert any("no active full-Stokes" in w for w in warns_2c)

        # Selecting ONLY inactive SPW 3 -> falls back to SPECTRAL_WINDOW metadata (15 GHz) + warns.
        warns_inact: list[str] = []
        with (
            patch.object(pol_cal_conditions, "open_table", side_effect=fake_open),
            patch("ms_inspect.util.selection.corr_codes_by_ddid", return_value=codes),
        ):
            ghz_3, _ = pol_cal_conditions._read_band_centre_ghz(
                ms_str, selected_spws={3}, warnings=warns_inact
            )
        assert 14.95 <= ghz_3 <= 15.05
        assert any("no active rows in MAIN" in w for w in warns_inact)

        # Unreadable POLARIZATION warns that setup could not be verified (not false 2-corr claim).
        warns_unr: list[str] = []
        with (
            patch.object(pol_cal_conditions, "open_table", side_effect=fake_open),
            patch(
                "ms_inspect.util.selection.corr_codes_by_ddid",
                side_effect=RuntimeError("no POL"),
            ),
        ):
            ghz_u, _ = pol_cal_conditions._read_band_centre_ghz(
                ms_str, selected_spws={2}, warnings=warns_unr
            )
        assert 5.95 <= ghz_u <= 6.05
        assert any("Could not read POLARIZATION" in w for w in warns_unr)
        assert not any("no active full-Stokes" in w for w in warns_unr)

    def test_read_fields_spwsforscan_filtering_and_stub_fallbacks(self, tmp_path):
        from unittest.mock import MagicMock, patch

        import numpy as np

        from ms_inspect.tools import pol_cal_conditions

        t0 = 5.2e9
        msmd = MagicMock()
        msmd.__enter__.return_value = msmd
        msmd.fieldnames.return_value = ["3C286", "3C84"]
        msmd.phasecenter.return_value = {"m0": {"value": 1.0}, "m1": {"value": 0.5}}
        msmd.scannumbers.return_value = [1, 2, 3, 4]
        msmd.fieldsforscan.side_effect = lambda s: [0] if s == 1 else [1]
        msmd.timesforscans.side_effect = lambda ss: [t0 + 1000.0 * ss[0], t0 + 1000.0 * ss[0] + 60]
        # Scan 1 (3C286): X-band SPW 0; Scan 2,3 (3C84): L-band SPW 2; Scan 4 (3C84): empty [].
        msmd.spwsforscan.side_effect = lambda s: (
            np.array([0], dtype=np.int32)
            if s == 1
            else (np.array([2], dtype=np.int32) if s in (2, 3) else np.array([], dtype=np.int32))
        )

        warns: list[str] = []
        with patch.object(pol_cal_conditions, "open_msmd", return_value=msmd):
            names, _, midpoints, calls = pol_cal_conditions._read_fields(
                str(tmp_path / "x.ms"), selected_spws={2}, warnings=warns
            )
        assert names == ["3C286", "3C84"]
        assert midpoints[0] == []  # 3C286 only in SPW 0 -> 0 scans in SPW 2!
        assert len(midpoints[1]) == 2  # Scan 4 empty [] skipped cleanly without warning!
        assert warns == []
        assert any("spwsforscan()" in c and "spw='2'" in c for c in calls)

        # Stub MSs where spwsforscan raises, is missing, returns MagicMock, or returns non-ints:
        # must include scans unfiltered and emit ONE consolidated warning.
        for bad_return in (
            RuntimeError("no spwsforscan"),
            MagicMock(),
            np.array([True, False]),
            np.array([1.5, 2.5]),
            ["0", "1"],
        ):
            stub_msmd = MagicMock()
            stub_msmd.__enter__.return_value = stub_msmd
            stub_msmd.fieldnames.return_value = ["3C84"]
            stub_msmd.phasecenter.return_value = {"m0": {"value": 1.0}, "m1": {"value": 0.5}}
            stub_msmd.scannumbers.return_value = [1, 2]
            stub_msmd.fieldsforscan.return_value = [0]
            stub_msmd.timesforscans.side_effect = lambda ss: [t0 + 1000.0 * ss[0]]
            if isinstance(bad_return, Exception):
                stub_msmd.spwsforscan.side_effect = bad_return
            else:
                stub_msmd.spwsforscan.return_value = bad_return

            w_stub: list[str] = []
            with patch.object(pol_cal_conditions, "open_msmd", return_value=stub_msmd):
                _, _, mp_stub, _ = pol_cal_conditions._read_fields(
                    str(tmp_path / "stub.ms"), selected_spws={2}, warnings=w_stub
                )
            assert len(mp_stub[0]) == 2
            assert len(w_stub) == 1
            assert "unavailable for 2 scan(s)" in w_stub[0]

    def test_run_emits_spw_handles_all_excluded_and_server_forwards(self, tmp_path):
        import asyncio
        import inspect
        from unittest.mock import MagicMock, patch

        from ms_inspect import server as inspect_srv
        from ms_inspect.tools import pol_cal_conditions

        ms_dir = _make_stub_ms(tmp_path, "spw_run.ms")
        msmd_intents = MagicMock()
        msmd_intents.__enter__.return_value = msmd_intents
        msmd_intents.intentsforfield.return_value = []

        # All scans excluded by selected SPW -> warns clearly and records spw in data.
        with (
            patch.object(pol_cal_conditions, "_read_n_spw", return_value=4),
            patch.object(
                pol_cal_conditions,
                "_read_band_centre_ghz",
                return_value=(1.5, ["tb.open(SPECTRAL_WINDOW) [spw='2~3']"]),
            ),
            patch.object(
                pol_cal_conditions,
                "_read_fields",
                return_value=(
                    ["3C286"],
                    [(3.54, 0.53)],
                    {0: []},
                    ["msmd.spwsforscan() [spw='2~3']"],
                ),
            ),
            patch.object(
                pol_cal_conditions, "_read_array_centre", return_value=(34.08, -107.62, 2124.0, [])
            ),
            patch.object(pol_cal_conditions, "_read_mount_types", return_value=["ALT-AZ"]),
            patch.object(pol_cal_conditions, "open_msmd", return_value=msmd_intents),
        ):
            res = pol_cal_conditions.run(str(ms_dir), spw=" 2~3 ")

        assert res["data"]["spw"] == "2~3"
        assert res["data"]["pol_angle_calibrator"]["available"] is False
        assert any("No scans observed" in w for w in res["warnings"])
        assert any("spw='2~3'" in c for c in res["provenance"]["casa_calls"])

        # Wildcard '0,*' passes bounds validation and calls unfiltered 1-arg helpers.
        with (
            patch.object(pol_cal_conditions, "_read_n_spw", return_value=4),
            patch.object(pol_cal_conditions, "_read_band_centre_ghz", return_value=(1.5, [])),
            patch.object(
                pol_cal_conditions,
                "_read_fields",
                return_value=(["3C286"], [(3.54, 0.53)], {0: [5.2e9]}, []),
            ),
            patch.object(
                pol_cal_conditions, "_read_array_centre", return_value=(34.08, -107.62, 2124.0, [])
            ),
            patch.object(pol_cal_conditions, "_read_mount_types", return_value=["ALT-AZ"]),
            patch.object(pol_cal_conditions, "open_msmd", return_value=msmd_intents),
        ):
            res_wc = pol_cal_conditions.run(str(ms_dir), spw="0,*")
        assert res_wc["data"]["spw"] == "0,*"
        assert res_wc["data"]["pol_angle_calibrator"]["available"] is True

        # Server forwarding check.
        captured: list[tuple[object, tuple, dict]] = []

        async def fake_run_tool(tool_fn, *args, **kwargs):
            captured.append((tool_fn, args, kwargs))
            return {"status": "ok"}

        with patch.object(inspect_srv, "_run_tool", side_effect=fake_run_tool):
            asyncio.run(
                inspect_srv.ms_pol_cal_conditions(
                    inspect_srv.PolCalConditionsInput(ms_path="/data/test.ms", spw="2~9")
                )
            )
        sig = inspect.signature(pol_cal_conditions.run)
        fn, args, kwargs = captured[0]
        assert fn is pol_cal_conditions.run
        bound = sig.bind(*args, **kwargs)
        assert bound.arguments["spw"] == "2~9"
