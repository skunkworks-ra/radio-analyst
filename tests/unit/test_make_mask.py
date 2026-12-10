"""Unit tests for ms_make_mask (src/ms_modify/make_mask.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from ms_inspect.exceptions import ComputationError
from ms_modify.make_mask import (
    _extract_beam_deg,
    combine_masks,
    fits_mask_to_casa,
    infer_pb_path,
    run,
)


class TestPureHelpers:
    def test_fits_mask_to_casa_4d_and_2d(self):
        # FITS shape (freq=1, stokes=1, dec=3, ra=4) -> CASA (ra=4, dec=3, stokes=1, freq=1)
        f4 = np.zeros((1, 1, 3, 4), dtype=np.float32)
        f4[0, 0, 2, 1] = 1.0
        c4 = fits_mask_to_casa(f4, (4, 3, 1, 1))
        assert c4.shape == (4, 3, 1, 1)
        assert c4.dtype == np.float64
        assert c4[1, 2, 0, 0] == 1.0
        assert c4.sum() == 1.0

        f2 = np.zeros((3, 4), dtype=np.float32)
        f2[2, 1] = 1.0
        c2 = fits_mask_to_casa(f2, (4, 3, 1, 1))
        assert np.array_equal(c2, c4)

    def test_combine_masks_unions_prior_and_clips_pb(self):
        new_m = np.zeros((4, 4, 1, 1), dtype=np.float64)
        new_m[1, 1, 0, 0] = 1.0
        new_m[0, 0, 0, 0] = 1.0  # outside PB

        prior_m = np.zeros((4, 4, 1, 1), dtype=np.float64)
        prior_m[2, 2, 0, 0] = 1.0  # inside PB, preserved via union

        pb = np.full((4, 4, 1, 1), 0.5, dtype=np.float64)
        pb[0, 0, 0, 0] = 0.05  # below pb_level=0.1

        out, n_mask, n_pb = combine_masks(new_m, pb, pb_level=0.1, prior_mask=prior_m)
        assert n_pb == 15
        assert n_mask == 2
        assert out[1, 1, 0, 0] == 1.0
        assert out[2, 2, 0, 0] == 1.0
        assert out[0, 0, 0, 0] == 0.0

    def test_infer_pb_path_handles_image_and_tt0(self, tmp_path):
        img = tmp_path / "src.image"
        pb = tmp_path / "src.pb"
        img.mkdir()
        pb.mkdir()
        assert infer_pb_path(img) == pb

        img_tt0 = tmp_path / "wb.image.tt0"
        pb_tt0 = tmp_path / "wb.pb.tt0"
        img_tt0.mkdir()
        pb_tt0.mkdir()
        assert infer_pb_path(img_tt0) == pb_tt0

    def test_fits_mask_to_casa_broadcasts_stokes_i_to_4stokes(self):
        f4 = np.zeros((1, 1, 3, 4), dtype=np.float32)
        f4[0, 0, 2, 1] = 1.0
        c4 = fits_mask_to_casa(f4, (4, 3, 4, 1))
        assert c4.shape == (4, 3, 4, 1)
        for s in range(4):
            assert c4[1, 2, s, 0] == 1.0
            assert c4[:, :, s, 0].sum() == 1.0

    def test_combine_masks_handles_1stokes_and_4stokes_prior_and_pb(self):
        # 4-Stokes new_mask + 4-Stokes PB + 1-Stokes prior_mask
        new_4 = np.zeros((4, 4, 4, 1), dtype=np.float64)
        new_4[1, 1, :, 0] = 1.0
        new_4[0, 0, :, 0] = 1.0  # outside PB

        prior_1 = np.zeros((4, 4, 1, 1), dtype=np.float64)
        prior_1[2, 2, 0, 0] = 1.0

        pb_4 = np.full((4, 4, 4, 1), 0.5, dtype=np.float64)
        pb_4[0, 0, :, 0] = 0.05

        out, n_mask, n_pb = combine_masks(new_4, pb_4, pb_level=0.1, prior_mask=prior_1)
        assert out.shape == (4, 4, 4, 1)
        assert n_pb == 15 * 4
        assert n_mask == 2 * 4
        for s in range(4):
            assert out[1, 1, s, 0] == 1.0
            assert out[2, 2, s, 0] == 1.0
            assert out[0, 0, s, 0] == 0.0

        # Vice versa: 1-Stokes new_mask + 4-Stokes PB + 4-Stokes prior_mask
        new_1 = np.zeros((4, 4, 1, 1), dtype=np.float64)
        new_1[1, 1, 0, 0] = 1.0
        prior_4 = np.zeros((4, 4, 4, 1), dtype=np.float64)
        prior_4[2, 2, :, 0] = 1.0

        out1, n_mask1, n_pb1 = combine_masks(new_1, pb_4, pb_level=0.1, prior_mask=prior_4)
        assert out1.shape == (4, 4, 1, 1)
        assert n_pb1 == 15
        assert n_mask1 == 2
        assert out1[1, 1, 0, 0] == 1.0
        assert out1[2, 2, 0, 0] == 1.0

        # Spatial mismatch must still raise ComputationError
        bad_prior = np.zeros((3, 3, 1, 1), dtype=np.float64)
        with pytest.raises(ComputationError, match="prior_mask shape"):
            combine_masks(new_4, pb_4, pb_level=0.1, prior_mask=bad_prior)

    def test_extract_beam_deg_single_and_per_plane(self):
        single = {
            "major": {"value": 10.0, "unit": "arcsec"},
            "minor": {"value": 8.0, "unit": "arcsec"},
            "positionangle": {"value": 30.0, "unit": "deg"},
        }
        bmaj, bmin, bpa = _extract_beam_deg(single)
        assert bmaj == pytest.approx(10.0 / 3600.0)
        assert bmin == pytest.approx(8.0 / 3600.0)
        assert bpa == pytest.approx(30.0)

        per_plane = {
            "beams": {
                "*0": {
                    "*0": single,
                    "*1": {
                        "major": {"value": 12.0, "unit": "arcsec"},
                        "minor": {"value": 9.0, "unit": "arcsec"},
                        "positionangle": {"value": 45.0, "unit": "deg"},
                    },
                }
            },
            "nChannels": 1,
            "nStokes": 2,
        }
        assert _extract_beam_deg(per_plane, stokes_idx=0) == pytest.approx(
            (10.0 / 3600.0, 8.0 / 3600.0, 30.0)
        )
        assert _extract_beam_deg(per_plane, stokes_idx=1) == pytest.approx(
            (12.0 / 3600.0, 9.0 / 3600.0, 45.0)
        )


class TestRunScriptGeneration:
    def test_writes_script_and_infers_pb(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        img = wd / "target_hogbom.image"
        pb = wd / "target_hogbom.pb"
        prior = wd / "target_r0.mask"
        img.mkdir()
        pb.mkdir()
        prior.mkdir()

        res = run(
            str(img),
            str(wd / "target_r1.mask"),
            str(wd),
            prior_mask=str(prior),
            pb_level=0.15,
            thresh_isl=3.0,
            thresh_pix=5.0,
            png_path=str(wd / "target_r1.png"),
            execute=False,
        )
        assert res["status"] == "ok"
        data = res["data"]
        assert data["completed"]["value"] is False
        assert data["pb_path"]["value"] == str(pb.resolve())
        script = Path(data["script_path"]["value"]).read_text()
        assert 'stop_at="isl"' in script
        assert "pb_level = 0.15" in script
        assert f"prior_mask_path = {str(prior.resolve())!r}" in script
        assert "_record_stage(" in script
        assert '"new_mask_pixels": new_mask_px' in script
        assert '"mask_growth_fraction": mask_growth_frac' in script
        # Script must be valid Python
        compile(script, data["script_path"]["value"], "exec")

    def test_execute_returns_new_mask_pixels_and_growth_fraction(self, tmp_path, monkeypatch):
        wd = tmp_path / "work"
        wd.mkdir()
        img = wd / "src.image"
        prior = wd / "src_r1.mask"
        img.mkdir()
        prior.mkdir()

        def fake_exec(**kwargs):
            Path(kwargs["mask_str"]).mkdir(parents=True, exist_ok=True)
            return {
                "n_islands": 2,
                "clipped_rms_jy": 0.001,
                "mask_pixels": 3000,
                "pb_pixels": 50000,
                "mask_fraction_in_pb": 0.06,
                "prior_mask_pixels": 2000,
                "new_mask_pixels": 1000,
                "mask_growth_fraction": 0.5,
            }

        import ms_modify.make_mask as mm

        monkeypatch.setattr(mm, "_execute_make_mask", fake_exec)
        res = run(
            str(img),
            str(wd / "src_r2.mask"),
            str(wd),
            prior_mask=str(prior),
            execute=True,
        )
        d = res["data"]
        assert d["prior_mask_pixels"]["value"] == 2000
        assert d["new_mask_pixels"]["value"] == 1000
        assert d["mask_growth_fraction"]["value"] == pytest.approx(0.5)
        assert d["mask_growth_fraction"]["flag"] == "COMPLETE"

    def test_pbcor_input_emits_warning(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        img = wd / "target.image.pbcor"
        img.mkdir()
        res = run(str(img), str(wd / "out.mask"), str(wd), execute=False)
        assert any(".pbcor" in w for w in res["warnings"])

    def test_rejects_bad_thresholds_and_outside_workdir(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()
        img = wd / "target.image"
        img.mkdir()
        with pytest.raises(ComputationError, match="thresh_pix"):
            run(str(img), str(wd / "out.mask"), str(wd), thresh_isl=5.0, thresh_pix=3.0)
        with pytest.raises(ComputationError, match="pb_level"):
            run(str(img), str(wd / "out.mask"), str(wd), pb_level=1.0)
        with pytest.raises(ComputationError):
            run(str(img), str(tmp_path / "outside.mask"), str(wd))


def test_tclean_cleanup_preserves_input_user_mask(tmp_path, real_ms_calibrated):
    from ms_modify.tclean import run as tclean_run

    wd = tmp_path / "work"
    wd.mkdir()
    mask_path = str(wd / "img.mask")
    res = tclean_run(
        real_ms_calibrated,
        str(wd / "img"),
        field="0",
        workdir=str(wd),
        usemask="user",
        mask=mask_path,
        pblimit=0.1,
        execute=False,
    )
    script = Path(res["data"]["script_path"]["value"]).read_text()
    assert "_input_mask = os.path.realpath(" in script
    assert "if _input_mask and os.path.realpath(p) == _input_mask:" in script


class TestFourStokesExecute:
    """End-to-end tests on real 4-Stokes IQUV CASA images with per-plane beams."""

    @staticmethod
    def _make_casa_image(
        path: Path,
        pixels: np.ndarray,
        stokes: list[str],
        *,
        per_plane_beams: bool = False,
        unit: str = "Jy/beam",
    ) -> None:
        from casatools import coordsys, image

        ia = image()
        cs = coordsys()
        try:
            cs.addcoordinate(direction=True, spectral=True, stokes=stokes)
            ia.fromarray(
                outfile=str(path),
                pixels=pixels.astype(np.float32),
                csys=cs.torecord(),
                overwrite=True,
            )
            if per_plane_beams:
                for p in range(len(stokes)):
                    ia.setrestoringbeam(
                        major="10arcsec", minor="8arcsec", pa="25deg", channel=0, polarization=p
                    )
            else:
                ia.setrestoringbeam(major="10arcsec", minor="8arcsec", pa="25deg")
            ia.setbrightnessunit(unit)
        finally:
            ia.close()
            cs.done()

    def test_execute_4stokes_iquv_per_plane_beams_and_prior_masks(self, tmp_path):
        pytest.importorskip("casatools")
        pytest.importorskip("casatasks")
        pytest.importorskip("bdsf")

        from ms_inspect.util.casa_context import open_image

        wd = tmp_path / "work"
        wd.mkdir()

        nx, ny = 64, 64
        rng = np.random.default_rng(7)
        yy, xx = np.mgrid[0:nx, 0:ny]
        r2 = (xx - 32) ** 2 + (yy - 32) ** 2

        # 4-Stokes IQUV image: bright Stokes I source, zero Stokes V plane, per-plane beams
        img_arr = rng.normal(0.0, 1e-3, (nx, ny, 4, 1))
        img_arr[:, :, 0, 0] += 0.15 * np.exp(-r2 / (2 * 2.5**2))
        img_arr[:, :, 3, 0] = 0.0  # blank/zero V plane that previously broke PyBDSF
        img_path = wd / "mosaic_iquv.image"
        self._make_casa_image(img_path, img_arr, ["I", "Q", "U", "V"], per_plane_beams=True)

        # 4-Stokes PB with corners below pb_level=0.1
        pb_2d = np.exp(-r2 / (2 * 20.0**2))
        pb_arr = np.repeat(pb_2d[:, :, None, None], 4, axis=2)
        pb_path = wd / "mosaic_iquv.pb"
        self._make_casa_image(pb_path, pb_arr, ["I", "Q", "U", "V"], unit="")

        # Round 1: build 4-Stokes .mask directly from 4-Stokes .image + 4-Stokes .pb
        mask1_path = wd / "mosaic_r1.mask"
        res1 = run(
            str(img_path),
            str(mask1_path),
            str(wd),
            pb_level=0.1,
            png_path=str(wd / "mosaic_r1.png"),
            execute=True,
        )
        assert res1["status"] == "ok"
        d1 = res1["data"]
        assert d1["completed"]["value"] is True
        assert d1["n_islands"]["value"] >= 1
        assert d1["mask_pixels"]["value"] > 0
        assert (wd / "mosaic_r1.png").is_file()

        with open_image(str(mask1_path)) as ia:
            m1 = np.asarray(ia.getchunk())
        assert m1.shape == (nx, ny, 4, 1)
        for s in range(1, 4):
            assert np.array_equal(m1[:, :, s, 0], m1[:, :, 0, 0])

        # Round 2a: combine with a 1-Stokes (nx, ny, 1, 1) prior_mask containing an extra pixel
        prior1_arr = np.zeros((nx, ny, 1, 1), dtype=np.float32)
        prior1_arr[20, 20, 0, 0] = 1.0  # inside PB >= 0.1
        prior1_path = wd / "prior_1stokes.mask"
        self._make_casa_image(prior1_path, prior1_arr, ["I"], unit="")

        mask2a_path = wd / "mosaic_r2a.mask"
        res2a = run(
            str(img_path),
            str(mask2a_path),
            str(wd),
            prior_mask=str(prior1_path),
            pb_level=0.1,
            execute=True,
        )
        assert res2a["status"] == "ok"
        assert res2a["data"]["prior_mask_pixels"]["value"] == 4  # 1 spatial px * 4 Stokes planes
        with open_image(str(mask2a_path)) as ia:
            m2a = np.asarray(ia.getchunk())
        assert m2a.shape == (nx, ny, 4, 1)
        assert np.all(m2a[20, 20, :, 0] == 1.0)
        assert int(m2a.sum()) >= int(m1.sum())

        # Round 2b: combine with a 4-Stokes (nx, ny, 4, 1) prior_mask
        mask2b_path = wd / "mosaic_r2b.mask"
        res2b = run(
            str(img_path),
            str(mask2b_path),
            str(wd),
            prior_mask=str(mask2a_path),
            pb_level=0.1,
            execute=True,
        )
        assert res2b["status"] == "ok"
        assert res2b["data"]["new_mask_pixels"]["value"] == 0
        with open_image(str(mask2b_path)) as ia:
            m2b = np.asarray(ia.getchunk())
        assert m2b.shape == (nx, ny, 4, 1)
        assert np.array_equal(m2b, m2a)

        # Generated standalone script must compile AND execute cleanly on the 4-Stokes image
        import subprocess
        import sys

        script_path = Path(res2a["data"]["script_path"]["value"])
        compile(script_path.read_text(), str(script_path), "exec")
        proc = subprocess.run(
            [sys.executable, str(script_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        assert "make_mask OK:" in proc.stdout
        with open_image(str(mask2a_path)) as ia:
            m2a_script = np.asarray(ia.getchunk())
        assert m2a_script.shape == (nx, ny, 4, 1)
        assert np.array_equal(m2a_script, m2a)

        # Zero leftover temp directories and no held CASA table locks
        assert not list(wd.glob("ra_pybdsf_*"))
        from ms_inspect.util.casa_context import open_table

        for p in (img_path, pb_path, mask1_path, mask2a_path, mask2b_path):
            with open_table(str(p), read_only=False) as tb:
                assert tb.nrows() >= 1
