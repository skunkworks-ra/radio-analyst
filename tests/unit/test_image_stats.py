"""
Unit tests for ms_image_stats (src/ms_inspect/tools/image_stats.py).

No CASA required — tests the _extract_beam helper and the path-not-found
error path using a mock ia.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ms_inspect.tools.image_stats import _extract_beam, _plane_labels


class TestExtractBeam:
    def test_single_beam(self):
        beam_info = {
            "major": {"value": 2.5, "unit": "arcsec"},
            "minor": {"value": 1.8, "unit": "arcsec"},
            "positionangle": {"value": 45.0, "unit": "deg"},
        }
        major, minor, pa = _extract_beam(beam_info)
        assert major == pytest.approx(2.5)
        assert minor == pytest.approx(1.8)
        assert pa == pytest.approx(45.0)

    def test_multi_beam_cube(self):
        beam_info = {
            "nChannels": 2,
            "nStokes": 1,
            "beams": {
                "*0": {
                    "*0": {
                        "major": {"value": 3.0, "unit": "arcsec"},
                        "minor": {"value": 2.0, "unit": "arcsec"},
                        "positionangle": {"value": 10.0, "unit": "deg"},
                    }
                },
                "*1": {
                    "*0": {
                        "major": {"value": 3.1, "unit": "arcsec"},
                        "minor": {"value": 2.1, "unit": "arcsec"},
                        "positionangle": {"value": 11.0, "unit": "deg"},
                    }
                },
            },
        }
        major, minor, pa = _extract_beam(beam_info)
        assert major == pytest.approx(3.0)
        assert minor == pytest.approx(2.0)
        assert pa == pytest.approx(10.0)

    def test_missing_beam_returns_none(self):
        major, minor, pa = _extract_beam({})
        assert major is None
        assert minor is None
        assert pa is None

    def test_beam_angular_unit_conversions(self):
        import math

        # Single-beam in deg / arcmin / rad
        beam_deg = {
            "major": {"value": 1.0 / 3600.0, "unit": "deg"},
            "minor": {"value": 0.5 / 60.0, "unit": "arcmin"},
            "positionangle": {"value": math.pi / 4.0, "unit": "rad"},
        }
        major, minor, pa = _extract_beam(beam_deg)
        assert major == pytest.approx(1.0)
        assert minor == pytest.approx(0.5)
        assert pa == pytest.approx(45.0)

        # Multi-beam in mas and rad
        beam_mas = {
            "beams": {
                "*0": {
                    "*0": {
                        "major": {"value": 2500.0, "unit": "mas"},
                        "minor": {"value": math.radians(1.5 / 3600.0), "unit": "rad"},
                        "positionangle": {"value": -30.0, "unit": "deg"},
                    }
                }
            }
        }
        major2, minor2, pa2 = _extract_beam(beam_mas)
        assert major2 == pytest.approx(2.5)
        assert minor2 == pytest.approx(1.5)
        assert pa2 == pytest.approx(-30.0)


class TestPlaneLabels:
    def test_iquv_cube_order(self):
        # Image axes [RA, Dec, Stokes, Freq]; remaining axes [2, 3].
        # Stokes axis=2 (len 4), spectral axis=3 (len 2).
        labels = _plane_labels(
            remaining_axes=[2, 3],
            remaining_shape=[4, 2],
            stokes_pix_axis=2,
            spec_pix_axis=3,
            stokes_names=["I", "Q", "U", "V"],
        )
        # C-order: stokes varies slowest, channel fastest.
        assert len(labels) == 8
        assert labels[0] == {"stokes_index": 0, "stokes": "I", "chan": 0}
        assert labels[1] == {"stokes_index": 0, "stokes": "I", "chan": 1}
        assert labels[2] == {"stokes_index": 1, "stokes": "Q", "chan": 0}
        assert labels[-1] == {"stokes_index": 3, "stokes": "V", "chan": 1}

    def test_freq_first_axis_order(self):
        # Image axes [RA, Dec, Freq, Stokes]; remaining [2, 3].
        labels = _plane_labels(
            remaining_axes=[2, 3],
            remaining_shape=[3, 2],
            stokes_pix_axis=3,
            spec_pix_axis=2,
            stokes_names=["I", "V"],
        )
        assert labels[0] == {"chan": 0, "stokes_index": 0, "stokes": "I"}
        assert labels[1] == {"chan": 0, "stokes_index": 1, "stokes": "V"}
        assert labels[2] == {"chan": 1, "stokes_index": 0, "stokes": "I"}

    def test_no_stokes_names_falls_back_to_index(self):
        labels = _plane_labels([2], [2], stokes_pix_axis=2, spec_pix_axis=None)
        assert labels[0] == {"stokes_index": 0}
        assert labels[1] == {"stokes_index": 1}


class TestClassifyDetection:
    """Three descriptive levels, no pass/fail component.

    Covers the pure label function only. It does not cover the response
    envelope, which needs a real CASA image.
    """

    def test_thresholds(self):
        from ms_inspect.tools.image_stats import _classify_detection

        assert _classify_detection(3.0) == "undetected"
        assert _classify_detection(5.0) == "undetected"  # boundary, inclusive
        assert _classify_detection(7.0) == "marginal"
        assert _classify_detection(10.0) == "detection"  # boundary, inclusive
        assert _classify_detection(120.0) == "detection"
        assert _classify_detection(None) == "unknown"

    def test_returns_a_bare_label_not_a_gate(self):
        """The old contract returned (label, passed). Nothing may reintroduce it."""
        from ms_inspect.tools.image_stats import _classify_detection

        assert isinstance(_classify_detection(7.0), str)

    def test_low_constant_is_reachable(self):
        """With two levels both branches below 10 returned 'marginal' and the
        5.0 constant carried no information. Three levels make it usable."""
        from ms_inspect.tools.image_stats import (
            _P2N_MARGINAL,
            _P2N_UNDETECTED,
            _classify_detection,
        )

        assert _classify_detection(_P2N_UNDETECTED - 0.1) == "undetected"
        assert _classify_detection(_P2N_UNDETECTED + 0.1) == "marginal"
        assert _classify_detection(_P2N_MARGINAL) == "detection"


class TestNoGateFields:
    """The no-gates contract: this module must not ship a boolean verdict."""

    def test_source_has_no_detection_pass(self):
        import inspect

        from ms_inspect.tools import image_stats

        src = inspect.getsource(image_stats)
        assert "detection_pass" not in src
        assert "do not report this as a detection" not in src


class TestRunPathValidation:
    def test_missing_image_raises(self):
        from ms_inspect.exceptions import MSNotFoundError

        with pytest.raises(MSNotFoundError):
            from ms_inspect.tools.image_stats import run

            run("/nonexistent/path/target.image")

    def test_missing_psf_warns_and_continues(self, tmp_path):
        """A missing psf_path should add a warning but not abort."""
        image_dir = tmp_path / "target.image"
        image_dir.mkdir()

        fake_stats_robust = {"medabsdevmed": [0.001]}
        fake_stats = {"max": [0.5], "rms": [0.002]}
        fake_beam = {
            "major": {"value": 2.5, "unit": "arcsec"},
            "minor": {"value": 1.8, "unit": "arcsec"},
            "positionangle": {"value": 30.0, "unit": "deg"},
        }

        mock_ia = MagicMock()
        mock_ia.open.return_value = True
        mock_ia.statistics.side_effect = [fake_stats_robust, fake_stats]
        mock_ia.restoringbeam.return_value = fake_beam

        mock_casatools = MagicMock()
        mock_casatools.image.return_value = mock_ia

        with patch("ms_inspect.util.casa_context._require_casatools", return_value=mock_casatools):
            from ms_inspect.tools.image_stats import run

            result = run(str(image_dir), psf_path="/no/such/psf.psf")

        assert result["status"] == "ok"
        assert any("psf_path does not exist" in w for w in result["warnings"])
        assert result["data"]["rms_jy"]["value"] == pytest.approx(1.4826 * 0.001, rel=1e-4)
        assert result["data"]["peak_jy"]["value"] == pytest.approx(0.5)
        assert result["data"]["dynamic_range"]["value"] == pytest.approx(
            0.5 / (1.4826 * 0.001), rel=1e-3
        )


class TestResidualRms:
    def test_siblings(self):
        from ms_inspect.tools.image_stats import _siblings

        for name, res, pb in [
            ("t.image.pbcor", "t.residual", "t.pb"),
            ("t.image", "t.residual", "t.pb"),
            ("t.image.tt0", "t.residual.tt0", "t.pb.tt0"),
            ("t.image.pbcor.tt0", "t.residual.tt0", "t.pb.tt0"),
        ]:
            r, p = _siblings(f"/d/{name}")
            assert (r.name, p.name) == (res, pb)

    def test_missing_siblings_unavailable(self, tmp_path):
        from ms_inspect.tools.image_stats import _residual_rms

        calls: list[str] = []
        rms, region, why = _residual_rms(str(tmp_path / "t.image.pbcor"), 0.1, calls)
        assert rms is None
        assert "not found" in why
        assert region["pb_level"] == 0.1

    def test_rms_only_inside_pb(self, tmp_path):
        import numpy as np

        from ms_inspect.tools import image_stats

        rng = np.random.default_rng(0)
        res = rng.normal(0, 1.0, (64, 64))
        res[:, :32] *= 100.0  # loud edge, outside the PB level
        pb = np.zeros((64, 64))
        pb[:, 32:] = 0.5
        arrays = {"t.residual": res, "t.pb": pb}
        for n in arrays:
            (tmp_path / n).mkdir()

        def fake_open(path):
            ia = MagicMock()
            ia.getchunk.return_value = arrays[Path(path).name]
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            rms, region, why = image_stats._residual_rms(str(tmp_path / "t.image.pbcor"), 0.1, [])
        assert why is None
        assert region["n_pixels"] == 64 * 32
        assert 0.9 < rms < 1.1


class TestSignedStokesAndPbMaskedPlanes:
    """CR-3: Signed Q/U/V peaks and PB-masked per-plane stats on .image.pbcor cubes."""

    def _mock_csys(self, stokes_names, stokes_axis=2, spec_axis=3):
        csys = MagicMock()
        csys.stokes.return_value = stokes_names

        def _find(kind):
            if kind == "stokes" and stokes_axis is not None:
                return {"return": True, "pixel": [stokes_axis]}
            if kind == "spectral" and spec_axis is not None:
                return {"return": True, "pixel": [spec_axis]}
            return {"return": False, "pixel": []}

        csys.findcoordinate.side_effect = _find
        return csys

    def test_unmasked_fallback_preserves_negative_quv_peaks(self):
        import numpy as np

        from ms_inspect.tools.image_stats import _MAD_TO_SIGMA, _per_plane_stats

        ia = MagicMock()
        ia.shape.return_value = [16, 16, 4, 1]  # I, Q, U, V; 1 channel
        ia.coordsys.return_value = self._mock_csys(["I", "Q", "U", "V"])
        # Stokes I: max=+0.10, min=-0.20 (negative bowl -> Stokes I still reports +0.10)
        # Stokes Q: max=+0.0003, min=-0.050 (-50 mJy polarized source -> reports -0.050!)
        # Stokes U: max=+0.030, min=-0.0002 -> reports +0.030
        # Stokes V: max=+0.0002, min=-0.0003 -> reports -0.0003 (noise, undetected)
        ia.statistics.side_effect = [
            {"medabsdevmed": np.array([0.001, 0.001, 0.001, 0.001])},
            {
                "max": np.array([0.10, 0.0003, 0.030, 0.0002]),
                "min": np.array([-0.20, -0.050, -0.0002, -0.0003]),
            },
        ]
        planes = _per_plane_stats(ia, [], [])
        assert planes is not None and len(planes) == 4
        by_stokes = {p["stokes"]: p for p in planes}

        assert by_stokes["I"]["peak_jy"] == pytest.approx(0.10)
        assert by_stokes["Q"]["peak_jy"] == pytest.approx(-0.050)
        assert by_stokes["Q"]["dynamic_range"] == pytest.approx(
            0.050 / (_MAD_TO_SIGMA * 0.001), rel=1e-2
        )
        assert by_stokes["Q"]["detection"] == "detection"
        assert by_stokes["U"]["peak_jy"] == pytest.approx(0.030)
        assert by_stokes["U"]["detection"] == "detection"
        assert by_stokes["V"]["peak_jy"] == pytest.approx(-0.0003)
        assert by_stokes["V"]["detection"] == "undetected"

    def test_single_plane_negative_stokes_q_detected(self, tmp_path):
        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "q_map.image"
        img_dir.mkdir()
        ia = MagicMock()
        ia.shape.return_value = [32, 32, 1, 1]
        ia.coordsys.return_value = self._mock_csys(["Q"])
        ia.statistics.side_effect = [
            {"medabsdevmed": [0.001]},
            {"max": [0.0003], "min": [-0.050], "rms": [0.0015]},
        ]
        ia.restoringbeam.return_value = {
            "major": {"value": 2.0, "unit": "arcsec"},
            "minor": {"value": 2.0, "unit": "arcsec"},
            "positionangle": {"value": 0.0, "unit": "deg"},
        }
        cm = MagicMock()
        cm.__enter__.return_value = ia
        with patch.object(image_stats, "open_image", return_value=cm):
            res = image_stats.run(str(img_dir))
        assert res["data"]["peak_jy"]["value"] == pytest.approx(-0.050)
        assert res["data"]["detection"]["value"] == "detection"

    def test_pbcor_cube_per_plane_masks_edge_noise_and_broadcasts_pb(self, tmp_path):
        import numpy as np

        from ms_inspect.tools import image_stats

        rng = np.random.default_rng(42)
        # Shape [32, 32, 4, 2] for IQUV x 2 channels; sibling .pb has [32, 32, 1, 2]
        cube = rng.normal(0.0, 0.001, (32, 32, 4, 2))
        # Outside PB (x < 16): 100x PB-divided edge noise spikes (+0.5 / -0.5 Jy)
        cube[:16, :, :, :] *= 200.0
        # Inside PB (x >= 16): plant +0.20 Jy in I and -0.040 Jy in Q at (24, 24)
        cube[24, 24, 0, :] = 0.20
        cube[24, 24, 1, :] = -0.040

        pb = np.full((32, 32, 1, 2), 0.02, dtype=float)
        pb[16:, :, :, :] = 0.8

        img_dir = tmp_path / "cube_iquv.image.pbcor"
        pb_dir = tmp_path / "cube_iquv.pb"
        img_dir.mkdir()
        pb_dir.mkdir()

        ia_img = MagicMock()
        ia_img.shape.return_value = list(cube.shape)
        ia_img.coordsys.return_value = self._mock_csys(["I", "Q", "U", "V"])
        ia_img.getchunk.return_value = cube

        ia_pb = MagicMock()
        ia_pb.shape.return_value = list(pb.shape)
        ia_pb.getchunk.return_value = pb

        def fake_open(path):
            cm = MagicMock()
            cm.__enter__.return_value = ia_pb if Path(path).name.endswith(".pb") else ia_img
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            planes = image_stats._per_plane_stats(
                ia_img, [], [], image_path=str(img_dir), pb_level=0.1
            )

        assert planes is not None and len(planes) == 8
        q0 = next(p for p in planes if p["stokes"] == "Q" and p["chan"] == 0)
        i0 = next(p for p in planes if p["stokes"] == "I" and p["chan"] == 0)
        v0 = next(p for p in planes if p["stokes"] == "V" and p["chan"] == 0)

        # Edge noise (200x) was masked out: per-plane RMS stays ~0.001 Jy, not ~0.2 Jy!
        assert 0.0007 < q0["rms_jy"] < 0.0014
        assert q0["peak_jy"] == pytest.approx(-0.040, abs=1e-4)
        assert q0["detection"] == "detection"
        assert i0["peak_jy"] == pytest.approx(0.20, abs=1e-4)
        assert v0["detection"] == "undetected"


class TestMinJyAndNegativeBowl:
    """PB-masked min_jy and negative_to_peak_ratio for Stokes I bowl diagnostics."""

    def _mock_csys(self, stokes_names, stokes_axis=2, spec_axis=3):
        csys = MagicMock()
        csys.stokes.return_value = stokes_names

        def _find(kind):
            if kind == "stokes" and stokes_axis is not None:
                return {"return": True, "pixel": [stokes_axis]}
            if kind == "spectral" and spec_axis is not None:
                return {"return": True, "pixel": [spec_axis]}
            return {"return": False, "pixel": []}

        csys.findcoordinate.side_effect = _find
        return csys

    def _beam(self):
        return {
            "major": {"value": 2.0, "unit": "arcsec"},
            "minor": {"value": 2.0, "unit": "arcsec"},
            "positionangle": {"value": 0.0, "unit": "deg"},
        }

    def test_pb_masked_min_and_severe_bowl_ratio(self, tmp_path):
        import numpy as np

        from ms_inspect.tools import image_stats

        img = np.zeros((32, 32, 1, 1), dtype=float)
        # Edge noise spike outside PB (< 0.1): -0.90 Jy must be ignored
        img[2, 2, 0, 0] = -0.90
        # Inside PB (>= 0.1): peak +0.20 Jy, clean bowl -0.05 Jy -> ratio = 0.25
        img[20, 20, 0, 0] = 0.20
        img[22, 22, 0, 0] = -0.05

        pb = np.full((32, 32, 1, 1), 0.02, dtype=float)
        pb[16:, :, :, :] = 0.8

        img_dir = tmp_path / "target.image"
        pb_dir = tmp_path / "target.pb"
        img_dir.mkdir()
        pb_dir.mkdir()

        ia_img = MagicMock()
        ia_img.shape.return_value = list(img.shape)
        ia_img.coordsys.return_value = self._mock_csys(["I"])
        ia_img.statistics.side_effect = [
            {"medabsdevmed": [0.001]},
            {"max": [0.20], "min": [-0.90], "rms": [0.01]},
        ]
        ia_img.getchunk.return_value = img
        ia_img.restoringbeam.return_value = self._beam()

        ia_pb = MagicMock()
        ia_pb.getchunk.return_value = pb

        def fake_open(path):
            cm = MagicMock()
            cm.__enter__.return_value = ia_pb if Path(path).name.endswith(".pb") else ia_img
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res = image_stats.run(str(img_dir), pb_level=0.1)

        assert res["data"]["min_jy"]["value"] == pytest.approx(-0.05)
        assert res["data"]["min_jy"]["flag"] == "COMPLETE"
        assert "target.pb >= 0.1" in res["data"]["min_jy"]["note"]
        assert res["data"]["negative_to_peak_ratio"]["value"] == pytest.approx(0.25)
        assert res["data"]["negative_to_peak_ratio"]["flag"] == "COMPLETE"

    def test_positive_only_image_has_zero_bowl_ratio_and_fallback_without_pb(self, tmp_path):
        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "clean.image"
        img_dir.mkdir()

        ia = MagicMock()
        ia.shape.return_value = [32, 32, 1, 1]
        ia.coordsys.return_value = self._mock_csys(["I"])
        ia.statistics.side_effect = [
            {"medabsdevmed": [0.001]},
            {"max": [0.10], "min": [0.0005], "rms": [0.002]},
        ]
        ia.restoringbeam.return_value = self._beam()

        cm = MagicMock()
        cm.__enter__.return_value = ia
        with patch.object(image_stats, "open_image", return_value=cm):
            res = image_stats.run(str(img_dir))

        assert res["data"]["min_jy"]["value"] == pytest.approx(0.0005)
        assert res["data"]["min_jy"]["flag"] == "COMPLETE"
        assert "whole-image min" in res["data"]["min_jy"]["note"]
        assert res["data"]["negative_to_peak_ratio"]["value"] == pytest.approx(0.0)
        assert res["data"]["negative_to_peak_ratio"]["flag"] == "COMPLETE"

    def test_signed_stokes_marks_negative_to_peak_ratio_unavailable(self, tmp_path):
        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "stokes_q.image"
        img_dir.mkdir()

        ia = MagicMock()
        ia.shape.return_value = [32, 32, 1, 1]
        ia.coordsys.return_value = self._mock_csys(["Q"])
        ia.statistics.side_effect = [
            {"medabsdevmed": [0.001]},
            {"max": [0.002], "min": [-0.050], "rms": [0.002]},
        ]
        ia.restoringbeam.return_value = self._beam()

        cm = MagicMock()
        cm.__enter__.return_value = ia
        with patch.object(image_stats, "open_image", return_value=cm):
            res = image_stats.run(str(img_dir))

        assert res["data"]["min_jy"]["value"] == pytest.approx(-0.050)
        assert res["data"]["min_jy"]["flag"] == "COMPLETE"
        assert res["data"]["negative_to_peak_ratio"]["value"] is None
        assert res["data"]["negative_to_peak_ratio"]["flag"] == "UNAVAILABLE"
        assert "signed Stokes Q" in res["data"]["negative_to_peak_ratio"]["note"]

    def test_iquv_cube_marks_negative_to_peak_ratio_unavailable(self, tmp_path):
        import numpy as np

        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "cube_iquv.image"
        img_dir.mkdir()

        ia = MagicMock()
        ia.shape.return_value = [16, 16, 4, 1]
        ia.coordsys.return_value = self._mock_csys(["I", "Q", "U", "V"])
        ia.statistics.side_effect = [
            {"medabsdevmed": [0.001]},
            {"max": [0.10], "min": [-0.05], "rms": [0.002]},
            {"medabsdevmed": np.array([0.001, 0.001, 0.001, 0.001])},
            {
                "max": np.array([0.10, 0.001, 0.02, 0.0002]),
                "min": np.array([-0.002, -0.05, -0.001, -0.0003]),
            },
        ]
        ia.restoringbeam.return_value = self._beam()

        cm = MagicMock()
        cm.__enter__.return_value = ia
        with patch.object(image_stats, "open_image", return_value=cm):
            res = image_stats.run(str(img_dir))

        assert res["data"]["min_jy"]["value"] == pytest.approx(-0.05)
        assert res["data"]["negative_to_peak_ratio"]["value"] is None
        assert res["data"]["negative_to_peak_ratio"]["flag"] == "UNAVAILABLE"
        assert "multi-Stokes" in res["data"]["negative_to_peak_ratio"]["note"]

    def test_pbcor_uses_sibling_flat_noise_image_for_negative_to_peak_ratio(self, tmp_path):
        import numpy as np

        from ms_inspect.tools import image_stats

        # .pbcor has 10x PB-edge noise spike (-0.04 Jy -> 0.20 ratio on pbcor)
        pbcor = np.zeros((32, 32, 1, 1), dtype=float)
        pbcor[20, 20, 0, 0] = 0.20
        pbcor[17, 17, 0, 0] = -0.04  # at PB=0.12 edge

        # Flat-noise .image has peak 0.20 Jy and real min -0.0018 Jy -> true bowl = 0.009
        flat = np.zeros((32, 32, 1, 1), dtype=float)
        flat[20, 20, 0, 0] = 0.20
        flat[22, 22, 0, 0] = -0.0018

        pb = np.full((32, 32, 1, 1), 0.02, dtype=float)
        pb[16:, :, :, :] = 0.8
        pb[17, 17, 0, 0] = 0.12

        pbcor_dir = tmp_path / "target.image.pbcor"
        flat_dir = tmp_path / "target.image"
        pb_dir = tmp_path / "target.pb"
        for d in (pbcor_dir, flat_dir, pb_dir):
            d.mkdir()

        ia_pbcor = MagicMock()
        ia_pbcor.shape.return_value = list(pbcor.shape)
        ia_pbcor.coordsys.return_value = self._mock_csys(["I"])
        ia_pbcor.statistics.side_effect = [
            {"medabsdevmed": [0.001]},
            {"max": [0.20], "min": [-0.04], "rms": [0.005]},
        ]
        ia_pbcor.getchunk.return_value = pbcor
        ia_pbcor.restoringbeam.return_value = self._beam()

        ia_flat = MagicMock()
        ia_flat.statistics.return_value = {"max": [0.20], "min": [-0.0018]}
        ia_flat.getchunk.return_value = flat

        ia_pb = MagicMock()
        ia_pb.getchunk.return_value = pb

        def fake_open(path):
            name = Path(path).name
            cm = MagicMock()
            if name == "target.pb":
                cm.__enter__.return_value = ia_pb
            elif name == "target.image":
                cm.__enter__.return_value = ia_flat
            else:
                cm.__enter__.return_value = ia_pbcor
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res = image_stats.run(str(pbcor_dir), pb_level=0.1)

        d = res["data"]
        assert d["min_jy"]["value"] == pytest.approx(-0.04)
        assert d["flat_noise_min_jy"]["value"] == pytest.approx(-0.0018)
        assert d["flat_noise_peak_jy"]["value"] == pytest.approx(0.20)
        assert d["negative_to_peak_ratio"]["value"] == pytest.approx(0.009)
        assert "target.image" in d["negative_to_peak_ratio"]["note"]
        assert d["mask_pixels"]["flag"] == "UNAVAILABLE"

    def test_mask_partitioned_residual_stats_separates_in_and_out_of_mask(self, tmp_path):
        import numpy as np

        from ms_inspect.tools import image_stats

        rng = np.random.default_rng(7)
        pb = np.zeros((64, 64, 1, 1), dtype=float)
        pb[16:48, 16:48, 0, 0] = 0.8  # 1024 valid PB pixels

        mask = np.zeros((64, 64, 1, 1), dtype=float)
        mask[28:36, 28:36, 0, 0] = 1.0  # 64 masked pixels (6.25% of PB)

        res_arr = rng.normal(0.0, 0.001, (64, 64, 1, 1))
        # Plant uncleaned inside-mask flux (+0.010 Jy ~ 10 sigma)
        res_arr[30:34, 30:34, 0, 0] = 0.010
        # Plant unmasked outside-mask compact source (+0.008 Jy ~ 8 sigma)
        res_arr[20, 20, 0, 0] = 0.008
        # Plant loud edge outside PB (must be ignored)
        res_arr[0, 0, 0, 0] = 5.0

        pbcor_dir = tmp_path / "src.image.pbcor"
        res_dir = tmp_path / "src.residual"
        pb_dir = tmp_path / "src.pb"
        msk_dir = tmp_path / "src.mask"
        for d in (pbcor_dir, res_dir, pb_dir, msk_dir):
            d.mkdir()

        arrays = {
            "src.residual": res_arr,
            "src.pb": pb,
            "src.mask": mask,
        }

        def fake_open(path):
            ia = MagicMock()
            ia.getchunk.return_value = arrays[Path(path).name]
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            out = image_stats._mask_partitioned_residual_stats(
                str(pbcor_dir), pb_level=0.1, mask_path=None, casa_calls=[], warnings=[]
            )

        assert out["mask_pixels"]["value"] == 64
        assert out["mask_fraction_in_pb"]["value"] == pytest.approx(64 / 1024, rel=1e-4)
        assert 0.0008 < out["residual_out_mask_rms_jy"]["value"] < 0.0012
        assert out["residual_out_mask_peak_jy"]["value"] == pytest.approx(0.008)
        assert 6.5 < out["residual_out_mask_peak_snr"]["value"] < 10.0
        assert out["residual_in_mask_peak_jy"]["value"] == pytest.approx(0.010)
        assert out["residual_in_mask_peak_snr"]["value"] > 8.0
        assert out["residual_in_to_out_rms_ratio"]["value"] > 4.0

    def test_sibling_mask_and_flat_image_mtmfs(self, tmp_path):
        from ms_inspect.tools.image_stats import _sibling_flat_image, _sibling_mask

        pbcor = tmp_path / "wb.image.pbcor.tt0"
        flat = tmp_path / "wb.image.tt0"
        msk = tmp_path / "wb.mask"
        for d in (pbcor, flat, msk):
            d.mkdir()
        assert _sibling_flat_image(str(pbcor)) == flat
        assert _sibling_mask(str(pbcor)) == msk

    def test_pb_masked_peak_ignores_outer_pbcor_edge_spike(self, tmp_path):
        """With pblimit=-0.01 mosaics, PB-divided edge spikes at PB=0.02 must NOT
        corrupt peak_jy / dynamic_range when pb_level=0.1 masks to PB >= 0.1."""
        import numpy as np

        from ms_inspect.tools import image_stats

        rng = np.random.default_rng(11)
        pb = np.full((32, 32, 1, 1), 0.02, dtype=float)
        pb[8:24, 8:24, 0, 0] = 0.8

        pbcor_arr = rng.normal(0.0, 0.001, (32, 32, 1, 1))
        pbcor_arr[16, 16, 0, 0] = 0.50  # true source inside PB >= 0.1
        pbcor_arr[0, 0, 0, 0] = 50.0  # 100x PB-divided noise spike outside PB!

        pbcor_dir = tmp_path / "mosaic.image.pbcor"
        pb_dir = tmp_path / "mosaic.pb"
        pbcor_dir.mkdir()
        pb_dir.mkdir()

        csys = MagicMock()
        csys.stokes.return_value = ["I"]
        csys.findcoordinate.side_effect = lambda kind: (
            {"return": True, "pixel": [2]} if kind == "stokes" else {"return": False, "pixel": []}
        )

        ia_pbcor = MagicMock()
        ia_pbcor.shape.return_value = [32, 32, 1, 1]
        ia_pbcor.coordsys.return_value = csys
        ia_pbcor.getchunk.return_value = pbcor_arr
        ia_pbcor.statistics.side_effect = [
            {"medabsdevmed": [0.001]},
            {"max": [50.0], "min": [-5.0], "rms": [0.5]},
        ]
        ia_pbcor.restoringbeam.return_value = {
            "major": {"value": 3.0, "unit": "arcsec"},
            "minor": {"value": 3.0, "unit": "arcsec"},
            "positionangle": {"value": 0.0, "unit": "deg"},
        }

        ia_pb = MagicMock()
        ia_pb.shape.return_value = [32, 32, 1, 1]
        ia_pb.getchunk.return_value = pb

        def fake_open(path):
            cm = MagicMock()
            cm.__enter__.return_value = ia_pb if Path(path).name.endswith(".pb") else ia_pbcor
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res = image_stats.run(str(pbcor_dir), pb_level=0.1)

        assert res["data"]["peak_jy"]["value"] == pytest.approx(0.50)
        assert res["data"]["dynamic_range"]["value"] < 1000.0

    def test_tt0_pbcor_siblings_and_full_map_outer_pb_residual_detection(self, tmp_path):
        """CASA mtmfs writes .image.tt0.pbcor (as well as .image.pbcor.tt0), and
        _full_residual_peak_stats exposes a 35-sigma outer-PB source even when pb_level=0.1."""
        import numpy as np

        from ms_inspect.tools import image_stats

        pbcor = tmp_path / "mtmfs.image.tt0.pbcor"
        flat = tmp_path / "mtmfs.image.tt0"
        res_dir = tmp_path / "mtmfs.residual.tt0"
        pb_dir = tmp_path / "mtmfs.pb.tt0"
        msk_dir = tmp_path / "mtmfs.mask"
        for d in (pbcor, flat, res_dir, pb_dir, msk_dir):
            d.mkdir()

        assert image_stats._siblings(str(pbcor)) == (res_dir, pb_dir)
        assert image_stats._sibling_flat_image(str(pbcor)) == flat
        assert image_stats._sibling_mask(str(pbcor)) == msk_dir

        rng = np.random.default_rng(13)
        pb = np.zeros((64, 64, 1, 1), dtype=float)
        pb[16:48, 16:48, 0, 0] = 0.8
        pb[4:16, 4:16, 0, 0] = 0.05

        res_arr = rng.normal(0.0, 0.0002, (64, 64, 1, 1))
        res_arr[8, 8, 0, 0] = 0.007

        arrays = {"mtmfs.residual.tt0": res_arr, "mtmfs.pb.tt0": pb}

        def fake_open(path):
            ia = MagicMock()
            ia.getchunk.return_value = arrays[Path(path).name]
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            full = image_stats._full_residual_peak_stats(
                str(pbcor), pb_level=0.1, ref_rms_jy=0.0002, casa_calls=[], warnings=[]
            )

        assert full["residual_full_peak_jy"]["value"] == pytest.approx(0.007)
        assert full["residual_full_peak_snr"]["value"] == pytest.approx(35.0)
        assert full["residual_full_peak_pb"]["value"] == pytest.approx(0.05)
        assert full["residual_outer_pb_peak_jy"]["value"] == pytest.approx(0.007)
        assert full["residual_outer_pb_peak_snr"]["value"] == pytest.approx(35.0)
        assert full["residual_outer_pb_peak_pb"]["value"] == pytest.approx(0.05)

    def test_outer_pb_sky_coords_and_model_positivity_stats(self, tmp_path):
        """ms_image_stats returns J2000 coords for outer-PB peak and programmatic .model positivity."""
        import math

        import numpy as np

        from ms_inspect.tools import image_stats

        pbcor = tmp_path / "mfs.image.tt0.pbcor"
        res_dir = tmp_path / "mfs.residual.tt0"
        pb_dir = tmp_path / "mfs.pb.tt0"
        mod_dir = tmp_path / "mfs.model.tt0"
        for d in (pbcor, res_dir, pb_dir, mod_dir):
            d.mkdir()

        assert image_stats._sibling_model(str(pbcor)) == mod_dir

        pb = np.zeros((32, 32, 1, 1), dtype=float)
        pb[8:24, 8:24, 0, 0] = 0.8
        pb[2:8, 2:8, 0, 0] = 0.045

        res_arr = np.zeros((32, 32, 1, 1), dtype=float)
        res_arr[4, 5, 0, 0] = 0.0055

        mod_arr = np.zeros((32, 32, 1, 1), dtype=float)
        mod_arr[16, 16, 0, 0] = 0.10
        mod_arr[16, 17, 0, 0] = 0.05
        mod_arr[15, 16, 0, 0] = -0.015
        mod_arr[4, 5, 0, 0] = 0.015  # outer PB flux

        arrays = {
            "mfs.residual.tt0": res_arr,
            "mfs.pb.tt0": pb,
            "mfs.model.tt0": mod_arr,
        }

        def fake_open(path):
            ia = MagicMock()
            ia.getchunk.return_value = arrays[Path(path).name]
            csys = MagicMock()
            csys.toworld.return_value = {
                "numeric": [math.radians(52.6092), math.radians(30.0624), 0.0, 1.5e9]
            }
            csys.units.return_value = ["rad", "rad", "", "Hz"]
            ia.coordsys.return_value = csys
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            full = image_stats._full_residual_peak_stats(
                str(pbcor), pb_level=0.1, ref_rms_jy=0.00016, casa_calls=[], warnings=[]
            )
            mod = image_stats._model_positivity_stats(
                str(pbcor), pb_level=0.1, has_signed_stokes=False, casa_calls=[], warnings=[]
            )
            mod_q = image_stats._model_positivity_stats(
                str(pbcor), pb_level=0.1, has_signed_stokes=True, casa_calls=[], warnings=[]
            )

        assert full["residual_outer_pb_peak_ra_deg"]["value"] == pytest.approx(52.6092, abs=1e-4)
        assert full["residual_outer_pb_peak_dec_deg"]["value"] == pytest.approx(30.0624, abs=1e-4)
        assert full["residual_outer_pb_peak_j2000"]["value"] == "J2000 03h30m26.21s +30d03m44.6s"

        assert mod["model_nonzero_pixels"]["value"] == 4
        assert mod["model_neg_pixel_fraction"]["value"] == pytest.approx(0.25)
        assert mod["model_sum_pos_jy"]["value"] == pytest.approx(0.165)
        assert mod["model_sum_neg_jy"]["value"] == pytest.approx(-0.015)
        assert mod["model_neg_to_pos_flux_ratio"]["value"] == pytest.approx(0.015 / 0.165, abs=1e-4)
        assert mod["model_neg_to_pos_peak_ratio"]["value"] == pytest.approx(0.15)
        assert mod["model_outer_pb_flux_frac"]["value"] == pytest.approx(0.015 / 0.18, abs=1e-4)
        assert mod_q["model_neg_to_pos_flux_ratio"]["flag"] == "UNAVAILABLE"

    def test_in_model_residual_ratio_computed_when_mask_absent(self, tmp_path):
        """When .mask is absent (or full-PB usemask='pb'), residual_in_model_rms_ratio
        and residual_in_to_out_rms_ratio fallback expose elevated on-source residuals."""
        import numpy as np

        from ms_inspect.tools import image_stats

        pbcor = tmp_path / "pbpass.image.tt0.pbcor"
        res_dir = tmp_path / "pbpass.residual.tt0"
        pb_dir = tmp_path / "pbpass.pb.tt0"
        mod_dir = tmp_path / "pbpass.model.tt0"
        for d in (pbcor, res_dir, pb_dir, mod_dir):
            d.mkdir()
        # Intentionally no .mask directory on disk.

        rng = np.random.default_rng(7)
        pb = np.zeros((64, 64, 1, 1), dtype=float)
        pb[8:56, 8:56, 0, 0] = 0.8

        res_arr = rng.normal(0.0, 0.0002, (64, 64, 1, 1))
        mod_arr = np.zeros((64, 64, 1, 1), dtype=float)
        # Put a small modeled region with 3x elevated uncleaned residuals.
        mod_arr[28:36, 28:36, 0, 0] = 0.05
        res_arr[28:36, 28:36, 0, 0] = 0.0006

        img_arr = mod_arr + res_arr
        arrays = {
            "pbpass.image.tt0.pbcor": img_arr,
            "pbpass.residual.tt0": res_arr,
            "pbpass.pb.tt0": pb,
            "pbpass.model.tt0": mod_arr,
        }

        def fake_open(path):
            name = Path(path).name
            arr = arrays[name]
            ia = MagicMock()
            ia.getchunk.return_value = arr
            ia.shape.return_value = list(arr.shape)
            ia.statistics.side_effect = lambda robust=False, **kw: (
                {"medabsdevmed": [0.000135]}
                if robust
                else {"max": [float(np.max(arr))], "min": [float(np.min(arr))], "rms": [0.0002]}
            )
            csys = MagicMock()
            csys.stokes.return_value = ["I"]
            ia.coordsys.return_value = csys
            ia.restoringbeam.return_value = {
                "major": {"value": 10.0, "unit": "arcsec"},
                "minor": {"value": 8.0, "unit": "arcsec"},
                "positionangle": {"value": 15.0, "unit": "deg"},
            }
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            out = image_stats.run(str(pbcor), pb_level=0.1)["data"]

        assert out["residual_out_mask_rms_jy"]["value"] is None
        assert out["residual_in_model_rms_ratio"]["value"] > 2.5
        assert out["residual_in_to_out_rms_ratio"]["value"] == pytest.approx(
            out["residual_in_model_rms_ratio"]["value"]
        )
        assert (
            "fallback to residual_in_model_rms_ratio" in out["residual_in_to_out_rms_ratio"]["note"]
        )


class TestEdgePbMaxAndPixelsPerBeamMinor:
    """2-pixel rim edge_pb_max across all planes and min-beam pixels_per_beam_minor."""

    def test_edge_pb_max_reads_2px_rim_when_outer_pixel_zero_padded(self, tmp_path):
        """CASA often zero-pads pixel 0 while pixel 1 holds the clipped PB (e.g. 0.7443)."""
        import numpy as np

        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "mosaic.image.tt0.pbcor"
        pb_dir = tmp_path / "mosaic.pb.tt0"
        img_dir.mkdir()
        pb_dir.mkdir()

        pb = np.zeros((32, 32, 1, 1), dtype=float)
        # Interior PB is 0.95 (must NOT count as edge!)
        pb[4:28, 4:28, 0, 0] = 0.95
        # Pixel 0 is zero-padded (and NaN at one corner), pixel 1 holds 0.7443
        pb[0, 0, 0, 0] = np.nan
        pb[1, 16, 0, 0] = 0.7443

        def fake_open(path):
            ia = MagicMock()
            ia.getchunk.return_value = pb
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res = image_stats._edge_pb_max(str(img_dir), [], [])

        assert res["flag"] == "COMPLETE"
        assert res["value"] == pytest.approx(0.7443)

    def test_edge_pb_max_checks_all_spectral_planes(self, tmp_path):
        """Lowest-frequency spectral plane may have the widest PB; check across all planes."""
        import numpy as np

        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "cube.image.pbcor"
        pb_dir = tmp_path / "cube.pb"
        img_dir.mkdir()
        pb_dir.mkdir()

        # Shape [32, 32, 1, 3]: chan 0 & 1 have small border PB, chan 2 has 0.345 at y=-2
        pb = np.zeros((32, 32, 1, 3), dtype=float)
        pb[5:27, 5:27, :, :] = 0.9
        pb[0, :, 0, 0] = 0.01
        pb[:, -2, 0, 2] = 0.345

        def fake_open(path):
            ia = MagicMock()
            ia.getchunk.return_value = pb
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res = image_stats._edge_pb_max(str(img_dir), [], [])

        assert res["flag"] == "COMPLETE"
        assert res["value"] == pytest.approx(0.345)

    def test_edge_pb_max_missing_pb_returns_unavailable(self, tmp_path):
        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "no_pb.image"
        img_dir.mkdir()
        res = image_stats._edge_pb_max(str(img_dir), [], [])
        assert res["flag"] == "UNAVAILABLE"
        assert res["value"] is None

    def test_pixels_per_beam_minor_uses_min_beam_across_all_planes_and_max_cdelt(self, tmp_path):
        """Multi-beam cube must use min(beam_minor_arcsec) across all planes / max(|cdelt_x|, |cdelt_y|)."""
        import math

        import numpy as np

        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "iquv_cube.image"
        pb_dir = tmp_path / "iquv_cube.pb"
        img_dir.mkdir()
        pb_dir.mkdir()

        # 3-channel ascending-frequency cube: chan 0 has 14" minor, chan 2 has 7.0" minor!
        # Rectangular pixel size: cdelt_x = -2.0", cdelt_y = +2.5" -> max = 2.5" -> 7.0 / 2.5 = 2.8
        multi_beam = {
            "nChannels": 3,
            "nStokes": 2,
            "beams": {
                "*0": {
                    "*0": {
                        "major": {"value": 20.0, "unit": "arcsec"},
                        "minor": {"value": 14.0, "unit": "arcsec"},
                        "positionangle": {"value": 10.0, "unit": "deg"},
                    },
                    "*1": {
                        "major": {"value": 20.0, "unit": "arcsec"},
                        "minor": {"value": 14.0, "unit": "arcsec"},
                        "positionangle": {"value": 10.0, "unit": "deg"},
                    },
                },
                "*1": {
                    "*0": {
                        "major": {"value": 15.0, "unit": "arcsec"},
                        "minor": {"value": 10.0, "unit": "arcsec"},
                        "positionangle": {"value": 10.0, "unit": "deg"},
                    },
                },
                "*2": {
                    "*0": {
                        "major": {"value": 10.5, "unit": "arcsec"},
                        "minor": {"value": 7.0, "unit": "arcsec"},
                        "positionangle": {"value": 10.0, "unit": "deg"},
                    },
                },
            },
        }

        pb = np.zeros((16, 16, 1, 3), dtype=float)
        pb[4:12, 4:12, :, :] = 0.8
        pb[1, 8, 0, 2] = 0.125

        cube = np.zeros((16, 16, 1, 3), dtype=float)
        cube[8, 8, 0, :] = 0.05

        csys = MagicMock()
        csys.stokes.return_value = ["I"]
        csys.findcoordinate.side_effect = lambda kind: (
            {"return": True, "pixel": [3]} if kind == "spectral" else {"return": False, "pixel": []}
        )
        csys.increment.return_value = {
            "numeric": np.array(
                [
                    -math.radians(2.0 / 3600.0),
                    math.radians(2.5 / 3600.0),
                    1.0,
                    6.4e7,
                ]
            )
        }
        csys.units.return_value = ["rad", "rad", "", "Hz"]

        ia_img = MagicMock()
        ia_img.shape.return_value = list(cube.shape)
        ia_img.coordsys.return_value = csys
        ia_img.getchunk.return_value = cube
        ia_img.statistics.side_effect = [
            {"medabsdevmed": [0.001]},
            {"max": [0.05], "min": [-0.002], "rms": [0.002]},
        ]
        ia_img.restoringbeam.return_value = multi_beam

        ia_pb = MagicMock()
        ia_pb.shape.return_value = list(pb.shape)
        ia_pb.getchunk.return_value = pb

        def fake_open(path):
            cm = MagicMock()
            cm.__enter__.return_value = ia_pb if Path(path).name.endswith(".pb") else ia_img
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res = image_stats.run(str(img_dir))

        d = res["data"]
        assert d["beam_minor_arcsec"]["value"] == pytest.approx(14.0)
        assert d["pixels_per_beam_minor"]["flag"] == "COMPLETE"
        assert d["pixels_per_beam_minor"]["value"] == pytest.approx(7.0 / 2.5, abs=1e-3)
        assert d["edge_pb_max"]["flag"] == "COMPLETE"
        assert d["edge_pb_max"]["value"] == pytest.approx(0.125)
        csys.done.assert_called()

    def test_edge_pb_max_uses_blc_trc_border_slab_reads_when_supported(self, tmp_path):
        """When ia.shape() and ia.getchunk(blc=..., trc=...) are supported, _edge_pb_max reads
        only the 4 outer 2-pixel border slabs and never loads the full interior cube."""
        import numpy as np

        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "bigcube.image.pbcor"
        pb_dir = tmp_path / "bigcube.pb"
        img_dir.mkdir()
        pb_dir.mkdir()

        pb = np.zeros((32, 24, 2, 3), dtype=float)
        # Huge interior value must never be read or returned
        pb[4:28, 4:20, :, :] = 0.99
        # Put edge max on top 2-pixel slab at y=22 (ny-2) in chan 2, stokes 1
        pb[10, 22, 1, 2] = 0.4125
        # Put a smaller value on left 2-pixel slab at x=1
        pb[1, 12, 0, 0] = 0.25

        slab_calls: list[tuple[list[int], list[int]]] = []

        class _SlabOnlyImage:
            def shape(self):
                return list(pb.shape)

            def getchunk(self, blc=None, trc=None):
                if blc is None or trc is None:
                    raise AssertionError("full-cube getchunk() must not be called")
                slab_calls.append((list(blc), list(trc)))
                slices = tuple(slice(b, t + 1) for b, t in zip(blc, trc, strict=True))
                return pb[slices]

        def fake_open(_path):
            cm = MagicMock()
            cm.__enter__.return_value = _SlabOnlyImage()
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res = image_stats._edge_pb_max(str(img_dir), [], [])

        assert len(slab_calls) == 4
        assert res["flag"] == "COMPLETE"
        assert res["value"] == pytest.approx(0.4125)


class TestMultiStokesResidualStats:
    def test_iquv_scalar_residuals_slice_stokes_i_and_expose_per_plane_residual_rms(self, tmp_path):
        """Multi-Stokes IQUV scalar residual metrics must slice Stokes I instead of pooling
        quiet Q/U/V planes into the MAD denominator, while planes[] carries per-Stokes residual_rms_jy."""
        import numpy as np

        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "src_iquv.image.pbcor"
        res_dir = tmp_path / "src_iquv.residual"
        pb_dir = tmp_path / "src_iquv.pb"
        msk_dir = tmp_path / "src_iquv.mask"
        mod_dir = tmp_path / "src_iquv.model"
        for d in (img_dir, res_dir, pb_dir, msk_dir, mod_dir):
            d.mkdir()

        rng = np.random.default_rng(12345)
        # Put Stokes I at index 1 (['Q', 'I', 'U', 'V']) to verify non-zero Stokes-I index handling.
        stokes_names = ["Q", "I", "U", "V"]
        shape = (40, 40, 4, 1)
        res_arr = np.zeros(shape, dtype=float)
        res_arr[:, :, 0, 0] = rng.normal(0.0, 5.0e-5, size=(40, 40))  # Q quiet
        res_arr[:, :, 1, 0] = rng.normal(0.0, 5.0e-4, size=(40, 40))  # I 10x noisier
        res_arr[:, :, 2, 0] = rng.normal(0.0, 5.0e-5, size=(40, 40))  # U quiet
        res_arr[:, :, 3, 0] = rng.normal(0.0, 5.0e-5, size=(40, 40))  # V quiet

        # Outer-PB pixel in Stokes I at (2, 2) with 2.0 mJy (~4 sigma in Stokes I, ~35 sigma if pooled)
        res_arr[2, 2, 1, 0] = 0.0020
        # Also put a huge fake outer-PB value in Stokes V that must be ignored by Stokes-I scalar check
        res_arr[3, 3, 3, 0] = 0.050

        pb_arr = np.full(shape, 0.8, dtype=float)
        pb_arr[:5, :5, :, :] = 0.05  # outer PB region (0 < PB < 0.1)

        msk_arr = np.zeros(shape, dtype=float)
        msk_arr[15:25, 15:25, :, :] = 1.0

        mod_arr = np.zeros(shape, dtype=float)
        mod_arr[18:22, 18:22, 1, 0] = 0.05

        img_arr = res_arr.copy()
        img_arr[20, 20, 1, 0] = 0.15  # Stokes I peak
        img_arr[20, 20, 0, 0] = -0.003  # Stokes Q negative peak

        toworld_pixels: list[list[float]] = []

        def _make_csys():
            csys = MagicMock()
            csys.stokes.return_value = stokes_names

            def _findcoord(kind):
                if kind == "stokes":
                    return {"return": True, "pixel": [2]}
                if kind == "spectral":
                    return {"return": True, "pixel": [3]}
                return {"return": False}

            csys.findcoordinate.side_effect = _findcoord

            def _toworld(pix, fmt="n"):
                toworld_pixels.append(list(pix))
                return {"numeric": [0.5, -0.2, 0.0, 1.5e9]}

            csys.toworld.side_effect = _toworld
            return csys

        arrays = {
            "src_iquv.image.pbcor": img_arr,
            "src_iquv.residual": res_arr,
            "src_iquv.pb": pb_arr,
            "src_iquv.mask": msk_arr,
            "src_iquv.model": mod_arr,
        }

        def fake_open(path):
            arr = arrays[Path(path).name]
            ia = MagicMock()
            ia.shape.return_value = list(arr.shape)
            ia.getchunk.return_value = arr
            ia.coordsys.return_value = _make_csys()
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res_rms, region, why = image_stats._residual_rms(str(img_dir), 0.1, [])
            assert why is None
            assert region["stokes"] == "I"
            assert 4.0e-4 < res_rms < 6.0e-4

            mask_st = image_stats._mask_partitioned_residual_stats(str(img_dir), 0.1, None, [], [])
            out_rms = mask_st["residual_out_mask_rms_jy"]["value"]
            assert 4.0e-4 < out_rms < 6.0e-4
            assert "(Stokes I plane)" in mask_st["residual_out_mask_rms_jy"]["note"]
            assert 0.5 < mask_st["residual_in_to_out_rms_ratio"]["value"] < 1.6

            full_st = image_stats._full_residual_peak_stats(str(img_dir), 0.1, out_rms, [], [])
            assert full_st["residual_outer_pb_peak_jy"]["value"] == pytest.approx(0.0020)
            assert 3.0 < full_st["residual_outer_pb_peak_snr"]["value"] < 5.5
            assert "(Stokes I plane)" in full_st["residual_outer_pb_peak_jy"]["note"]
            assert toworld_pixels and toworld_pixels[-1][2] == 1.0

            in_mod = image_stats._in_model_residual_stats(str(img_dir), 0.1, out_rms, [], [])
            assert 0.4 < in_mod["residual_in_model_rms_ratio"]["value"] < 2.0
            assert "(Stokes I plane)" in in_mod["residual_in_model_rms_jy"]["note"]

            with fake_open(str(img_dir)) as ia_img:
                planes = image_stats._per_plane_stats(
                    ia_img, [], [], image_path=str(img_dir), pb_level=0.1
                )
            assert planes is not None and len(planes) == 4
            by_st = {p["stokes"]: p for p in planes}
            assert 4.0e-4 < by_st["I"]["residual_rms_jy"] < 6.0e-4
            for st_key in ("Q", "U", "V"):
                assert 3.5e-5 < by_st[st_key]["residual_rms_jy"] < 6.5e-5

    def test_freq_first_axis_order_and_transposed_mask_rejected(self, tmp_path):
        """[RA, Dec, Freq, Stokes] (32, 32, 3, 4) with 1-Stokes PB/mask slices Stokes I cleanly,
        while a transposed (32, 32, 3, 1) mask against (32, 32, 4, 3) residual is rejected."""
        import numpy as np

        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "cube_fs.image.pbcor"
        res_dir = tmp_path / "cube_fs.residual"
        pb_dir = tmp_path / "cube_fs.pb"
        msk_dir = tmp_path / "cube_fs.mask"
        for d in (img_dir, res_dir, pb_dir, msk_dir):
            d.mkdir()

        rng = np.random.default_rng(7)
        res_fs = np.zeros((32, 32, 3, 4), dtype=float)
        res_fs[:, :, :, 0] = rng.normal(0.0, 4.0e-4, size=(32, 32, 3))  # Stokes I on axis 3
        res_fs[:, :, :, 1:] = rng.normal(0.0, 4.0e-5, size=(32, 32, 3, 3))  # Q, U, V quiet
        pb_1st = np.full((32, 32, 3, 1), 0.7, dtype=float)
        msk_1st = np.zeros((32, 32, 3, 1), dtype=float)
        msk_1st[12:20, 12:20, :, :] = 1.0

        csys_list: list[MagicMock] = []

        def _make_csys(stokes_axis: int, spec_axis: int):
            csys = MagicMock()
            csys.stokes.return_value = ["I", "Q", "U", "V"]

            def _findcoord(kind):
                if kind == "stokes":
                    return {"return": True, "pixel": [stokes_axis]}
                if kind == "spectral":
                    return {"return": True, "pixel": [spec_axis]}
                return {"return": False}

            csys.findcoordinate.side_effect = _findcoord
            csys_list.append(csys)
            return csys

        arrays_fs = {
            "cube_fs.residual": res_fs,
            "cube_fs.pb": pb_1st,
            "cube_fs.mask": msk_1st,
        }

        def fake_open_fs(path):
            arr = arrays_fs[Path(path).name]
            ia = MagicMock()
            ia.shape.return_value = list(arr.shape)
            ia.getchunk.return_value = arr
            ia.coordsys.side_effect = lambda: _make_csys(stokes_axis=3, spec_axis=2)
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open_fs):
            res_rms, region, why = image_stats._residual_rms(str(img_dir), 0.1, [])
            assert why is None
            assert region["stokes"] == "I"
            assert 3.0e-4 < res_rms < 5.0e-4

            mask_st = image_stats._mask_partitioned_residual_stats(str(img_dir), 0.1, None, [], [])
            assert 3.0e-4 < mask_st["residual_out_mask_rms_jy"]["value"] < 5.0e-4

        assert csys_list and all(c.done.called for c in csys_list)

        # Transposed mask (32, 32, 3, 1) against [RA, Dec, Stokes, Freq] residual (32, 32, 4, 3):
        # must fail _broadcast_pb with original disk shapes instead of slicing channel 0.
        res_sf = np.zeros((32, 32, 4, 3), dtype=float)
        pb_sf = np.full((32, 32, 1, 3), 0.7, dtype=float)
        arrays_bad = {
            "cube_fs.residual": res_sf,
            "cube_fs.pb": pb_sf,
            "cube_fs.mask": msk_1st,
        }

        def fake_open_bad(path):
            arr = arrays_bad[Path(path).name]
            ia = MagicMock()
            ia.shape.return_value = list(arr.shape)
            ia.getchunk.return_value = arr
            ia.coordsys.side_effect = lambda: _make_csys(stokes_axis=2, spec_axis=3)
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        warns: list[str] = []
        with patch.object(image_stats, "open_image", side_effect=fake_open_bad):
            bad = image_stats._mask_partitioned_residual_stats(str(img_dir), 0.1, None, [], warns)
        assert bad["residual_out_mask_rms_jy"]["flag"] == "UNAVAILABLE"
        assert "(32, 32, 4, 3)" in bad["residual_out_mask_rms_jy"]["note"]
        assert "(32, 32, 3, 1)" in bad["residual_out_mask_rms_jy"]["note"]

    def test_run_iv_uses_stokes_i_peak_for_residual_dr_and_qu_preserves_negative_peak(
        self, tmp_path
    ):
        """run() uses Stokes I peak for residual_dynamic_range even if Stokes V has a larger
        inner-PB spike, and preserves negative peaks on all-signed QU multi-Stokes images."""
        import numpy as np

        from ms_inspect.tools import image_stats

        rng = np.random.default_rng(99)

        # --- Case A: IV image where V has a larger spike (0.20) than I (0.04) ---
        iv_img = tmp_path / "iv.image.pbcor"
        iv_flat = tmp_path / "iv.image"
        iv_res = tmp_path / "iv.residual"
        iv_pb = tmp_path / "iv.pb"
        for d in (iv_img, iv_flat, iv_res, iv_pb):
            d.mkdir()

        flat_iv = np.zeros((24, 24, 2, 1), dtype=float)
        flat_iv[:, :, 0, 0] = rng.normal(0.0, 1.0e-3, size=(24, 24))
        flat_iv[:, :, 1, 0] = rng.normal(0.0, 1.0e-4, size=(24, 24))
        flat_iv[12, 12, 0, 0] = 0.040  # Stokes I flat-noise peak = 40 mJy
        flat_iv[10, 10, 1, 0] = 0.200  # Larger Stokes V spike = 200 mJy

        res_iv = np.zeros((24, 24, 2, 1), dtype=float)
        res_iv[:, :, 0, 0] = rng.normal(0.0, 1.0e-3, size=(24, 24))  # I residual ~1 mJy
        res_iv[:, :, 1, 0] = rng.normal(0.0, 1.0e-4, size=(24, 24))  # V residual ~0.1 mJy
        pb_iv = np.full((24, 24, 1, 1), 0.8, dtype=float)
        img_iv = flat_iv / pb_iv

        beam = {
            "major": {"value": 10.0, "unit": "arcsec"},
            "minor": {"value": 8.0, "unit": "arcsec"},
            "positionangle": {"value": 0.0, "unit": "deg"},
        }
        iv_csys_list: list[MagicMock] = []

        def _make_csys_stokes(names: list[str]):
            csys = MagicMock()
            csys.stokes.return_value = names
            csys.increment.return_value = {"numeric": [-1e-5, 1e-5, 1.0, 1e6]}
            csys.units.return_value = ["rad", "rad", "", "Hz"]

            def _findcoord(kind):
                if kind == "stokes":
                    return {"return": True, "pixel": [2]}
                if kind == "spectral":
                    return {"return": True, "pixel": [3]}
                return {"return": False}

            csys.findcoordinate.side_effect = _findcoord
            iv_csys_list.append(csys)
            return csys

        iv_arrays = {
            "iv.image.pbcor": img_iv,
            "iv.image": flat_iv,
            "iv.residual": res_iv,
            "iv.pb": pb_iv,
        }

        def fake_open_iv(path):
            name = Path(path).name
            arr = iv_arrays[name]
            ia = MagicMock()
            ia.shape.return_value = list(arr.shape)
            ia.getchunk.return_value = arr
            ia.coordsys.side_effect = lambda: _make_csys_stokes(["I", "V"])
            ia.restoringbeam.return_value = beam
            if name == "iv.image":
                ia.statistics.return_value = {
                    "max": [float(np.max(arr))],
                    "min": [float(np.min(arr))],
                }
            else:
                ia.statistics.side_effect = [
                    {"medabsdevmed": [0.0005]},
                    {"max": [float(np.max(arr))], "min": [float(np.min(arr))], "rms": [0.002]},
                ]
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open_iv):
            out_iv = image_stats.run(str(iv_img), pb_level=0.1)

        d_iv = out_iv["data"]
        assert 7.0e-4 < d_iv["residual_rms_jy"]["value"] < 1.3e-3
        # Must divide Stokes I flat-noise peak (~0.04) by Stokes I residual RMS (~0.001) -> DR ~40, NOT ~200
        assert 25.0 < d_iv["residual_dynamic_range"]["value"] < 60.0
        assert (
            d_iv["residual_dynamic_range"]["note"]
            == "Stokes I flat_noise_peak_jy / residual_rms_jy"
        )
        assert iv_csys_list and all(c.done.called for c in iv_csys_list)

        # --- Case B: All-signed QU image (no Stokes I) with negative Q = -50 mJy ---
        qu_img = tmp_path / "qu.image.pbcor"
        qu_pb = tmp_path / "qu.pb"
        qu_img.mkdir()
        qu_pb.mkdir()

        img_qu = np.zeros((24, 24, 2, 1), dtype=float)
        img_qu[:, :, 0, 0] = rng.normal(0.0, 5.0e-4, size=(24, 24))
        img_qu[:, :, 1, 0] = rng.normal(0.0, 5.0e-4, size=(24, 24))
        img_qu[12, 12, 0, 0] = -0.050  # Dominant negative Q signal
        pb_qu = np.full((24, 24, 1, 1), 0.8, dtype=float)

        qu_arrays = {"qu.image.pbcor": img_qu, "qu.pb": pb_qu}

        def fake_open_qu(path):
            arr = qu_arrays[Path(path).name]
            ia = MagicMock()
            ia.shape.return_value = list(arr.shape)
            ia.getchunk.return_value = arr
            ia.coordsys.side_effect = lambda: _make_csys_stokes(["Q", "U"])
            ia.restoringbeam.return_value = beam
            ia.statistics.side_effect = [
                {"medabsdevmed": [0.0005]},
                {"max": [0.0015], "min": [-0.050], "rms": [0.001]},
            ]
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open_qu):
            out_qu = image_stats.run(str(qu_img), pb_level=0.1)

        d_qu = out_qu["data"]
        assert d_qu["peak_jy"]["value"] == pytest.approx(-0.050)
        assert d_qu["detection"]["value"] == "detection"
        assert d_qu["negative_to_peak_ratio"]["flag"] == "UNAVAILABLE"
        assert "multi-Stokes" in d_qu["negative_to_peak_ratio"]["note"]

    def test_iquv_per_plane_flat_noise_avoids_pbcor_edge_amplification(self, tmp_path):
        """Pure Gaussian Stokes V noise on .image.pbcor gets 1/PB edge amplification
        (DR > 10), while flat_noise_dynamic_range from sibling .image stays near ~3-4."""
        import numpy as np

        from ms_inspect.tools import image_stats

        pbcor_dir = tmp_path / "vtest.image.pbcor"
        flat_dir = tmp_path / "vtest.image"
        pb_dir = tmp_path / "vtest.pb"
        for d in (pbcor_dir, flat_dir, pb_dir):
            d.mkdir()

        rng = np.random.default_rng(7)
        shape = (40, 40, 4, 1)
        flat_arr = rng.normal(0.0, 1.0e-4, size=shape)
        flat_arr[20, 20, 0, 0] = 0.05  # Stokes I signal
        # Radial PB tapering from 1.0 at center to 0.1 at corner
        yy, xx = np.mgrid[:40, :40]
        r = np.hypot(yy - 20.0, xx - 20.0)
        pb_2d = np.clip(1.0 - 0.9 * (r / r.max()), 0.10, 1.0)
        pb_arr = np.broadcast_to(pb_2d[:, :, None, None], shape).copy()
        # Inject a 2.5-sigma thermal noise sample at the PB=0.10 corner in Stokes V
        flat_arr[0, 0, 3, 0] = 2.5e-4
        pbcor_arr = flat_arr / pb_arr  # At (0,0), 2.5e-4 / 0.10 = 2.5e-3 (10x!)

        def _csys():
            c = MagicMock()
            c.stokes.return_value = ["I", "Q", "U", "V"]
            c.findcoordinate.side_effect = lambda k: (
                {"return": True, "pixel": [2]}
                if k == "stokes"
                else ({"return": True, "pixel": [3]} if k == "spectral" else {"return": False})
            )
            return c

        arrays = {
            "vtest.image.pbcor": pbcor_arr,
            "vtest.image": flat_arr,
            "vtest.pb": pb_arr,
        }

        def fake_open(path):
            arr = arrays[Path(path).name]
            ia = MagicMock()
            ia.shape.return_value = list(arr.shape)
            ia.getchunk.return_value = arr
            ia.coordsys.side_effect = _csys
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with (
            patch.object(image_stats, "open_image", side_effect=fake_open),
            fake_open(str(pbcor_dir)) as ia_pbcor,
        ):
            planes = image_stats._per_plane_stats(
                ia_pbcor, [], [], image_path=str(pbcor_dir), pb_level=0.1
            )

        by_stokes = {p["stokes"]: p for p in planes}
        v_plane = by_stokes["V"]
        # PB-corrected V DR is inflated by 1/PB edge noise (> 10),
        # while flat-noise V DR stays cleanly below 5.
        assert v_plane["dynamic_range"] > 10.0
        assert v_plane["flat_noise_dynamic_range"] < 5.0
        assert abs(v_plane["flat_noise_peak_jy"]) < 5.0e-4


def _mock_beam() -> dict:
    return {
        "major": {"value": 3.0, "unit": "arcsec"},
        "minor": {"value": 2.5, "unit": "arcsec"},
        "positionangle": {"value": 10.0, "unit": "deg"},
    }


def _mock_csys_for(stokes_names: list[str], stokes_axis: int = 2, spec_axis: int = 3) -> MagicMock:
    csys = MagicMock()
    csys.stokes.return_value = stokes_names
    csys.increment.return_value = {"numeric": [-1e-5, 1e-5, 1.0, 1e6]}
    csys.units.return_value = ["rad", "rad", "", "Hz"]

    def _find(kind: str):
        if kind == "stokes":
            return {"return": True, "pixel": [stokes_axis]}
        if kind == "spectral":
            return {"return": True, "pixel": [spec_axis]}
        return {"return": False, "pixel": []}

    csys.findcoordinate.side_effect = _find
    return csys


class TestPbcorDetectionAndMissingFlatSibling:
    """PB-corrected inputs never mislabel .pbcor values as flat_noise_* when sibling .image is absent."""

    def test_is_pbcor_image_and_sibling_flat_image_naming(self, tmp_path):
        from ms_inspect.tools.image_stats import _is_pbcor_image, _sibling_flat_image

        for name in (
            "target.image.pbcor",
            "target.image.pbcor.tt0",
            "target.image.tt0.pbcor",
            "target.image.pbcor.tt1",
            "target.pbcor",
            "target.pbcor.tt0",
            "target.image.PBCOR",
        ):
            assert _is_pbcor_image(f"/data/{name}") is True

        for name in (
            "",
            "/data/target.image",
            "/data/target.image.tt0",
            "/data/run1.pbcor.image",
            "/data/src.pbcor.v2.image",
            "/data/test_pbcor.image",
            "/dir.pbcor/target.image",
        ):
            assert _is_pbcor_image(name) is False

        # Case-insensitive sibling resolution symmetry
        upper_pbcor = tmp_path / "src.IMAGE.PBCOR"
        flat = tmp_path / "src.image"
        upper_pbcor.mkdir()
        flat.mkdir()
        assert _sibling_flat_image(str(upper_pbcor)) == flat

        # Flat-noise image with ".pbcor." in stem is NOT misclassified as PB-corrected
        import numpy as np

        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "run1.pbcor.image"
        pb_dir = tmp_path / "run1.pbcor.pb"
        img_dir.mkdir()
        pb_dir.mkdir()

        arr = np.zeros((16, 16, 1, 1), dtype=float)
        arr[8, 8, 0, 0] = 0.20
        arr[9, 9, 0, 0] = -0.002
        pb = np.full((16, 16, 1, 1), 0.8, dtype=float)

        def fake_open(path):
            a = pb if Path(path).name.endswith(".pb") else arr
            ia = MagicMock()
            ia.shape.return_value = list(a.shape)
            ia.getchunk.return_value = a
            ia.coordsys.side_effect = lambda: _mock_csys_for(["I"])
            ia.restoringbeam.return_value = _mock_beam()
            ia.statistics.side_effect = [
                {"medabsdevmed": [0.001]},
                {"max": [0.20], "min": [-0.002], "rms": [0.002]},
            ]
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res = image_stats.run(str(img_dir), pb_level=0.1)

        assert res["data"]["flat_noise_peak_jy"]["flag"] == "COMPLETE"
        assert res["data"]["flat_noise_peak_jy"]["value"] == pytest.approx(0.20)
        assert res["data"]["negative_to_peak_ratio"]["flag"] == "COMPLETE"
        assert res["data"]["negative_to_peak_ratio"]["value"] == pytest.approx(0.01)

    @pytest.mark.parametrize(
        "img_name,pb_name",
        [
            ("target.image.pbcor", "target.pb"),
            ("target.image.pbcor.tt0", "target.pb.tt0"),
            ("target.image.tt0.pbcor", "target.pb.tt0"),
        ],
    )
    def test_pbcor_without_sibling_flat_image_marks_flat_noise_and_bowl_unavailable(
        self, tmp_path, img_name, pb_name
    ):
        import numpy as np

        from ms_inspect.tools import image_stats

        img = np.zeros((32, 32, 1, 1), dtype=float)
        img[20, 20, 0, 0] = 0.20
        img[17, 17, 0, 0] = -0.05  # PB-amplified edge negative inside PB >= 0.1
        pb = np.full((32, 32, 1, 1), 0.02, dtype=float)
        pb[16:, :, :, :] = 0.8
        pb[17, 17, 0, 0] = 0.12

        img_dir = tmp_path / img_name
        pb_dir = tmp_path / pb_name
        img_dir.mkdir()
        pb_dir.mkdir()

        def fake_open(path):
            is_pb = Path(path).name == pb_name
            a = pb if is_pb else img
            ia = MagicMock()
            ia.shape.return_value = list(a.shape)
            ia.getchunk.return_value = a
            ia.coordsys.side_effect = lambda: _mock_csys_for(["I"])
            ia.restoringbeam.return_value = _mock_beam()
            ia.statistics.side_effect = [
                {"medabsdevmed": [0.001]},
                {"max": [0.20], "min": [-0.05], "rms": [0.005]},
            ]
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res = image_stats.run(str(img_dir), pb_level=0.1)

        d = res["data"]
        assert d["peak_jy"]["flag"] == "COMPLETE"
        assert d["peak_jy"]["value"] == pytest.approx(0.20)
        assert d["min_jy"]["flag"] == "COMPLETE"
        assert d["min_jy"]["value"] == pytest.approx(-0.05)
        assert d["flat_noise_peak_jy"]["value"] is None
        assert d["flat_noise_peak_jy"]["flag"] == "UNAVAILABLE"
        assert d["flat_noise_min_jy"]["value"] is None
        assert d["flat_noise_min_jy"]["flag"] == "UNAVAILABLE"
        assert d["negative_to_peak_ratio"]["value"] is None
        assert d["negative_to_peak_ratio"]["flag"] == "UNAVAILABLE"
        assert any("flat-noise" in w for w in res["warnings"])

    def test_pbcor_iquv_with_pb_without_sibling_flat_image_sets_per_plane_flat_noise_none(
        self, tmp_path
    ):
        import numpy as np

        from ms_inspect.tools import image_stats

        rng = np.random.default_rng(17)
        shape = (24, 24, 4, 1)
        pbcor_arr = rng.normal(0.0, 0.001, shape)
        pbcor_arr[12, 12, 0, 0] = 0.25
        pb_arr = np.full((24, 24, 1, 1), 0.7, dtype=float)

        pbcor_dir = tmp_path / "cube.image.pbcor"
        pb_dir = tmp_path / "cube.pb"
        pbcor_dir.mkdir()
        pb_dir.mkdir()

        def fake_open(path):
            a = pb_arr if Path(path).name.endswith(".pb") else pbcor_arr
            ia = MagicMock()
            ia.shape.return_value = list(a.shape)
            ia.getchunk.return_value = a
            ia.coordsys.side_effect = lambda: _mock_csys_for(["I", "Q", "U", "V"])
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        warns: list[str] = []
        with (
            patch.object(image_stats, "open_image", side_effect=fake_open),
            fake_open(str(pbcor_dir)) as ia_pbcor,
        ):
            planes = image_stats._per_plane_stats(
                ia_pbcor, [], warns, image_path=str(pbcor_dir), pb_level=0.1
            )

        assert planes is not None and len(planes) == 4
        for p in planes:
            assert p["rms_jy"] is not None
            assert p["peak_jy"] is not None
            assert p["flat_noise_rms_jy"] is None
            assert p["flat_noise_peak_jy"] is None
            assert p["flat_noise_dynamic_range"] is None
        assert any("flat-noise" in w for w in warns)

    def test_pbcor_no_pb_fallback_and_corrupt_sibling_flat_image(self, tmp_path):
        import numpy as np

        from ms_inspect.tools import image_stats

        # 1) _per_plane_stats no-PB fallback on .pbcor emits None + warning
        pbcor_dir = tmp_path / "nopb.image.pbcor"
        pbcor_dir.mkdir()
        ia_cube = MagicMock()
        ia_cube.shape.return_value = [16, 16, 2, 1]
        ia_cube.coordsys.side_effect = lambda: _mock_csys_for(["I", "Q"])
        ia_cube.statistics.side_effect = [
            {"medabsdevmed": np.array([0.001, 0.001])},
            {"max": np.array([0.1, 0.002]), "min": np.array([-0.01, -0.04])},
        ]
        warns: list[str] = []
        planes = image_stats._per_plane_stats(ia_cube, [], warns, image_path=str(pbcor_dir))
        assert planes is not None
        assert all(p["flat_noise_rms_jy"] is None for p in planes)
        assert all(p["flat_noise_peak_jy"] is None for p in planes)
        assert all(p["flat_noise_dynamic_range"] is None for p in planes)
        assert any("flat_noise_*" in w for w in warns)

        # 2) Corrupt sibling .image on .pbcor input does NOT fall back to .pbcor extrema
        corrupt_pbcor = tmp_path / "corrupt.image.pbcor"
        corrupt_flat = tmp_path / "corrupt.image"
        corrupt_pb = tmp_path / "corrupt.pb"
        for d in (corrupt_pbcor, corrupt_flat, corrupt_pb):
            d.mkdir()

        img = np.zeros((16, 16, 1, 1), dtype=float)
        img[8, 8, 0, 0] = 0.25
        img[2, 2, 0, 0] = -0.10
        pb = np.full((16, 16, 1, 1), 0.5, dtype=float)

        def fake_open(path):
            name = Path(path).name
            if name == "corrupt.image":
                raise RuntimeError("corrupt flat-noise image table")
            a = pb if name == "corrupt.pb" else img
            ia = MagicMock()
            ia.shape.return_value = list(a.shape)
            ia.getchunk.return_value = a
            ia.coordsys.side_effect = lambda: _mock_csys_for(["I"])
            ia.restoringbeam.return_value = _mock_beam()
            ia.statistics.side_effect = [
                {"medabsdevmed": [0.001]},
                {"max": [0.25], "min": [-0.10], "rms": [0.005]},
            ]
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res = image_stats.run(str(corrupt_pbcor), pb_level=0.1)

        d = res["data"]
        assert d["flat_noise_peak_jy"]["value"] is None
        assert d["flat_noise_peak_jy"]["flag"] == "UNAVAILABLE"
        assert d["flat_noise_min_jy"]["value"] is None
        assert d["flat_noise_min_jy"]["flag"] == "UNAVAILABLE"
        assert d["negative_to_peak_ratio"]["value"] is None
        assert d["negative_to_peak_ratio"]["flag"] == "UNAVAILABLE"
        assert any("corrupt.image" in w for w in res["warnings"])


class TestResidualDynamicRangeFlatFrame:
    """residual_dynamic_range always divides flat-noise peak by flat-noise residual RMS."""

    def test_edge_source_at_pb_01_does_not_inflate_residual_dr_10x(self, tmp_path):
        """An edge source at PB=0.1 has pbcor peak 10x larger than flat-noise peak;
        residual_dynamic_range must stay ~50 (flat/flat), not ~500 (pbcor/flat)."""
        import numpy as np

        from ms_inspect.tools import image_stats

        rng = np.random.default_rng(21)
        shape = (32, 32, 1, 1)
        pb = np.full(shape, 0.8, dtype=float)
        pb[2, 2, 0, 0] = 0.10  # Edge pixel right at pb_level=0.1

        res_arr = rng.normal(0.0, 0.001, shape)
        flat_arr = res_arr.copy()
        flat_arr[2, 2, 0, 0] = 0.050  # 50-sigma apparent source at PB=0.1
        pbcor_arr = flat_arr / pb  # 0.500 Jy/beam in .pbcor (10x!)

        pbcor_dir = tmp_path / "edge.image.pbcor"
        flat_dir = tmp_path / "edge.image"
        res_dir = tmp_path / "edge.residual"
        pb_dir = tmp_path / "edge.pb"
        for d in (pbcor_dir, flat_dir, res_dir, pb_dir):
            d.mkdir()

        arrays = {
            "edge.image.pbcor": pbcor_arr,
            "edge.image": flat_arr,
            "edge.residual": res_arr,
            "edge.pb": pb,
        }

        def fake_open(path):
            name = Path(path).name
            arr = arrays[name]
            ia = MagicMock()
            ia.shape.return_value = list(arr.shape)
            ia.getchunk.return_value = arr
            ia.coordsys.side_effect = lambda: _mock_csys_for(["I"])
            ia.restoringbeam.return_value = _mock_beam()
            ia.statistics.side_effect = lambda robust=False, **kw: (
                {"medabsdevmed": [0.001]}
                if robust
                else {"max": [float(np.max(arr))], "min": [float(np.min(arr))], "rms": [0.005]}
            )
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            res = image_stats.run(str(pbcor_dir), pb_level=0.1)

        d = res["data"]
        assert d["peak_jy"]["value"] == pytest.approx(0.50, abs=1e-4)
        assert d["flat_noise_peak_jy"]["value"] == pytest.approx(0.05, abs=1e-4)
        assert d["residual_dynamic_range"]["flag"] == "COMPLETE"
        assert 35.0 < d["residual_dynamic_range"]["value"] < 70.0
        assert d["residual_dynamic_range"]["note"] == "flat_noise_peak_jy / residual_rms_jy"

    def test_residual_dr_single_stokes_image_and_pbcor_without_flat_sibling(self, tmp_path):
        import numpy as np

        from ms_inspect.tools import image_stats

        rng = np.random.default_rng(22)
        shape = (32, 32, 1, 1)
        pb = np.full(shape, 0.8, dtype=float)
        res_arr = rng.normal(0.0, 0.001, shape)
        flat_arr = res_arr.copy()
        flat_arr[16, 16, 0, 0] = 0.060

        # Case 1: flat-noise .image input -> COMPLETE
        img_dir = tmp_path / "flatonly.image"
        res_dir = tmp_path / "flatonly.residual"
        pb_dir = tmp_path / "flatonly.pb"
        for d in (img_dir, res_dir, pb_dir):
            d.mkdir()
        arrays_flat = {"flatonly.image": flat_arr, "flatonly.residual": res_arr, "flatonly.pb": pb}

        def fake_open_flat(path):
            arr = arrays_flat[Path(path).name]
            ia = MagicMock()
            ia.shape.return_value = list(arr.shape)
            ia.getchunk.return_value = arr
            ia.coordsys.side_effect = lambda: _mock_csys_for(["I"])
            ia.restoringbeam.return_value = _mock_beam()
            ia.statistics.side_effect = lambda robust=False, **kw: (
                {"medabsdevmed": [0.0007]}
                if robust
                else {"max": [float(np.max(arr))], "min": [float(np.min(arr))], "rms": [0.001]}
            )
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open_flat):
            out_flat = image_stats.run(str(img_dir), pb_level=0.1)

        assert out_flat["data"]["residual_dynamic_range"]["flag"] == "COMPLETE"
        assert 40.0 < out_flat["data"]["residual_dynamic_range"]["value"] < 80.0
        assert out_flat["data"]["residual_dynamic_range"]["note"] == (
            "flat_noise_peak_jy / residual_rms_jy"
        )

        # Case 2: .image.pbcor WITHOUT sibling .image -> UNAVAILABLE (no mixed-frame division)
        pbcor_dir = tmp_path / "noflat.image.pbcor"
        res2_dir = tmp_path / "noflat.residual"
        pb2_dir = tmp_path / "noflat.pb"
        for d in (pbcor_dir, res2_dir, pb2_dir):
            d.mkdir()
        pbcor_arr = flat_arr / pb
        arrays_noflat = {
            "noflat.image.pbcor": pbcor_arr,
            "noflat.residual": res_arr,
            "noflat.pb": pb,
        }

        def fake_open_noflat(path):
            arr = arrays_noflat[Path(path).name]
            ia = MagicMock()
            ia.shape.return_value = list(arr.shape)
            ia.getchunk.return_value = arr
            ia.coordsys.side_effect = lambda: _mock_csys_for(["I"])
            ia.restoringbeam.return_value = _mock_beam()
            ia.statistics.side_effect = lambda robust=False, **kw: (
                {"medabsdevmed": [0.001]}
                if robust
                else {"max": [float(np.max(arr))], "min": [float(np.min(arr))], "rms": [0.002]}
            )
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open_noflat):
            out_noflat = image_stats.run(str(pbcor_dir), pb_level=0.1)

        rdr = out_noflat["data"]["residual_dynamic_range"]
        assert rdr["value"] is None
        assert rdr["flag"] == "UNAVAILABLE"
        assert "PB-corrected" in rdr["note"]

    def test_residual_dr_iquv_all_three_variants(self, tmp_path):
        """Multi-Stokes IQUV: .image (COMPLETE), .image.pbcor + .image with PB=0.1 edge source
        and large V spike (COMPLETE, no 10x inflation), and .image.pbcor without .image (UNAVAILABLE)."""
        import numpy as np

        from ms_inspect.tools import image_stats

        rng = np.random.default_rng(23)
        shape = (32, 32, 4, 1)
        pb = np.full((32, 32, 1, 1), 0.8, dtype=float)
        pb[2, 2, 0, 0] = 0.10

        res_arr = np.zeros(shape, dtype=float)
        res_arr[:, :, 0, 0] = rng.normal(0.0, 1.0e-3, (32, 32))
        res_arr[:, :, 1:, 0] = rng.normal(0.0, 1.0e-4, (32, 32, 3))

        flat_arr = res_arr.copy()
        flat_arr[2, 2, 0, 0] = 0.050  # Stokes I edge source at PB=0.1 (pbcor = 0.500!)
        flat_arr[16, 16, 3, 0] = 0.300  # Larger Stokes V spike (must be ignored for Stokes I DR)
        pbcor_arr = flat_arr / pb

        def _run_case(prefix: str, target_suffix: str, include_flat: bool):
            target = tmp_path / f"{prefix}{target_suffix}"
            res_d = tmp_path / f"{prefix}.residual"
            pb_d = tmp_path / f"{prefix}.pb"
            target.mkdir()
            res_d.mkdir()
            pb_d.mkdir()
            arrays = {
                f"{prefix}.residual": res_arr,
                f"{prefix}.pb": pb,
            }
            if target_suffix == ".image":
                arrays[f"{prefix}.image"] = flat_arr
            else:
                arrays[f"{prefix}{target_suffix}"] = pbcor_arr
                if include_flat:
                    flat_d = tmp_path / f"{prefix}.image"
                    flat_d.mkdir()
                    arrays[f"{prefix}.image"] = flat_arr

            def fake_open(path):
                arr = arrays[Path(path).name]
                ia = MagicMock()
                ia.shape.return_value = list(arr.shape)
                ia.getchunk.return_value = arr
                ia.coordsys.side_effect = lambda: _mock_csys_for(["I", "Q", "U", "V"])
                ia.restoringbeam.return_value = _mock_beam()
                ia.statistics.side_effect = lambda robust=False, **kw: (
                    {"medabsdevmed": [0.0005]}
                    if robust
                    else {"max": [float(np.max(arr))], "min": [float(np.min(arr))], "rms": [0.002]}
                )
                cm = MagicMock()
                cm.__enter__.return_value = ia
                return cm

            with patch.object(image_stats, "open_image", side_effect=fake_open):
                return image_stats.run(str(target), pb_level=0.1)

        # (a) IQUV .image (flat-noise)
        out_img = _run_case("iquv_flat", ".image", include_flat=False)
        assert out_img["data"]["residual_dynamic_range"]["flag"] == "COMPLETE"
        assert 35.0 < out_img["data"]["residual_dynamic_range"]["value"] < 70.0
        assert out_img["data"]["residual_dynamic_range"]["note"] == (
            "Stokes I flat_noise_peak_jy / residual_rms_jy"
        )

        # (b) IQUV .image.pbcor + sibling .image (no 10x inflation from PB=0.1 edge source)
        out_both = _run_case("iquv_both", ".image.pbcor", include_flat=True)
        assert out_both["data"]["residual_dynamic_range"]["flag"] == "COMPLETE"
        assert 35.0 < out_both["data"]["residual_dynamic_range"]["value"] < 70.0
        assert out_both["data"]["residual_dynamic_range"]["note"] == (
            "Stokes I flat_noise_peak_jy / residual_rms_jy"
        )

        # (c) IQUV .image.pbcor WITHOUT sibling .image -> UNAVAILABLE
        out_noflat = _run_case("iquv_noflat", ".image.pbcor", include_flat=False)
        assert out_noflat["data"]["residual_dynamic_range"]["value"] is None
        assert out_noflat["data"]["residual_dynamic_range"]["flag"] == "UNAVAILABLE"
        assert "PB-corrected" in out_noflat["data"]["residual_dynamic_range"]["note"]

    def test_residual_dr_signed_qu_cube_and_zero_residual_rms(self, tmp_path):
        import numpy as np

        from ms_inspect.tools import image_stats

        rng = np.random.default_rng(24)
        shape = (24, 24, 2, 1)
        pb = np.full((24, 24, 1, 1), 0.5, dtype=float)
        res_arr = rng.normal(0.0, 0.001, shape)
        flat_arr = res_arr.copy()
        flat_arr[12, 12, 0, 0] = -0.050  # Dominant negative Q signal
        pbcor_arr = flat_arr / pb  # -0.100 in .pbcor

        pbcor_dir = tmp_path / "qu_dr.image.pbcor"
        flat_dir = tmp_path / "qu_dr.image"
        res_dir = tmp_path / "qu_dr.residual"
        pb_dir = tmp_path / "qu_dr.pb"
        for d in (pbcor_dir, flat_dir, res_dir, pb_dir):
            d.mkdir()

        arrays = {
            "qu_dr.image.pbcor": pbcor_arr,
            "qu_dr.image": flat_arr,
            "qu_dr.residual": res_arr,
            "qu_dr.pb": pb,
        }

        def fake_open(path):
            arr = arrays[Path(path).name]
            ia = MagicMock()
            ia.shape.return_value = list(arr.shape)
            ia.getchunk.return_value = arr
            ia.coordsys.side_effect = lambda: _mock_csys_for(["Q", "U"])
            ia.restoringbeam.return_value = _mock_beam()
            ia.statistics.side_effect = lambda robust=False, **kw: (
                {"medabsdevmed": [0.001]}
                if robust
                else {"max": [float(np.max(arr))], "min": [float(np.min(arr))], "rms": [0.002]}
            )
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open):
            out = image_stats.run(str(pbcor_dir), pb_level=0.1)

        d = out["data"]
        assert d["flat_noise_peak_jy"]["value"] == pytest.approx(-0.050)
        assert d["residual_dynamic_range"]["flag"] == "COMPLETE"
        assert 35.0 < d["residual_dynamic_range"]["value"] < 70.0

        # Zero residual RMS -> UNAVAILABLE (no ZeroDivisionError)
        arrays["qu_dr.residual"] = np.zeros(shape, dtype=float)
        with patch.object(image_stats, "open_image", side_effect=fake_open):
            out_zero = image_stats.run(str(pbcor_dir), pb_level=0.1)

        assert out_zero["data"]["residual_rms_jy"]["value"] == pytest.approx(0.0)
        assert out_zero["data"]["residual_dynamic_range"]["value"] is None
        assert out_zero["data"]["residual_dynamic_range"]["flag"] == "UNAVAILABLE"
        assert out_zero["data"]["residual_dynamic_range"]["note"] == "residual_rms_jy <= 0"


class TestEdgeCaseHardening:
    """Corrupt sibling residual/pb, all-masked images/planes, JSON safety, and pb_level checks."""

    def test_corrupt_residual_and_corrupt_pb_degrade_cleanly(self, tmp_path):
        import numpy as np

        from ms_inspect.tools import image_stats

        # 1) Standalone image with missing .residual/.pb emits NO _residual_rms warning
        standalone = tmp_path / "solo.image"
        standalone.mkdir()
        warns_solo: list[str] = []
        rms, _reg, why = image_stats._residual_rms(str(standalone), 0.1, [], warns_solo)
        assert rms is None
        assert why is not None and "not found" in why
        assert warns_solo == []

        # 2) Corrupt .residual raises during open_image -> clean UNAVAILABLE + warning
        img_dir = tmp_path / "badres.image"
        res_dir = tmp_path / "badres.residual"
        pb_dir = tmp_path / "badres.pb"
        for d in (img_dir, res_dir, pb_dir):
            d.mkdir()

        img = np.zeros((16, 16, 1, 1), dtype=float)
        img[8, 8, 0, 0] = 0.10
        pb = np.full((16, 16, 1, 1), 0.8, dtype=float)

        def fake_open_bad_res(path):
            name = Path(path).name
            if name == "badres.residual":
                raise RuntimeError("corrupt residual table")
            a = pb if name == "badres.pb" else img
            ia = MagicMock()
            ia.shape.return_value = list(a.shape)
            ia.getchunk.return_value = a
            ia.coordsys.side_effect = lambda: _mock_csys_for(["I"])
            ia.restoringbeam.return_value = _mock_beam()
            ia.statistics.side_effect = [
                {"medabsdevmed": [0.001]},
                {"max": [0.10], "min": [0.0], "rms": [0.002]},
            ]
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with patch.object(image_stats, "open_image", side_effect=fake_open_bad_res):
            out = image_stats.run(str(img_dir), pb_level=0.1)

        assert out["status"] == "ok"
        assert out["data"]["residual_rms_jy"]["value"] is None
        assert out["data"]["residual_rms_jy"]["flag"] == "UNAVAILABLE"
        assert "read failed" in out["data"]["residual_rms_jy"]["note"]
        assert out["data"]["residual_dynamic_range"]["flag"] == "UNAVAILABLE"
        assert any("badres.residual" in w for w in out["warnings"])

        # 3) Corrupt .pb in _residual_rms also degrades cleanly
        def fake_open_bad_pb(path):
            if Path(path).name == "badres.pb":
                raise RuntimeError("corrupt pb table")
            return fake_open_bad_res(path)

        warns_pb: list[str] = []
        with patch.object(image_stats, "open_image", side_effect=fake_open_bad_pb):
            rms2, _reg2, why2 = image_stats._residual_rms(str(img_dir), 0.1, [], warns_pb)
        assert rms2 is None
        assert why2 is not None and "read failed" in why2
        assert any("badres.pb" in w for w in warns_pb)

    def test_all_masked_image_no_index_error_or_nan_json(self, tmp_path):
        import json

        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "masked.image"
        img_dir.mkdir()

        ia = MagicMock()
        ia.shape.return_value = [16, 16, 1, 1]
        ia.coordsys.side_effect = lambda: _mock_csys_for(["I"])
        ia.restoringbeam.return_value = _mock_beam()
        ia.statistics.side_effect = [
            {"medabsdevmed": []},
            {"max": [], "min": [], "rms": []},
        ]
        cm = MagicMock()
        cm.__enter__.return_value = ia

        with patch.object(image_stats, "open_image", return_value=cm):
            res = image_stats.run(str(img_dir), pb_level=0.1)

        d = res["data"]
        assert res["status"] == "ok"
        assert d["rms_jy"]["value"] is None and d["rms_jy"]["flag"] == "UNAVAILABLE"
        assert d["peak_jy"]["value"] is None and d["peak_jy"]["flag"] == "UNAVAILABLE"
        assert d["min_jy"]["value"] is None and d["min_jy"]["flag"] == "UNAVAILABLE"
        assert d["flat_noise_peak_jy"]["value"] is None
        assert d["dynamic_range"]["value"] is None and d["dynamic_range"]["flag"] == "UNAVAILABLE"
        assert d["detection"]["value"] == "unknown" and d["detection"]["flag"] == "UNAVAILABLE"
        # Strict JSON serialization rejects NaN / Infinity
        json.dumps(res, allow_nan=False)

        # Overflowing dynamic_range (1e308 / 1e-300 -> inf) also stays JSON-safe
        ia_ov = MagicMock()
        ia_ov.shape.return_value = [16, 16, 1, 1]
        ia_ov.coordsys.side_effect = lambda: _mock_csys_for(["I"])
        ia_ov.restoringbeam.return_value = _mock_beam()
        ia_ov.statistics.side_effect = [
            {"medabsdevmed": [1e-300]},
            {"max": [1e308], "min": [0.0], "rms": [1e-300]},
        ]
        cm_ov = MagicMock()
        cm_ov.__enter__.return_value = ia_ov
        with patch.object(image_stats, "open_image", return_value=cm_ov):
            res_ov = image_stats.run(str(img_dir), pb_level=0.1)
        assert res_ov["data"]["dynamic_range"]["value"] is None
        assert res_ov["data"]["dynamic_range"]["flag"] == "UNAVAILABLE"
        json.dumps(res_ov, allow_nan=False)

    def test_all_masked_planes_pb_masked_and_no_pb_no_zero_or_nan_json(self, tmp_path):
        import json

        import numpy as np

        from ms_inspect.tools import image_stats

        # 1) PB-masked branch: chan 1 is all-NaN -> must produce None, NOT 0.0
        img_dir = tmp_path / "cube_masked.image"
        pb_dir = tmp_path / "cube_masked.pb"
        img_dir.mkdir()
        pb_dir.mkdir()

        cube = np.zeros((16, 16, 1, 2), dtype=float)
        cube[:, :, 0, 0] = np.random.default_rng(3).normal(0.0, 0.001, (16, 16))
        cube[8, 8, 0, 0] = 0.05
        cube[:, :, 0, 1] = np.nan  # all-masked channel
        pb = np.full((16, 16, 1, 2), 0.8, dtype=float)

        def fake_open(path):
            a = pb if Path(path).name.endswith(".pb") else cube
            ia = MagicMock()
            ia.shape.return_value = list(a.shape)
            ia.getchunk.return_value = a
            ia.coordsys.side_effect = lambda: _mock_csys_for(["I"])
            cm = MagicMock()
            cm.__enter__.return_value = ia
            return cm

        with (
            patch.object(image_stats, "open_image", side_effect=fake_open),
            fake_open(str(img_dir)) as ia_img,
        ):
            planes_pb = image_stats._per_plane_stats(
                ia_img, [], [], image_path=str(img_dir), pb_level=0.1
            )

        assert planes_pb is not None and len(planes_pb) == 2
        assert planes_pb[0]["peak_jy"] == pytest.approx(0.05)
        empty = planes_pb[1]
        assert empty["rms_jy"] is None
        assert empty["peak_jy"] is None
        assert empty["dynamic_range"] is None
        assert empty["detection"] == "unknown"
        assert empty["flat_noise_rms_jy"] is None
        assert empty["flat_noise_peak_jy"] is None
        assert empty["flat_noise_dynamic_range"] is None
        json.dumps(planes_pb, allow_nan=False)

        # 2) No-PB fallback branch: NaN plane (including signed Stokes Q) -> None, never JSON NaN
        ia_nopb = MagicMock()
        ia_nopb.shape.return_value = [16, 16, 2, 1]
        ia_nopb.coordsys.side_effect = lambda: _mock_csys_for(["I", "Q"])
        ia_nopb.statistics.side_effect = [
            {"medabsdevmed": np.array([0.001, np.nan])},
            {"max": np.array([0.05, np.nan]), "min": np.array([-0.002, -0.05])},
        ]
        planes_nopb = image_stats._per_plane_stats(ia_nopb, [], [])
        assert planes_nopb is not None and len(planes_nopb) == 2
        q_plane = next(p for p in planes_nopb if p["stokes"] == "Q")
        assert q_plane["rms_jy"] is None
        assert q_plane["peak_jy"] is None
        assert q_plane["dynamic_range"] is None
        assert q_plane["detection"] == "unknown"
        assert q_plane["flat_noise_rms_jy"] is None
        assert q_plane["flat_noise_peak_jy"] is None
        json.dumps(planes_nopb, allow_nan=False)

    @pytest.mark.parametrize(
        "bad_pb",
        [0.0, -0.1, 1.01, float("nan"), float("inf"), float("-inf"), True, False, "0.1", None],
    )
    def test_pb_level_invalid_raises_computation_error(self, tmp_path, bad_pb):
        from ms_inspect.exceptions import ComputationError
        from ms_inspect.tools.image_stats import run

        img_dir = tmp_path / "t.image"
        img_dir.mkdir()
        with pytest.raises(ComputationError, match="pb_level"):
            run(str(img_dir), pb_level=bad_pb)  # type: ignore[arg-type]

    def test_pb_level_accepts_one_and_numpy_float32(self, tmp_path):
        import json

        import numpy as np

        from ms_inspect.tools import image_stats

        img_dir = tmp_path / "t.image"
        img_dir.mkdir()
        ia = MagicMock()
        ia.shape.return_value = [16, 16, 1, 1]
        ia.coordsys.side_effect = lambda: _mock_csys_for(["I"])
        ia.restoringbeam.return_value = _mock_beam()
        cm = MagicMock()
        cm.__enter__.return_value = ia

        for valid_pb in (1.0, np.float32(0.1)):
            ia.statistics.side_effect = [
                {"medabsdevmed": [0.001]},
                {"max": [0.1], "min": [0.0], "rms": [0.002]},
            ]
            with patch.object(image_stats, "open_image", return_value=cm):
                res = image_stats.run(str(img_dir), pb_level=valid_pb)
            assert res["status"] == "ok"
            pb_val = res["data"]["rms_region"]["value"]["pb_level"]
            assert type(pb_val) is float
            json.dumps(res, allow_nan=False)
