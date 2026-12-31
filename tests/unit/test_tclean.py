"""
Unit tests for ms_tclean script generation.

Uses real_ms_calibrated (tests/unit/conftest.py) — a real MS with a real
CORRECTED_DATA column — for every test that doesn't care about the
CORRECTED_DATA guardrail itself, so run() takes its real success branch
(column present, no raise, no warning) rather than accidentally falling
through open_table's except-Exception into "Could not verify" on a fake
`table.info`-only MS. TestCorrectedDataGuardrail below covers both real
outcomes of that check directly: present (real_ms_calibrated) and genuinely
absent (real_ms_raw).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest


def _run(tmp_path, real_ms_calibrated, **kwargs):
    from ms_modify.tclean import run

    workdir = tmp_path / "work"
    workdir.mkdir()
    result = run(
        real_ms_calibrated,
        str(workdir / "img"),
        field="0",
        workdir=str(workdir),
        execute=False,
        **kwargs,
    )
    script = Path(result["data"]["script_path"]["value"]).read_text()
    warnings = result.get("warnings", [])
    return script, warnings


class TestCfcache:
    def test_cfcache_rendered_for_awproject(self, tmp_path, real_ms_calibrated):
        script, _ = _run(
            tmp_path,
            real_ms_calibrated,
            gridder="awproject",
            wprojplanes=32,
            cfcache="/data/cf.cache",
        )
        assert "cfcache      = '/data/cf.cache'" in script

    def test_cfcache_ignored_for_awp2_with_warning(self, tmp_path, real_ms_calibrated):
        script, warnings = _run(
            tmp_path, real_ms_calibrated, gridder="awp2", wprojplanes=32, cfcache="/data/cf.cache"
        )
        assert "cfcache      =" not in script
        assert any("only used by gridder='awproject'" in w for w in warnings)

    def test_awproject_without_cfcache_warns(self, tmp_path, real_ms_calibrated):
        _, warnings = _run(tmp_path, real_ms_calibrated, gridder="awproject", wprojplanes=32)
        assert any("without cfcache" in w for w in warnings)


class TestWprojplanesWarning:
    def test_awp2_without_wprojplanes_warns(self, tmp_path, real_ms_calibrated):
        _, warnings = _run(tmp_path, real_ms_calibrated, gridder="awp2")
        assert any("wprojplanes=1" in w for w in warnings)

    def test_standard_gridder_no_warning(self, tmp_path, real_ms_calibrated):
        _, warnings = _run(tmp_path, real_ms_calibrated, gridder="standard")
        assert not any("wprojplanes" in w for w in warnings)


class TestAwpFullPolGuardrails:
    def test_mvc_mtmfs_iquv_warns_shape_assert(self, tmp_path, real_ms_calibrated):
        _, warnings = _run(
            tmp_path,
            real_ms_calibrated,
            gridder="awp2",
            wprojplanes=16,
            stokes="IQUV",
            deconvolver="mtmfs",
            nterms=2,
            specmode="mvc",
        )
        assert any("shapeIn.isEqual" in w for w in warnings)
        assert any("specmode='mfs'" in w for w in warnings)

    def test_mfs_mtmfs_iquv_no_shape_warning(self, tmp_path, real_ms_calibrated):
        # The steered-to combo must NOT emit the crash warning.
        _, warnings = _run(
            tmp_path,
            real_ms_calibrated,
            gridder="awp2",
            wprojplanes=16,
            stokes="IQUV",
            deconvolver="mtmfs",
            nterms=2,
            specmode="mfs",
        )
        assert not any("shapeIn.isEqual" in w for w in warnings)

    def test_awp_fullpol_warns_aterm_cost(self, tmp_path, real_ms_calibrated):
        _, warnings = _run(
            tmp_path,
            real_ms_calibrated,
            gridder="awp2",
            wprojplanes=16,
            stokes="IQUV",
            specmode="mfs",
        )
        assert any("A-term" in w for w in warnings)

    def test_stokes_i_no_fullpol_warnings(self, tmp_path, real_ms_calibrated):
        _, warnings = _run(tmp_path, real_ms_calibrated, gridder="awp2", wprojplanes=16, stokes="I")
        assert not any("A-term" in w for w in warnings)
        assert not any("shapeIn.isEqual" in w for w in warnings)

    def test_standard_gridder_no_fullpol_warnings(self, tmp_path, real_ms_calibrated):
        _, warnings = _run(tmp_path, real_ms_calibrated, gridder="standard", stokes="IQUV")
        assert not any("A-term" in w for w in warnings)


class TestSpecmodeMvc:
    def test_mvc_rendered(self, tmp_path, real_ms_calibrated):
        script, _ = _run(
            tmp_path, real_ms_calibrated, gridder="awp2", wprojplanes=32, specmode="mvc"
        )
        assert "specmode     = 'mvc'" in script


class TestPbMask:
    def test_default_pblimit_and_pbmask(self, tmp_path, real_ms_calibrated):
        script, _ = _run(tmp_path, real_ms_calibrated)
        assert "pblimit      = -0.1," in script
        assert "usemask      = 'pb'," in script
        assert "pbmask       = 0.1," in script

    def test_pbmask_follows_pblimit(self, tmp_path, real_ms_calibrated):
        script, _ = _run(tmp_path, real_ms_calibrated, pblimit=-0.2)
        assert "pbmask       = 0.2," in script

    def test_explicit_pbmask(self, tmp_path, real_ms_calibrated):
        script, _ = _run(tmp_path, real_ms_calibrated, pbmask=0.3)
        assert "pblimit      = -0.1," in script
        assert "pbmask       = 0.3," in script

    def test_positive_pblimit_and_nsigma(self, tmp_path, real_ms_calibrated):
        script, _ = _run(tmp_path, real_ms_calibrated, pblimit=0.1, nsigma=3.5)
        assert "pblimit      = 0.1," in script
        assert "pbmask       = 0.1," in script
        assert "nsigma       = 3.5," in script

    def test_user_mask_rendered(self, tmp_path, real_ms_calibrated):
        script, warnings = _run(
            tmp_path,
            real_ms_calibrated,
            usemask="user",
            mask="/work/pybdsf.mask",
            pblimit=0.1,
        )
        assert "usemask      = 'user'," in script
        assert "mask         = '/work/pybdsf.mask'," in script
        assert "pbmask       =" not in script
        assert not any("ignored" in w for w in warnings)

    def test_user_mask_without_mask_raises(self, tmp_path, real_ms_calibrated):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError, match="requires a non-empty mask"):
            _run(tmp_path, real_ms_calibrated, usemask="user")

    def test_user_mask_colliding_with_imagename_mask_warns(self, tmp_path, real_ms_calibrated):
        from ms_modify.tclean import run

        workdir = tmp_path / "work"
        workdir.mkdir()
        res = run(
            real_ms_calibrated,
            str(workdir / "img_r1"),
            field="0",
            usemask="user",
            mask=str(workdir / "img_r1.mask"),
            workdir=str(workdir),
            execute=False,
        )
        assert any("equals tclean's own output mask" in w for w in res["warnings"])

    def test_auto_multithresh_rejected(self, tmp_path, real_ms_calibrated):
        from ms_inspect.exceptions import ComputationError

        with pytest.raises(ComputationError, match="auto-multithresh"):
            _run(tmp_path, real_ms_calibrated, usemask="auto-multithresh")

    def test_mask_with_pb_warns_and_ignored(self, tmp_path, real_ms_calibrated):
        script, warnings = _run(
            tmp_path, real_ms_calibrated, usemask="pb", mask="/work/pybdsf.mask"
        )
        assert "usemask      = 'pb'," in script
        assert "mask         =" not in script
        assert any("ignored when usemask='pb'" in w for w in warnings)

    def test_operational_guardrail_warnings(self, tmp_path, real_ms_calibrated):
        from ms_modify.tclean import run

        workdir = tmp_path / "work"
        workdir.mkdir()
        res = run(
            real_ms_calibrated,
            str(workdir / "mosaic_bad"),
            field="0,1",
            gridder="standard",
            usemask="pb",
            nsigma=None,
            workdir=str(workdir),
            execute=False,
        )
        warns = res["warnings"]
        assert any("gridder='standard'" in w for w in warns)
        assert any("usemask='pb' without nsigma" in w for w in warns)

        res2 = run(
            real_ms_calibrated,
            str(workdir / "mosaic_pospb"),
            field="0,1",
            gridder="mosaic",
            phasecenter="0",
            allow_geometry_override=True,
            pblimit=0.1,
            nsigma=3.0,
            workdir=str(workdir),
            execute=False,
        )
        warns2 = res2["warnings"]
        assert any("positive pblimit" in w for w in warns2)
        assert not any("usemask='pb' without nsigma" in w for w in warns2)

        res3 = run(
            real_ms_calibrated,
            str(workdir / "mosaic_lowpbmask"),
            field="0,1",
            gridder="mosaic",
            phasecenter="0",
            allow_geometry_override=True,
            pblimit=-0.01,
            pbmask=None,
            usemask="pb",
            nsigma=3.5,
            workdir=str(workdir),
            execute=False,
        )
        warns3 = res3["warnings"]
        assert any("pbmask=0.01" in w for w in warns3)

        res4 = run(
            real_ms_calibrated,
            str(workdir / "mosaic_good"),
            field="0,1",
            gridder="mosaic",
            phasecenter="0",
            allow_geometry_override=True,
            pblimit=-0.01,
            pbmask=0.1,
            usemask="pb",
            nsigma=3.5,
            workdir=str(workdir),
            execute=False,
        )
        warns4 = res4["warnings"]
        assert not any("positive pblimit" in w for w in warns4)
        assert not any("pbmask=" in w for w in warns4)

        res5 = run(
            real_ms_calibrated,
            str(workdir / "mosaic_mtmfs_low_nsigma"),
            field="0,1",
            gridder="mosaic",
            phasecenter="0",
            allow_geometry_override=True,
            deconvolver="mtmfs",
            nterms=2,
            specmode="mfs",
            pblimit=-0.01,
            pbmask=0.1,
            usemask="pb",
            nsigma=3.5,
            workdir=str(workdir),
            execute=False,
        )
        assert any("nsigma=5.0" in w for w in res5["warnings"])

        res6 = run(
            real_ms_calibrated,
            str(workdir / "mosaic_mtmfs_shallow"),
            field="0,1",
            gridder="mosaic",
            phasecenter="0",
            allow_geometry_override=True,
            deconvolver="mtmfs",
            nterms=2,
            specmode="mfs",
            pblimit=-0.01,
            pbmask=0.1,
            usemask="pb",
            nsigma=5.0,
            workdir=str(workdir),
            execute=False,
        )
        assert not any("nsigma=5.0" in w for w in res6["warnings"])

    def test_execute_forwards_user_mask_pblimit_and_nsigma(
        self, tmp_path, real_ms_calibrated, monkeypatch
    ):
        import sys
        import types

        from ms_modify.tclean import run

        workdir = tmp_path / "work"
        workdir.mkdir()
        captured: dict = {}

        def fake_tclean(**kwargs):
            captured.update(kwargs)
            (Path(kwargs["imagename"] + ".image")).mkdir()
            return {"stopcode": 8}

        fake_mod = types.SimpleNamespace(tclean=fake_tclean)
        monkeypatch.setitem(sys.modules, "casatasks", fake_mod)

        res = run(
            real_ms_calibrated,
            str(workdir / "img"),
            field="0",
            workdir=str(workdir),
            pblimit=0.1,
            usemask="user",
            mask=str(workdir / "pybdsf.mask"),
            nsigma=3.5,
            execute=True,
        )
        assert res["status"] == "ok"
        assert captured["pblimit"] == 0.1
        assert captured["usemask"] == "user"
        assert captured["mask"] == str(workdir / "pybdsf.mask")
        assert "pbmask" not in captured
        assert captured["nsigma"] == 3.5


class TestCubeArgs:
    def test_cube_args_rendered_for_cube(self, tmp_path, real_ms_calibrated):
        script, _ = _run(
            tmp_path,
            real_ms_calibrated,
            specmode="cube",
            stokes="IQUV",
            nchan=16,
            start="1.0GHz",
            width="64MHz",
            outframe="LSRK",
        )
        assert "specmode     = 'cube'" in script
        assert "nchan        = 16" in script
        assert "start        = '1.0GHz'" in script
        assert "width        = '64MHz'" in script
        assert "outframe     = 'LSRK'" in script

    def test_cube_args_ignored_for_mfs_with_warning(self, tmp_path, real_ms_calibrated):
        script, warnings = _run(
            tmp_path, real_ms_calibrated, specmode="mfs", nchan=16, outframe="LSRK"
        )
        assert "nchan" not in script
        assert "outframe" not in script
        assert any("cube args" in w for w in warnings)

    def test_no_cube_args_no_warning(self, tmp_path, real_ms_calibrated):
        script, warnings = _run(tmp_path, real_ms_calibrated, specmode="mfs")
        assert not any("cube args" in w for w in warnings)
        assert "nchan" not in script

    def test_partial_cube_args_omits_unset(self, tmp_path, real_ms_calibrated):
        script, _ = _run(tmp_path, real_ms_calibrated, specmode="cube", nchan=8)
        assert "nchan        = 8" in script
        assert "start" not in script
        assert "width" not in script
        assert "outframe" not in script


class TestConvergence:
    def test_script_requests_compact_summary_and_checks_convergence(
        self, tmp_path, real_ms_calibrated
    ):
        script, _ = _run(tmp_path, real_ms_calibrated)
        assert "fullsummary  = False" in script
        assert "summary = tclean(" in script
        assert 'summary.get("stopcode")' in script
        assert "DID NOT CONVERGE" in script

    def test_convergence_classifier(self):
        from ms_modify.tclean import _convergence

        code, _desc, converged, warn = _convergence({"stopcode": 2})
        assert code == 2 and converged and warn is None

        code, _desc, converged, warn = _convergence({"stopcode": 1})
        assert code == 1 and not converged and "did NOT converge" in warn

        code, _desc, converged, warn = _convergence(None)
        assert code is None and not converged and "no summary dict" in warn


class TestCorrectedDataGuardrail:
    """Both real outcomes of the CORRECTED_DATA check, against real MSs."""

    def test_raises_when_corrected_data_is_genuinely_absent(self, tmp_path, real_ms_raw):
        from ms_inspect.exceptions import InsufficientMetadataError
        from ms_modify.tclean import run

        workdir = tmp_path / "work"
        workdir.mkdir()
        with pytest.raises(InsufficientMetadataError, match="CORRECTED_DATA column not found"):
            run(
                real_ms_raw,
                str(workdir / "img"),
                field="0",
                workdir=str(workdir),
                execute=False,
            )

    def test_no_warning_when_corrected_data_is_genuinely_present(
        self, tmp_path, real_ms_calibrated
    ):
        _, warnings = _run(tmp_path, real_ms_calibrated)
        assert not any("Could not verify" in w for w in warnings)

    def test_datacolumn_data_succeeds_when_only_data_exists(self, tmp_path, real_ms_raw):
        from ms_modify.server import TcleanInput
        from ms_modify.tclean import run

        workdir = tmp_path / "work"
        workdir.mkdir()
        res = run(
            real_ms_raw,
            str(workdir / "split_img"),
            field="0",
            workdir=str(workdir),
            datacolumn="data",
            execute=False,
        )
        assert res["status"] == "ok"
        script = Path(res["data"]["script_path"]["value"]).read_text()
        assert "datacolumn   = 'data'," in script
        assert not any("Could not verify" in w for w in res["warnings"])

        # Schema validates datacolumn='data' and 'corrected'
        inp = TcleanInput(
            ms_path=real_ms_raw,
            imagename=str(workdir / "split_img"),
            field="0",
            workdir=str(workdir),
            datacolumn="data",
        )
        assert inp.datacolumn == "data"

    def test_datacolumn_data_matches_data_spw_amp_severity_provenance(self, tmp_path, real_ms_raw):
        from ms_inspect.util.stage_log import record_stage
        from ms_modify.tclean import run

        workdir = tmp_path / "work"
        workdir.mkdir()
        record_stage(
            str(workdir),
            "spw_amp_severity",
            real_ms_raw,
            {"datacolumn": "DATA", "spw": "0"},
        )
        res = run(
            real_ms_raw,
            str(workdir / "split_img"),
            field="0",
            spw="0~1",
            workdir=str(workdir),
            datacolumn="data",
            execute=False,
        )
        assert any("SPW provenance mismatch" in w for w in res["warnings"])


class TestScalesAndAsp:
    def test_multiscale_scales_rendered(self, tmp_path, real_ms_calibrated):
        script, warnings = _run(
            tmp_path, real_ms_calibrated, deconvolver="multiscale", scales=[0, 5, 15]
        )
        assert "deconvolver  = 'multiscale'" in script
        assert "scales       = [0, 5, 15]" in script
        assert not any("no scales" in w or "ignored: deconvolver" in w for w in warnings)

    def test_scales_ignored_for_hogbom_with_warning(self, tmp_path, real_ms_calibrated):
        script, warnings = _run(tmp_path, real_ms_calibrated, scales=[0, 5])
        assert "scales       =" not in script
        assert any("scales=[0, 5] ignored" in w for w in warnings)

    def test_multiscale_without_scales_warns(self, tmp_path, real_ms_calibrated):
        _, warnings = _run(tmp_path, real_ms_calibrated, deconvolver="multiscale")
        assert any("no scales" in w for w in warnings)

    def test_asp_warns_cost(self, tmp_path, real_ms_calibrated):
        script, warnings = _run(tmp_path, real_ms_calibrated, deconvolver="asp")
        assert "deconvolver  = 'asp'" in script
        assert any("'asp' is expensive" in w for w in warnings)

    def test_hogbom_no_scale_or_asp_warning(self, tmp_path, real_ms_calibrated):
        _, warnings = _run(tmp_path, real_ms_calibrated)
        assert not any(
            "no scales" in w or "ignored: deconvolver" in w or "is expensive" in w for w in warnings
        )


class TestMtmfsNtermsAndPathguard:
    """CR-4 & CR-11b: mtmfs default nterms=None -> .image.tt0, nterms=1 -> .image, and imagename pathguard."""

    def test_mtmfs_nterms_none_records_tt0(self, tmp_path, real_ms_calibrated):
        script, _ = _run(tmp_path, real_ms_calibrated, deconvolver="mtmfs", nterms=None)
        assert '_image = imagename + (".image.tt0" if True else ".image")' in script
        assert "nterms       =" not in script

    def test_mtmfs_nterms_two_records_tt0(self, tmp_path, real_ms_calibrated):
        script, _ = _run(tmp_path, real_ms_calibrated, deconvolver="mtmfs", nterms=2)
        assert '_image = imagename + (".image.tt0" if True else ".image")' in script
        assert "nterms       = 2," in script

    def test_mtmfs_nterms_one_records_plain_image(self, tmp_path, real_ms_calibrated):
        script, _ = _run(tmp_path, real_ms_calibrated, deconvolver="mtmfs", nterms=1)
        assert '_image = imagename + (".image.tt0" if False else ".image")' in script
        assert "nterms       = 1," in script

    def test_execute_mtmfs_nterms_none_checks_tt0(self, tmp_path, real_ms_calibrated, monkeypatch):
        import casatasks

        from ms_modify.tclean import run

        workdir = tmp_path / "work_exec"
        workdir.mkdir()
        img_prefix = workdir / "mtmfs_default"

        def fake_tclean(**kwargs):
            # CASA default nterms=2 writes .image.tt0, NOT .image
            (Path(kwargs["imagename"] + ".image.tt0")).mkdir()
            return {"stopcode": 2}

        monkeypatch.setattr(casatasks, "tclean", fake_tclean)
        res = run(
            real_ms_calibrated,
            str(img_prefix),
            field="0",
            deconvolver="mtmfs",
            nterms=None,
            workdir=str(workdir),
            execute=True,
        )
        assert res["status"] == "ok"
        assert res["data"]["completed"]["value"] is True

    def test_imagename_outside_or_equal_to_workdir_refused(self, tmp_path, real_ms_calibrated):
        from ms_inspect.exceptions import ComputationError
        from ms_modify.tclean import run

        workdir = tmp_path / "work_guard"
        workdir.mkdir()
        outside = tmp_path / "outside_img"

        with pytest.raises(ComputationError, match="not inside workdir"):
            run(
                real_ms_calibrated,
                str(outside),
                field="0",
                workdir=str(workdir),
                execute=False,
            )
        with pytest.raises(ComputationError, match="equals workdir"):
            run(
                real_ms_calibrated,
                str(workdir),
                field="0",
                workdir=str(workdir),
                execute=False,
            )
        # Ensure no script was written on refused calls
        assert list(workdir.glob("tclean_*.py")) == []

    def test_phasecenter_and_outlierfile_written_to_script(self, tmp_path, real_ms_calibrated):
        from ms_inspect.exceptions import ComputationError
        from ms_modify.tclean import run

        workdir = tmp_path / "work_peel"
        workdir.mkdir()
        outlier = workdir / "outliers.txt"
        outlier.write_text(
            "imagename=out1\nimsize=[128,128]\nphasecenter=J2000 03h30m26.21s +30d03m44.6s\n"
        )

        res = run(
            real_ms_calibrated,
            str(workdir / "peel_src"),
            field="0",
            deconvolver="mtmfs",
            nterms=2,
            gridder="standard",
            phasecenter="J2000 03h30m26.21s +30d03m44.6s",
            outlierfile=str(outlier),
            workdir=str(workdir),
            execute=False,
        )
        assert res["status"] == "ok"
        script = Path(res["data"]["script_path"]["value"]).read_text()
        assert "phasecenter  = 'J2000 03h30m26.21s +30d03m44.6s'" in script
        assert f"outlierfile  = {str(outlier.resolve())!r}" in script

        with pytest.raises(ComputationError, match="outlierfile does not exist"):
            run(
                real_ms_calibrated,
                str(workdir / "peel_missing"),
                field="0",
                outlierfile=str(workdir / "does_not_exist.txt"),
                workdir=str(workdir),
                execute=False,
            )

        # gridder='mosaic' + outlierfile missing gridder=standard warns against MosaicFTNew abort
        res_warn = run(
            real_ms_calibrated,
            str(workdir / "mosaic_out_warn"),
            field="0",
            gridder="mosaic",
            pblimit=-0.01,
            pbmask=0.1,
            outlierfile=str(outlier),
            workdir=str(workdir),
            execute=False,
        )
        assert any("MosaicFTNew" in w for w in res_warn["warnings"])

    def test_preflight_warning_when_applycal_target_lacks_spectrum_check(
        self, tmp_path, real_ms_calibrated
    ):
        from ms_inspect.util.stage_log import record_stage
        from ms_modify.tclean import run

        workdir = tmp_path / "work_postcal_warn"
        workdir.mkdir()

        # No stage_log yet (standalone imaging): no missing-spectrum warning.
        res_standalone = run(
            real_ms_calibrated,
            str(workdir / "standalone_img"),
            field="0",
            workdir=str(workdir),
            execute=False,
        )
        assert not any(
            "Pre-imaging target spectrum check missing" in w for w in res_standalone["warnings"]
        )

        # After applycal on target MS without subsequent spectrum check: warning fires.
        # Field 1 (J1331+3030) carries the fixture's TARGET intent.
        record_stage(str(workdir), "applycal", real_ms_calibrated, {"field": "1"})
        res_unverified = run(
            real_ms_calibrated,
            str(workdir / "unverified_img"),
            field="1",
            workdir=str(workdir),
            execute=False,
        )
        assert any(
            "Pre-imaging target spectrum check missing" in w for w in res_unverified["warnings"]
        )

        # Once ms_spw_amp_severity (CORRECTED_DATA) runs on the target field: warning clears.
        record_stage(
            str(workdir),
            "spw_amp_severity",
            real_ms_calibrated,
            {"datacolumn": "CORRECTED_DATA", "field": "J1331+3030"},
        )
        res_verified = run(
            real_ms_calibrated,
            str(workdir / "verified_img"),
            field="1",
            workdir=str(workdir),
            execute=False,
        )
        assert not any(
            "Pre-imaging target spectrum check missing" in w for w in res_verified["warnings"]
        )


class TestTcleanHygieneAndArchive:
    def test_next_script_path_versions_retries_without_clobber(self, tmp_path, real_ms_calibrated):
        from ms_modify.tclean import run

        wd = tmp_path / "work"
        wd.mkdir()
        r1 = run(real_ms_calibrated, str(wd / "mos"), field="0", workdir=str(wd), execute=False)
        r2 = run(real_ms_calibrated, str(wd / "mos"), field="0", workdir=str(wd), execute=False)
        p1 = Path(r1["data"]["script_path"]["value"])
        p2 = Path(r2["data"]["script_path"]["value"])
        assert p1.name == "tclean_mos.py"
        assert p2.name == "tclean_mos_2.py"
        assert p1.is_file() and p2.is_file()

    def test_spw_normalization_and_param_validation(self, tmp_path, real_ms_calibrated):
        from ms_inspect.exceptions import ComputationError
        from ms_modify.tclean import run

        wd = tmp_path / "work"
        wd.mkdir()

        res = run(
            real_ms_calibrated,
            str(wd / "spw_list"),
            field="0",
            spw="[0, 1]",
            savemodel="none",
            imsize=[256],
            workdir=str(wd),
            execute=False,
        )
        script = Path(res["data"]["script_path"]["value"]).read_text()
        assert "spw          = '0,1'," in script
        assert "savemodel    = 'none'," in script
        assert "imsize       = [256]," in script

        res_semi = run(
            real_ms_calibrated,
            str(wd / "spw_semi"),
            field="0",
            spw="0;1",
            workdir=str(wd),
            execute=False,
        )
        script_semi = Path(res_semi["data"]["script_path"]["value"]).read_text()
        assert "spw          = '0,1'," in script_semi
        assert "savemodel    = 'modelcolumn'," in script_semi

        with pytest.raises(ComputationError, match="Unsupported savemodel"):
            run(
                real_ms_calibrated,
                str(wd / "bad_sm"),
                field="0",
                savemodel="invalid",
                workdir=str(wd),
                execute=False,
            )

        for bad_imsize in ([], [0, 512], [-128, 128], [64, 64, 64], [True, 64]):
            with pytest.raises(ComputationError, match="imsize"):
                run(
                    real_ms_calibrated,
                    str(wd / "bad_im"),
                    field="0",
                    imsize=bad_imsize,
                    workdir=str(wd),
                    execute=False,
                )

    def test_atomic_archive_moves_products_preserves_mask_and_guards_ms(self, tmp_path):
        from ms_modify.tclean import _archive_tclean_products

        wd = tmp_path / "work"
        wd.mkdir()
        img = str(wd / "mos")
        (wd / "mos.image.tt0").mkdir()
        (wd / "mos.pb.tt0").mkdir()
        (wd / "mos.alpha").mkdir()
        (wd / "mos.beta").mkdir()
        (wd / "mos.alpha.error").mkdir()
        (wd / "mos.mask").mkdir()
        (wd / "mos.notes.txt").write_text("unrelated")

        moved1 = _archive_tclean_products(str(wd), img, input_mask=str(wd / "mos.mask"))
        assert (wd / "mos.mask").is_dir()  # input mask preserved
        assert (wd / "mos.notes.txt").is_file()  # non-product preserved
        for suf in (".image.tt0", ".pb.tt0", ".alpha", ".beta", ".alpha.error"):
            assert not (wd / f"mos{suf}").exists()
            dst = wd / "rejected" / f"mos.attempt1{suf}"
            assert dst.is_dir()
            assert moved1[str(wd / f"mos{suf}")] == str(dst)

        # Second archive increments attempt number cleanly.
        (wd / "mos.image.tt0").mkdir()
        moved2 = _archive_tclean_products(str(wd), img)
        assert moved2[str(wd / "mos.image.tt0")] == str(wd / "rejected" / "mos.attempt2.image.tt0")

        # MS table.info guard refuses to touch a Measurement Set.
        fake_ms_prod = wd / "mos.image"
        fake_ms_prod.mkdir()
        (fake_ms_prod / "table.info").write_text("Type = Measurement Set\n")
        with pytest.raises(RuntimeError, match="Measurement Set"):
            _archive_tclean_products(str(wd), img)
        assert fake_ms_prod.is_dir()

    def test_execute_prearchives_and_auto_quarantines_only_diverged_runs(
        self, tmp_path, real_ms_calibrated, monkeypatch
    ):
        import sys
        import types

        from ms_inspect.util.stage_log import completed_stages, read_stage_log
        from ms_modify.tclean import run

        # 1. stopcode=5 with niter>0: pre-archives prior attempt, then auto-quarantines
        #    diverged output into rejected/ and records original path (exists=False) in stage_log.
        wd_div = tmp_path / "work_div"
        wd_div.mkdir()
        (wd_div / "mos.image.tt0").mkdir()
        (wd_div / "mos.residual.tt0").mkdir()

        def fake_tclean_div(**kwargs):
            (Path(kwargs["imagename"] + ".image.tt0")).mkdir()
            (Path(kwargs["imagename"] + ".pb.tt0")).mkdir()
            (Path(kwargs["imagename"] + ".alpha")).mkdir()
            return {"stopcode": 5}

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(tclean=fake_tclean_div))
        res_div = run(
            real_ms_calibrated,
            str(wd_div / "mos"),
            field="0",
            deconvolver="mtmfs",
            nterms=2,
            niter=1000,
            workdir=str(wd_div),
            execute=True,
        )
        assert res_div["status"] == "ok"
        assert res_div["data"]["converged"]["value"] is False
        assert res_div["data"]["stopcode"]["value"] == 5
        # Prior attempt archived as attempt1; diverged run quarantined as attempt2.
        assert (wd_div / "rejected" / "mos.attempt1.image.tt0").is_dir()
        q_img = wd_div / "rejected" / "mos.attempt2.image.tt0"
        assert q_img.is_dir()
        assert (wd_div / "rejected" / "mos.attempt2.alpha").is_dir()
        assert res_div["data"]["quarantined_to"]["value"] == str(q_img)
        # Top-level image no longer exists -> stage_log marks exists=False -> NOT completed!
        assert not (wd_div / "mos.image.tt0").exists()
        entries = read_stage_log(wd_div)
        assert len(entries) == 1
        assert entries[0]["product"] == str(wd_div / "mos.image.tt0")
        assert entries[0]["exists"] is False
        assert entries[0]["measurement"]["quarantined_to"] == str(q_img)
        assert entries[0]["measurement"]["stopcode"] == 5
        assert "tclean" not in completed_stages(entries)

        # 2. stopcode=1 (hit niter) is NOT quarantined.
        wd_niter = tmp_path / "work_niter"
        wd_niter.mkdir()

        def fake_tclean_stop1(**kwargs):
            (Path(kwargs["imagename"] + ".image")).mkdir()
            return {"stopcode": 1}

        monkeypatch.setitem(
            sys.modules, "casatasks", types.SimpleNamespace(tclean=fake_tclean_stop1)
        )
        res_s1 = run(
            real_ms_calibrated,
            str(wd_niter / "img"),
            field="0",
            niter=100,
            workdir=str(wd_niter),
            execute=True,
        )
        assert (wd_niter / "img.image").is_dir()
        assert not (wd_niter / "rejected").exists()
        assert "quarantined_to" not in res_s1["data"]

        # 3. niter=0 is NEVER quarantined (even if stopcode were 5/6).
        wd_dirty = tmp_path / "work_dirty"
        wd_dirty.mkdir()
        monkeypatch.setitem(
            sys.modules,
            "casatasks",
            types.SimpleNamespace(
                tclean=lambda **kw: (Path(kw["imagename"] + ".image").mkdir(), {"stopcode": 5})[1]
            ),
        )
        run(
            real_ms_calibrated,
            str(wd_dirty / "dirty"),
            field="0",
            niter=0,
            workdir=str(wd_dirty),
            execute=True,
        )
        assert (wd_dirty / "dirty.image").is_dir()
        assert not (wd_dirty / "rejected").exists()

    def test_generated_script_quarantines_diverged_stopcode6(
        self, tmp_path, real_ms_calibrated, monkeypatch
    ):
        import sys
        import types

        from ms_inspect.util.stage_log import completed_stages, read_stage_log
        from ms_modify.tclean import run

        wd = tmp_path / "work_script_div"
        wd.mkdir()
        res = run(
            real_ms_calibrated,
            str(wd / "img"),
            field="0",
            niter=500,
            workdir=str(wd),
            execute=False,
        )
        script_path = Path(res["data"]["script_path"]["value"])

        def fake_tclean(**kwargs):
            (Path(kwargs["imagename"] + ".image")).mkdir()
            (Path(kwargs["imagename"] + ".pb")).mkdir()
            return {"stopcode": 6}

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(tclean=fake_tclean))
        ns: dict = {}
        saved_env = dict(os.environ)
        try:
            exec(compile(script_path.read_text(), str(script_path), "exec"), ns)
        finally:
            for k in list(os.environ):
                if k not in saved_env:
                    del os.environ[k]
            for k, v in saved_env.items():
                if os.environ.get(k) != v:
                    os.environ[k] = v

        assert not (wd / "img.image").exists()
        q_img = wd / "rejected" / "img.attempt1.image"
        assert q_img.is_dir()
        assert (wd / "rejected" / "img.attempt1.pb").is_dir()
        entries = read_stage_log(wd)
        assert len(entries) == 1
        assert entries[0]["product"] == str(wd / "img.image")
        assert entries[0]["exists"] is False
        assert entries[0]["measurement"]["quarantined_to"] == str(q_img)
        assert "tclean" not in completed_stages(entries)


class TestTcleanGeometryAndProvenanceWarnings:
    def test_mosaic_wildcard_phasecenter_ra_wrap_and_fov_warnings(
        self, tmp_path, real_ms_calibrated_copy
    ):
        import math

        import numpy as np

        from ms_inspect.exceptions import ComputationError
        from ms_inspect.util.casa_context import open_table
        from ms_modify.tclean import run

        # Add 4 mosaic pointings PER_FIELD_1..4 wrapping across RA=0h (359.5 deg .. 0.5 deg)
        # and Dec=+30.0 deg .. +31.0 deg (1 deg x 1 deg span).
        with open_table(str(Path(real_ms_calibrated_copy) / "FIELD"), read_only=False) as tb:
            orig_n = tb.nrows()
            base_dir = tb.getcell("PHASE_DIR", 0)
            base_time = tb.getcell("TIME", 0)
            pointings = [
                ("PER_FIELD_1", 359.5, 30.0),
                ("PER_FIELD_2", 359.8, 30.3),
                ("PER_FIELD_3", 0.2, 30.7),
                ("PER_FIELD_4", 0.5, 31.0),
            ]
            tb.addrows(len(pointings))
            for k, (name, ra_deg, dec_deg) in enumerate(pointings):
                row = orig_n + k
                pdir = np.array(base_dir, copy=True)
                pdir[0, 0] = math.radians(ra_deg)
                pdir[1, 0] = math.radians(dec_deg)
                tb.putcell("NAME", row, name)
                tb.putcell("CODE", row, "")
                tb.putcell("TIME", row, base_time)
                tb.putcell("NUM_POLY", row, 0)
                tb.putcell("DELAY_DIR", row, pdir)
                tb.putcell("PHASE_DIR", row, pdir)
                tb.putcell("REFERENCE_DIR", row, pdir)
                tb.putcell("SOURCE_ID", row, 50)
                tb.putcell("FLAG_ROW", row, False)

        wd = tmp_path / "work"
        wd.mkdir()

        # 1. Wildcard PER_FIELD_* with gridder='standard' must trigger multi-field warning!
        res_std = run(
            real_ms_calibrated_copy,
            str(wd / "std_wild"),
            field="PER_FIELD_*",
            gridder="standard",
            workdir=str(wd),
            execute=False,
        )
        assert any("gridder='standard'" in w for w in res_std["warnings"])
        # gridder='standard' skips mosaic FOV check.
        assert not any("Mosaic/PB FOV check" in w for w in res_std["warnings"])

        # 2. gridder='mosaic' with phasecenter='' raises hard ComputationError with exact
        #    circular-unwrapped bbox midpoint (RA=00h00m00.00s, Dec=+30d30m00.0s!) and
        #    first_field_offset_arcmin, AND flags undersized FOV, without writing any script.
        with pytest.raises(ComputationError) as exc_bad:
            run(
                real_ms_calibrated_copy,
                str(wd / "mos_bad"),
                field="PER_FIELD_*",
                gridder="mosaic",
                phasecenter="",
                cell="4.0arcsec",
                imsize=[1024, 1024],
                pblimit=-0.01,
                pbmask=0.1,
                nsigma=5.0,
                workdir=str(wd),
                execute=False,
            )
        msg_bad = str(exc_bad.value)
        assert "J2000 00h00m00.00s +30d30m00.0s" in msg_bad
        assert "arcmin" in msg_bad
        assert "np.str_" not in msg_bad
        assert "Mosaic/PB FOV check" in msg_bad
        assert "(centered)" in msg_bad
        assert "allow_geometry_override=True" in msg_bad
        assert not (wd / "tclean_mos_bad.py").exists()

        # 2b. Empty mosaic phasecenter is ALWAYS a hard error (cannot be overridden).
        with pytest.raises(ComputationError, match="J2000 00h00m00.00s \\+30d30m00.0s"):
            run(
                real_ms_calibrated_copy,
                str(wd / "mos_empty_pc_override"),
                field="PER_FIELD_*",
                gridder="mosaic",
                phasecenter="",
                cell="4.0arcsec",
                imsize=[3600, 3600],
                allow_geometry_override=True,
                pblimit=-0.01,
                pbmask=0.1,
                nsigma=5.0,
                workdir=str(wd),
                execute=False,
            )

        # 2c. Centered undersized mosaic raises ComputationError by default, and downgrades
        #     to a warning when allow_geometry_override=True.
        with pytest.raises(ComputationError, match="allow_geometry_override=True"):
            run(
                real_ms_calibrated_copy,
                str(wd / "mos_undersized"),
                field="PER_FIELD_*",
                gridder="mosaic",
                phasecenter="J2000 00h00m00.00s +30d30m00.0s",
                cell="4.0arcsec",
                imsize=[1024, 1024],
                pblimit=-0.01,
                pbmask=0.1,
                nsigma=5.0,
                workdir=str(wd),
                execute=False,
            )
        assert not (wd / "tclean_mos_undersized.py").exists()

        res_ovr = run(
            real_ms_calibrated_copy,
            str(wd / "mos_undersized_ovr"),
            field="PER_FIELD_*",
            gridder="mosaic",
            phasecenter="J2000 00h00m00.00s +30d30m00.0s",
            cell="4.0arcsec",
            imsize=[1024, 1024],
            allow_geometry_override=True,
            pblimit=-0.01,
            pbmask=0.1,
            nsigma=5.0,
            workdir=str(wd),
            execute=False,
        )
        assert any("Mosaic/PB FOV check" in w for w in res_ovr["warnings"])

        # 3. Centered phasecenter + full extent + 4 * PB_FWHM clears both checks!
        #    At min_freq ~ 1.0 GHz (25m dish), PB_FWHM ~ 42.1'; extent 60' + 4 * 42.1' = 228.4'
        #    -> ~3426 px at 4" (so 3600x3600 clears 4 * PB_FWHM cleanly).
        res_good = run(
            real_ms_calibrated_copy,
            str(wd / "mos_good"),
            field="PER_FIELD_*",
            gridder="mosaic",
            phasecenter="J2000 00h00m00.00s +30d30m00.0s",
            cell="4.0arcsec",
            imsize=[3600, 3600],
            pblimit=-0.01,
            pbmask=0.1,
            nsigma=5.0,
            workdir=str(wd),
            execute=False,
        )
        assert not any("defaults phasecenter" in w for w in res_good["warnings"])
        assert not any("Mosaic/PB FOV check" in w for w in res_good["warnings"])

        # 4. Severely undersized centered mosaic (fov = 256 * 4" = 17.1' < 1.5 * PB) with
        #    phasecenter set MUST raise ComputationError (Fix 2: is_small_cutout must NOT
        #    exempt gridder='mosaic').
        with pytest.raises(ComputationError, match="Mosaic/PB FOV check"):
            run(
                real_ms_calibrated_copy,
                str(wd / "mos_severe_undersized"),
                field="PER_FIELD_*",
                gridder="mosaic",
                phasecenter="J2000 00h00m00.00s +30d30m00.0s",
                cell="4.0arcsec",
                imsize=[256, 256],
                pblimit=-0.01,
                pbmask=0.1,
                nsigma=5.0,
                workdir=str(wd),
                execute=False,
            )

        # 5. Off-axis outlier cutout (> 256 px, e.g. 512x512) centered outside the mosaic
        #    footprint (~2.1 deg east of bbox center) MUST still be exempted.
        res_offaxis = run(
            real_ms_calibrated_copy,
            str(wd / "mos_offaxis_512"),
            field="PER_FIELD_*",
            gridder="mosaic",
            phasecenter="J2000 00h10m00.00s +30d30m00.0s",
            cell="4.0arcsec",
            imsize=[512, 512],
            pblimit=-0.01,
            pbmask=0.1,
            nsigma=5.0,
            workdir=str(wd),
            execute=False,
        )
        assert not any("Mosaic/PB FOV check" in w for w in res_offaxis["warnings"])

    def test_nyquist_spw_provenance_and_live_pid_warnings(self, tmp_path, real_ms_calibrated):
        import os
        import signal
        import subprocess
        import sys
        import time

        import numpy as np

        from ms_inspect.exceptions import ComputationError
        from ms_inspect.util.casa_context import open_table
        from ms_inspect.util.conversions import angular_resolution_arcsec, baselines_m
        from ms_inspect.util.stage_log import record_stage
        from ms_modify.tclean import run

        wd = tmp_path / "work"
        wd.mkdir()

        # Compute exact unprojected beam lambda/B_max for marginal-Nyquist test.
        with open_table(str(Path(real_ms_calibrated) / "SPECTRAL_WINDOW")) as tb:
            max_freq_hz = max(
                float(np.max(np.asarray(tb.getcell("CHAN_FREQ", sid), dtype=float)))
                for sid in range(tb.nrows())
            )
        with open_table(str(Path(real_ms_calibrated) / "ANTENNA")) as tb:
            pos = np.asarray(tb.getcol("POSITION"), dtype=float)
            _, _, bl = baselines_m(pos)
            max_bl_m = float(np.max(bl))
        approx_beam_arcsec = angular_resolution_arcsec(max_bl_m, max_freq_hz)

        # 1a. Strict Nyquist violation (px_per_beam < 2.0, no uvtaper) raises ComputationError.
        with pytest.raises(ComputationError) as exc_nyq:
            run(
                real_ms_calibrated,
                str(wd / "coarse"),
                field="0",
                cell="300arcsec",
                workdir=str(wd),
                execute=False,
            )
        assert "Nyquist" in str(exc_nyq.value)
        assert "allow_geometry_override=True" in str(exc_nyq.value)
        assert not (wd / "tclean_coarse.py").exists()

        # 1b. allow_geometry_override=True downgrades strict Nyquist violation to a warning.
        res_coarse_ovr = run(
            real_ms_calibrated,
            str(wd / "coarse_ovr"),
            field="0",
            cell="300arcsec",
            allow_geometry_override=True,
            workdir=str(wd),
            execute=False,
        )
        assert any("Nyquist" in w and "foreshortening" in w for w in res_coarse_ovr["warnings"])

        # 1c. Tapered call (debug_params={"tclean": {"uvtaper": [...]}}) stays warn-only.
        res_taper = run(
            real_ms_calibrated,
            str(wd / "coarse_taper"),
            field="0",
            cell="300arcsec",
            workdir=str(wd),
            execute=False,
            debug=True,
            debug_params={"tclean": {"uvtaper": ["600arcsec"]}},
        )
        assert any(
            "Nyquist cell advisory" in w and "foreshortening" in w for w in res_taper["warnings"]
        )

        # 1d. Marginal Nyquist (2.0 <= px_per_beam < 2.5) stays a warning (no error).
        marginal_cell = f"{approx_beam_arcsec / 2.2:.3f}arcsec"
        res_marginal = run(
            real_ms_calibrated,
            str(wd / "marginal"),
            field="0",
            cell=marginal_cell,
            workdir=str(wd),
            execute=False,
        )
        assert any("Nyquist cell advisory" in w for w in res_marginal["warnings"])

        # 1e. Fine cell stays silent.
        res_fine = run(
            real_ms_calibrated,
            str(wd / "fine"),
            field="0",
            cell="1.0arcsec",
            workdir=str(wd),
            execute=False,
        )
        assert not any("Nyquist" in w for w in res_fine["warnings"])

        # 2. SPW provenance warning when stage_log spw_amp_severity verified a narrower spw.
        record_stage(
            str(wd),
            "spw_amp_severity",
            real_ms_calibrated,
            {"datacolumn": "CORRECTED_DATA", "spw": "0"},
        )
        res_wider = run(
            real_ms_calibrated,
            str(wd / "wider_spw"),
            field="0",
            spw="0,1",
            workdir=str(wd),
            execute=False,
        )
        assert any("SPW provenance mismatch" in w for w in res_wider["warnings"])

        res_all = run(
            real_ms_calibrated,
            str(wd / "all_spw"),
            field="0",
            spw="",
            workdir=str(wd),
            execute=False,
        )
        assert any("SPW provenance mismatch" in w for w in res_all["warnings"])

        res_sub = run(
            real_ms_calibrated,
            str(wd / "sub_spw"),
            field="0",
            spw="0",
            workdir=str(wd),
            execute=False,
        )
        assert not any("SPW provenance mismatch" in w for w in res_sub["warnings"])

        # 3. Live tclean_*.py.pid is ALWAYS a hard ComputationError (no override);
        #    adding .rc or dead PID clears it.
        live_pid_file = wd / "tclean_other.py.pid"
        live_pid_file.write_text(f"{os.getpid()}\n")
        with pytest.raises(ComputationError) as exc_live:
            run(
                real_ms_calibrated,
                str(wd / "live_check"),
                field="0",
                spw="0",
                allow_geometry_override=True,
                workdir=str(wd),
                execute=False,
            )
        assert "Live tclean job detected" in str(exc_live.value)
        assert "tclean_other.py" in str(exc_live.value)
        assert not (wd / "tclean_live_check.py").exists()

        # Adding .rc clears the live-PID error (completed unharvested job).
        (wd / "tclean_other.py.rc").write_text("0\n")
        res_done = run(
            real_ms_calibrated,
            str(wd / "done_check"),
            field="0",
            spw="0",
            workdir=str(wd),
            execute=False,
        )
        assert not any("Live tclean job detected" in w for w in res_done["warnings"])

        # Dead PID without .rc does NOT trigger live-PID error.
        victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        victim.send_signal(signal.SIGKILL)
        victim.wait(timeout=5)
        time.sleep(0.05)
        (wd / "tclean_dead.py.pid").write_text(f"{victim.pid}\n")
        res_dead = run(
            real_ms_calibrated,
            str(wd / "dead_check"),
            field="0",
            spw="0",
            workdir=str(wd),
            execute=False,
        )
        assert not any("Live tclean job detected" in w for w in res_dead["warnings"])

    def test_heterogeneous_dish_diameter_uses_smallest_dish_and_tapered_pb(
        self, tmp_path, real_ms_calibrated_copy
    ):
        import math

        import numpy as np

        from ms_inspect.exceptions import ComputationError
        from ms_inspect.util.casa_context import open_table
        from ms_inspect.util.conversions import angular_resolution_arcsec
        from ms_modify.tclean import run

        with open_table(str(Path(real_ms_calibrated_copy) / "FIELD"), read_only=False) as tb:
            orig_n = tb.nrows()
            base_dir = tb.getcell("PHASE_DIR", 0)
            base_time = tb.getcell("TIME", 0)
            pointings = [
                ("HET_1", 150.0, 30.0),
                ("HET_2", 150.0, 30.5),
            ]
            tb.addrows(len(pointings))
            for k, (name, ra_deg, dec_deg) in enumerate(pointings):
                row = orig_n + k
                pdir = np.array(base_dir, copy=True)
                pdir[0, 0] = math.radians(ra_deg)
                pdir[1, 0] = math.radians(dec_deg)
                tb.putcell("NAME", row, name)
                tb.putcell("CODE", row, "")
                tb.putcell("TIME", row, base_time)
                tb.putcell("NUM_POLY", row, 0)
                tb.putcell("DELAY_DIR", row, pdir)
                tb.putcell("PHASE_DIR", row, pdir)
                tb.putcell("REFERENCE_DIR", row, pdir)
                tb.putcell("SOURCE_ID", row, 60)
                tb.putcell("FLAG_ROW", row, False)

        # Heterogeneous array: majority 12 m dishes plus one 7 m dish (median=12 m, min=7 m).
        with open_table(str(Path(real_ms_calibrated_copy) / "ANTENNA"), read_only=False) as tb:
            diams = [12.0] * tb.nrows()
            diams[-1] = 7.0
            tb.putcol("DISH_DIAMETER", np.asarray(diams, dtype=float))

        with open_table(str(Path(real_ms_calibrated_copy) / "SPECTRAL_WINDOW")) as tb:
            min_freq_hz = min(
                float(np.min(np.asarray(tb.getcell("CHAN_FREQ", sid), dtype=float)))
                for sid in range(tb.nrows())
            )

        pb_7m_arcmin = 1.15 * angular_resolution_arcsec(7.0, min_freq_hz) / 60.0
        pb_12m_arcmin = 1.15 * angular_resolution_arcsec(12.0, min_freq_hz) / 60.0

        wd = tmp_path / "work_het"
        wd.mkdir()

        # FOV = 450' clears 12 m (30' + 3.6 * pb_12m ~ 386') but is below 7 m (30' + 3.6 * pb_7m).
        with pytest.raises(ComputationError) as exc_het:
            run(
                real_ms_calibrated_copy,
                str(wd / "het_mos"),
                field="HET_*",
                gridder="mosaic",
                phasecenter="J2000 10h00m00.00s +30d15m00.0s",
                cell="60arcsec",
                imsize=[450, 450],
                pblimit=-0.01,
                pbmask=0.1,
                nsigma=5.0,
                workdir=str(wd),
                execute=False,
            )
        het_msg = str(exc_het.value)
        assert "Mosaic/PB FOV check" in het_msg
        assert f"PB_FWHM={pb_7m_arcmin:.1f}'" in het_msg
        assert f"PB_FWHM={pb_12m_arcmin:.1f}'" not in het_msg

        # With allow_geometry_override=True it downgrades cleanly to a warning.
        res = run(
            real_ms_calibrated_copy,
            str(wd / "het_mos_ovr"),
            field="HET_*",
            gridder="mosaic",
            phasecenter="J2000 10h00m00.00s +30d15m00.0s",
            cell="60arcsec",
            imsize=[450, 450],
            allow_geometry_override=True,
            pblimit=-0.01,
            pbmask=0.1,
            nsigma=5.0,
            workdir=str(wd),
            execute=False,
        )
        fov_warns = [w for w in res["warnings"] if "Mosaic/PB FOV check" in w]
        assert fov_warns
        assert f"PB_FWHM={pb_7m_arcmin:.1f}'" in fov_warns[0]
        assert f"PB_FWHM={pb_12m_arcmin:.1f}'" not in fov_warns[0]

    def test_colocated_multi_eb_fields_do_not_trigger_mosaic_warnings(
        self, tmp_path, real_ms_calibrated_copy
    ):
        import math

        import numpy as np

        from ms_inspect.util.casa_context import open_table
        from ms_modify.tclean import run

        with open_table(str(Path(real_ms_calibrated_copy) / "FIELD"), read_only=False) as tb:
            orig_n = tb.nrows()
            base_dir = tb.getcell("PHASE_DIR", 0)
            base_time = tb.getcell("TIME", 0)
            tb.addrows(2)
            for k, name in enumerate(("MULTIEB_1", "MULTIEB_2")):
                row = orig_n + k
                pdir = np.array(base_dir, copy=True)
                pdir[0, 0] = math.radians(150.0)
                pdir[1, 0] = math.radians(30.0)
                tb.putcell("NAME", row, name)
                tb.putcell("CODE", row, "")
                tb.putcell("TIME", row, base_time)
                tb.putcell("NUM_POLY", row, 0)
                tb.putcell("DELAY_DIR", row, pdir)
                tb.putcell("PHASE_DIR", row, pdir)
                tb.putcell("REFERENCE_DIR", row, pdir)
                tb.putcell("SOURCE_ID", row, 61)
                tb.putcell("FLAG_ROW", row, False)

        wd = tmp_path / "work_coloc"
        wd.mkdir()

        res_std = run(
            real_ms_calibrated_copy,
            str(wd / "coloc_std"),
            field="MULTIEB_*",
            gridder="standard",
            phasecenter="",
            cell="4.0arcsec",
            imsize=[512, 512],
            workdir=str(wd),
            execute=False,
        )
        assert not any("gridder='standard'" in w for w in res_std["warnings"])

        res_mos = run(
            real_ms_calibrated_copy,
            str(wd / "coloc_mos"),
            field="MULTIEB_*",
            gridder="mosaic",
            phasecenter="",
            cell="4.0arcsec",
            imsize=[512, 512],
            pblimit=-0.01,
            pbmask=0.1,
            nsigma=5.0,
            workdir=str(wd),
            execute=False,
        )
        assert not any("defaults phasecenter" in w for w in res_mos["warnings"])
        assert not any("Mosaic/PB FOV check" in w for w in res_mos["warnings"])

    def test_sky_angle_cutout_replaces_256px_magic_number(self, tmp_path, real_ms_calibrated_copy):
        import math

        import numpy as np

        from ms_inspect.exceptions import ComputationError
        from ms_inspect.util.casa_context import open_table
        from ms_modify.tclean import run

        with open_table(str(Path(real_ms_calibrated_copy) / "FIELD"), read_only=False) as tb:
            orig_n = tb.nrows()
            base_dir = tb.getcell("PHASE_DIR", 0)
            base_time = tb.getcell("TIME", 0)
            pointings = [
                ("CMP_1", 150.0, 30.0),
                ("CMP_2", 150.0, 30.5),
            ]
            tb.addrows(len(pointings))
            for k, (name, ra_deg, dec_deg) in enumerate(pointings):
                row = orig_n + k
                pdir = np.array(base_dir, copy=True)
                pdir[0, 0] = math.radians(ra_deg)
                pdir[1, 0] = math.radians(dec_deg)
                tb.putcell("NAME", row, name)
                tb.putcell("CODE", row, "")
                tb.putcell("TIME", row, base_time)
                tb.putcell("NUM_POLY", row, 0)
                tb.putcell("DELAY_DIR", row, pdir)
                tb.putcell("PHASE_DIR", row, pdir)
                tb.putcell("REFERENCE_DIR", row, pdir)
                tb.putcell("SOURCE_ID", row, 62)
                tb.putcell("FLAG_ROW", row, False)

        wd = tmp_path / "work_cutout"
        wd.mkdir()
        center = "J2000 10h00m00.00s +30d15m00.0s"

        # 1. Compact-array mosaic (imsize=192 <= 256, but FOV = 192 * 40" = 128' >= 1.5 * PB ~ 71')
        #    MUST still get gridder='standard' warning and Mosaic/PB FOV hard error.
        res_cmp_std = run(
            real_ms_calibrated_copy,
            str(wd / "cmp_std"),
            field="CMP_*",
            gridder="standard",
            phasecenter=center,
            cell="40arcsec",
            imsize=[192, 192],
            workdir=str(wd),
            execute=False,
        )
        assert any("gridder='standard'" in w for w in res_cmp_std["warnings"])

        with pytest.raises(ComputationError, match="Mosaic/PB FOV check"):
            run(
                real_ms_calibrated_copy,
                str(wd / "cmp_mos"),
                field="CMP_*",
                gridder="mosaic",
                phasecenter=center,
                cell="40arcsec",
                imsize=[192, 192],
                pblimit=-0.01,
                pbmask=0.1,
                nsigma=5.0,
                workdir=str(wd),
                execute=False,
            )

        # 2. High-res small-angle cutout (512x512 > 256, FOV = 512 * 2" = 17.1' < 1.5 * PB):
        #    - gridder='standard' STILL skips the multi-field warning (Block 4 keeps is_small_cutout).
        #    - gridder='mosaic' MUST raise ComputationError (Fix 2: is_small_cutout does NOT
        #      exempt centered mosaic calls; only off_axis_cutout does).
        res_cut_std = run(
            real_ms_calibrated_copy,
            str(wd / "cut_std"),
            field="CMP_*",
            gridder="standard",
            phasecenter=center,
            cell="2.0arcsec",
            imsize=[512, 512],
            workdir=str(wd),
            execute=False,
        )
        assert not any("gridder='standard'" in w for w in res_cut_std["warnings"])

        with pytest.raises(ComputationError, match="Mosaic/PB FOV check"):
            run(
                real_ms_calibrated_copy,
                str(wd / "cut_mos"),
                field="CMP_*",
                gridder="mosaic",
                phasecenter=center,
                cell="2.0arcsec",
                imsize=[512, 512],
                pblimit=-0.01,
                pbmask=0.1,
                nsigma=5.0,
                workdir=str(wd),
                execute=False,
            )

    def test_subband_cube_uses_cube_frequency_bounds_instead_of_full_spw(
        self, tmp_path, real_ms_calibrated_copy
    ):
        import math

        import numpy as np

        from ms_inspect.exceptions import ComputationError
        from ms_inspect.util.casa_context import open_table
        from ms_inspect.util.conversions import angular_resolution_arcsec
        from ms_modify.tclean import run

        # Wideband SPW 0 spanning 856-1712 MHz.
        with open_table(
            str(Path(real_ms_calibrated_copy) / "SPECTRAL_WINDOW"), read_only=False
        ) as tb:
            n_ch = len(tb.getcell("CHAN_FREQ", 0))
            tb.putcell("CHAN_FREQ", 0, np.linspace(856e6, 1712e6, n_ch))

        with open_table(str(Path(real_ms_calibrated_copy) / "FIELD"), read_only=False) as tb:
            orig_n = tb.nrows()
            base_dir = tb.getcell("PHASE_DIR", 0)
            base_time = tb.getcell("TIME", 0)
            pointings = [
                ("HI_1", 150.0, 30.0),
                ("HI_2", 150.0, 30.5),
            ]
            tb.addrows(len(pointings))
            for k, (name, ra_deg, dec_deg) in enumerate(pointings):
                row = orig_n + k
                pdir = np.array(base_dir, copy=True)
                pdir[0, 0] = math.radians(ra_deg)
                pdir[1, 0] = math.radians(dec_deg)
                tb.putcell("NAME", row, name)
                tb.putcell("CODE", row, "")
                tb.putcell("TIME", row, base_time)
                tb.putcell("NUM_POLY", row, 0)
                tb.putcell("DELAY_DIR", row, pdir)
                tb.putcell("PHASE_DIR", row, pdir)
                tb.putcell("REFERENCE_DIR", row, pdir)
                tb.putcell("SOURCE_ID", row, 63)
                tb.putcell("FLAG_ROW", row, False)

        wd = tmp_path / "work_cube_bounds"
        wd.mkdir()
        center = "J2000 10h00m00.00s +30d15m00.0s"
        pb_1418_arcmin = 1.15 * angular_resolution_arcsec(25.0, 1418e6) / 60.0

        # 1. Undersized mosaic sub-band cube raises ComputationError with min_freq=1.418 GHz.
        with pytest.raises(ComputationError) as exc_fov:
            run(
                real_ms_calibrated_copy,
                str(wd / "cube_fov_warn"),
                field="HI_*",
                spw="0",
                specmode="cube",
                start="1418MHz",
                width="0.1MHz",
                nchan=40,
                gridder="mosaic",
                phasecenter=center,
                cell="30arcsec",
                imsize=[200, 200],
                pblimit=-0.01,
                pbmask=0.1,
                nsigma=5.0,
                workdir=str(wd),
                execute=False,
            )
        fov_msg = str(exc_fov.value)
        assert "Mosaic/PB FOV check" in fov_msg
        assert "min_freq=1.418 GHz" in fov_msg
        assert f"PB_FWHM={pb_1418_arcmin:.1f}'" in fov_msg
        assert "0.856 GHz" not in fov_msg

        # 2. FOV = 160' clears 30' + 3.6 * PB(1418 MHz) (~150') even though it would fail at 856 MHz (~229').
        res_fov_ok = run(
            real_ms_calibrated_copy,
            str(wd / "cube_fov_ok"),
            field="HI_*",
            spw="0",
            specmode="cube",
            start="1418MHz",
            width="0.1MHz",
            nchan=40,
            gridder="mosaic",
            phasecenter=center,
            cell="30arcsec",
            imsize=[320, 320],
            pblimit=-0.01,
            pbmask=0.1,
            nsigma=5.0,
            workdir=str(wd),
            execute=False,
        )
        assert not any("Mosaic/PB FOV check" in w for w in res_fov_ok["warnings"])

        # 3. Nyquist check uses max_freq=1.422 GHz (not 1.712 GHz), including negative width.
        with pytest.raises(ComputationError) as exc_nyq:
            run(
                real_ms_calibrated_copy,
                str(wd / "cube_nyq"),
                field="0",
                spw="0",
                specmode="cube",
                start="1418MHz",
                width="0.1MHz",
                nchan=40,
                cell="300arcsec",
                workdir=str(wd),
                execute=False,
            )
        nyq_msg = str(exc_nyq.value)
        assert "Nyquist" in nyq_msg
        assert "max_freq=1.422 GHz" in nyq_msg
        assert "1.712 GHz" not in nyq_msg

        with pytest.raises(ComputationError) as exc_nyq_neg:
            run(
                real_ms_calibrated_copy,
                str(wd / "cube_nyq_neg"),
                field="0",
                spw="0",
                specmode="cube",
                start="1422MHz",
                width="-0.1MHz",
                nchan=40,
                cell="300arcsec",
                workdir=str(wd),
                execute=False,
            )
        assert "max_freq=1.422 GHz" in str(exc_nyq_neg.value)

        # 4. Non-frequency (velocity) cube falls back to full SPW [0.856, 1.712] GHz.
        with pytest.raises(ComputationError) as exc_vel:
            run(
                real_ms_calibrated_copy,
                str(wd / "cube_vel"),
                field="0",
                spw="0",
                specmode="cube",
                start="10km/s",
                width="1km/s",
                nchan=40,
                cell="300arcsec",
                workdir=str(wd),
                execute=False,
            )
        assert "max_freq=1.712 GHz" in str(exc_vel.value)

    def test_phasecenter_non_j2000_frames_and_malformed_errors(self, tmp_path, real_ms_calibrated):
        import math

        from ms_inspect.exceptions import ComputationError
        from ms_modify.tclean import _parse_phasecenter, run

        # 1. CASA colon-RA / dot-Dec syntax and 2-token frameless strings parse to expected J2000 rad.
        pc_dot = _parse_phasecenter("03:26:24.16 +30.35.59.4", [], [])
        assert pc_dot is not None
        assert math.degrees(pc_dot[0]) == pytest.approx((3 + 26 / 60 + 24.16 / 3600) * 15, abs=1e-4)
        assert math.degrees(pc_dot[1]) == pytest.approx(30 + 35 / 60 + 59.4 / 3600, abs=1e-4)

        # Colon-separated Declination and FK5 are rejected by _parse_phasecenter too.
        assert _parse_phasecenter("J2000 03:26:24.16 +30:35:59.4", [], []) is None
        assert _parse_phasecenter("FK5 03h26m24.16s +30d35m59.4s", [], []) is None

        # 2. B1950 -> J2000 conversion via casatools.measures (precession ~ +0.76 deg RA, +0.17 deg Dec).
        pc_b1950 = _parse_phasecenter("B1950 03h23m18s +30d25m30s", [], [])
        assert pc_b1950 is not None
        assert math.degrees(pc_b1950[0]) == pytest.approx(51.5935, abs=0.02)
        assert math.degrees(pc_b1950[1]) == pytest.approx(30.5994, abs=0.02)

        # 3. GALACTIC -> J2000 conversion via casatools.measures.
        pc_gal = _parse_phasecenter("GALACTIC 158.0deg -21.0deg", [], [])
        assert pc_gal is not None
        assert math.degrees(pc_gal[0]) == pytest.approx(51.6496, abs=0.05)
        assert math.degrees(pc_gal[1]) == pytest.approx(31.1069, abs=0.05)

        wd = tmp_path / "work_pc"
        wd.mkdir()

        # Valid dot-separated Dec, B1950, and GALACTIC phasecenters succeed in run().
        res_dot = run(
            real_ms_calibrated,
            str(wd / "dot_dec_img"),
            field="0",
            phasecenter="J2000 03:26:24.16 +30.35.59.4",
            workdir=str(wd),
            execute=False,
        )
        assert res_dot["status"] == "ok"

        res_b = run(
            real_ms_calibrated,
            str(wd / "b1950_img"),
            field="0",
            phasecenter="B1950 03h23m18s +30d25m30s",
            workdir=str(wd),
            execute=False,
        )
        assert res_b["status"] == "ok"

        res_g = run(
            real_ms_calibrated,
            str(wd / "gal_img"),
            field="0",
            phasecenter="GALACTIC 158.0deg -21.0deg",
            workdir=str(wd),
            execute=False,
        )
        assert res_g["status"] == "ok"

        # 4. Colon-separated Declination raises ComputationError mentioning hours/degrees.
        with pytest.raises(ComputationError) as exc_colon_dec:
            run(
                real_ms_calibrated,
                str(wd / "colon_dec_img"),
                field="0",
                gridder="standard",
                phasecenter="J2000 03:26:24.16 +30:35:59.4",
                workdir=str(wd),
                execute=False,
            )
        colon_msg = str(exc_colon_dec.value).lower()
        assert "hours" in colon_msg and "degrees" in colon_msg
        assert not (wd / "tclean_colon_dec_img.py").exists()

        # 5. FK5 raises ComputationError (CASA tclean rejects FK5).
        with pytest.raises(ComputationError, match="FK5"):
            run(
                real_ms_calibrated,
                str(wd / "fk5_img"),
                field="0",
                gridder="standard",
                phasecenter="FK5 03h26m24.16s +30d35m59.4s",
                workdir=str(wd),
                execute=False,
            )
        assert not (wd / "tclean_fk5_img.py").exists()

        # 6. Malformed / unknown / out-of-range phasecenter raises ComputationError even on
        #    gridder='standard' and single field, and never writes a script.
        for bad_pc in (
            "UNKNOWN_FIELD_NAME",
            "999",
            999,
            -1,
            "BOGUSFRAME 03h00m00s +30d00m00s",
            "J2000 notanangle +30d00m00s",
            "J2000 03h00m00s +30d00m00s extra",
        ):
            with pytest.raises(ComputationError):
                run(
                    real_ms_calibrated,
                    str(wd / "bad_pc_img"),
                    field="0",
                    gridder="standard",
                    phasecenter=bad_pc,
                    allow_geometry_override=True,
                    workdir=str(wd),
                    execute=False,
                )
        assert not (wd / "tclean_bad_pc_img.py").exists()

        # Invalid psfphasecenter also raises ComputationError (never writes a script).
        for bad_psf_pc in (999, "FK5 03h26m24.16s +30d35m59.4s", "J2000 03:26:24.16 +30:35:59.4"):
            with pytest.raises(ComputationError):
                run(
                    real_ms_calibrated,
                    str(wd / "bad_psf_img"),
                    field="0",
                    psfphasecenter=bad_psf_pc,
                    workdir=str(wd),
                    execute=False,
                )
        assert not (wd / "tclean_bad_psf_img.py").exists()

        # Boolean phasecenter/psfphasecenter rejected.
        with pytest.raises(ComputationError, match="phasecenter"):
            run(
                real_ms_calibrated,
                str(wd / "bool_pc"),
                field="0",
                phasecenter=True,
                workdir=str(wd),
                execute=False,
            )

    def test_phasecenter_and_psfphasecenter_int_and_name_resolution(
        self, tmp_path, real_ms_calibrated_copy, monkeypatch
    ):
        import math
        import sys
        import types

        import numpy as np
        from pydantic import ValidationError

        from ms_inspect.util.casa_context import open_table
        from ms_modify.server import TcleanInput
        from ms_modify.tclean import run

        # Populate FIELD table so field ID 1 is 'TARGET_1' and field ID 29 exists.
        with open_table(str(Path(real_ms_calibrated_copy) / "FIELD"), read_only=False) as tb:
            orig_n = tb.nrows()
            base_dir = tb.getcell("PHASE_DIR", 0)
            base_time = tb.getcell("TIME", 0)
            # Ensure row 1 is named TARGET_1 and add rows up through ID 29.
            if orig_n > 1:
                tb.putcell("NAME", 1, "TARGET_1")
            need = max(0, 30 - orig_n)
            if need > 0:
                tb.addrows(need)
                for k in range(need):
                    row = orig_n + k
                    pdir = np.array(base_dir, copy=True)
                    pdir[0, 0] = math.radians(150.0 + 0.01 * k)
                    pdir[1, 0] = math.radians(30.0)
                    tb.putcell("NAME", row, "TARGET_1" if row == 1 else f"MOS_F_{row}")
                    tb.putcell("CODE", row, "")
                    tb.putcell("TIME", row, base_time)
                    tb.putcell("NUM_POLY", row, 0)
                    tb.putcell("DELAY_DIR", row, pdir)
                    tb.putcell("PHASE_DIR", row, pdir)
                    tb.putcell("REFERENCE_DIR", row, pdir)
                    tb.putcell("SOURCE_ID", row, 70)
                    tb.putcell("FLAG_ROW", row, False)

        # TcleanInput accepts int and str, and rejects bool.
        m_int = TcleanInput(
            ms_path=real_ms_calibrated_copy,
            imagename=str(tmp_path / "img"),
            field="0",
            workdir=str(tmp_path),
            phasecenter=29,
            psfphasecenter=29,
        )
        assert m_int.phasecenter == 29
        assert m_int.psfphasecenter == 29
        with pytest.raises(ValidationError):
            TcleanInput(
                ms_path=real_ms_calibrated_copy,
                imagename=str(tmp_path / "img"),
                field="0",
                workdir=str(tmp_path),
                phasecenter=True,
            )

        wd = tmp_path / "work_pc_res"
        wd.mkdir()

        captured: dict = {}

        def fake_tclean(**kwargs):
            captured.clear()
            captured.update(kwargs)
            (Path(kwargs["imagename"] + ".image")).mkdir()
            return {"stopcode": 2}

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(tclean=fake_tclean))

        # Check all combinations produce integer FIELD_IDs in generated script AND execute=True kwargs.
        cases = [
            ("int_29", 29, 29, 29, 29),
            ("str_29", "29", "29", 29, 29),
            ("name_target1", "TARGET_1", "TARGET_1", 1, 1),
            ("int_zero", 0, 0, 0, 0),
        ]
        for label, pc_in, psf_in, expected_pc, expected_psf in cases:
            res_script = run(
                real_ms_calibrated_copy,
                str(wd / f"s_{label}"),
                field="0",
                phasecenter=pc_in,
                psfphasecenter=psf_in,
                workdir=str(wd),
                execute=False,
            )
            script_txt = Path(res_script["data"]["script_path"]["value"]).read_text()
            assert f"phasecenter  = {expected_pc}," in script_txt
            assert f"psfphasecenter = {expected_psf}," in script_txt

            res_exec = run(
                real_ms_calibrated_copy,
                str(wd / f"e_{label}"),
                field="0",
                phasecenter=pc_in,
                psfphasecenter=psf_in,
                workdir=str(wd),
                execute=True,
            )
            assert res_exec["status"] == "ok"
            assert captured["phasecenter"] == expected_pc
            assert type(captured["phasecenter"]) is int
            assert captured["psfphasecenter"] == expected_psf
            assert type(captured["psfphasecenter"]) is int

    def test_psfphasecenter_forwarded_in_script_and_execute(
        self, tmp_path, real_ms_calibrated, monkeypatch
    ):
        import sys
        import types

        from ms_modify.server import TcleanInput
        from ms_modify.tclean import run

        # Schema check on TcleanInput.
        model = TcleanInput(
            ms_path=real_ms_calibrated,
            imagename=str(tmp_path / "img"),
            field="0",
            workdir=str(tmp_path),
            psfphasecenter="  J2000 13h31m08.29s +30d30m32.96s  ",
            allow_geometry_override=True,
        )
        assert model.psfphasecenter == "J2000 13h31m08.29s +30d30m32.96s"
        assert model.allow_geometry_override is True

        wd = tmp_path / "work_psfpc"
        wd.mkdir()
        psf_pc = "J2000 13h31m08.29s +30d30m32.96s"

        # execute=False: omitted when empty, rendered when non-empty.
        res_empty = run(
            real_ms_calibrated,
            str(wd / "no_psfpc"),
            field="0",
            workdir=str(wd),
            execute=False,
        )
        script_empty = Path(res_empty["data"]["script_path"]["value"]).read_text()
        assert "psfphasecenter =" not in script_empty

        res_set = run(
            real_ms_calibrated,
            str(wd / "with_psfpc"),
            field="0",
            psfphasecenter=f"  {psf_pc}  ",
            workdir=str(wd),
            execute=False,
        )
        script_set = Path(res_set["data"]["script_path"]["value"]).read_text()
        assert f"psfphasecenter = {psf_pc!r}," in script_set

        # execute=True: forwarded in kwargs to casatasks.tclean.
        captured: dict = {}

        def fake_tclean(**kwargs):
            captured.update(kwargs)
            (Path(kwargs["imagename"] + ".image")).mkdir()
            return {"stopcode": 2}

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(tclean=fake_tclean))
        res_exec = run(
            real_ms_calibrated,
            str(wd / "exec_psfpc"),
            field="0",
            psfphasecenter=f"  {psf_pc}  ",
            workdir=str(wd),
            execute=True,
        )
        assert res_exec["status"] == "ok"
        assert captured["psfphasecenter"] == psf_pc


class TestTcleanPreflightStageLogGuards:
    """CASA-free tests for _collect_param_warnings stage_log & narrowed-except guards."""

    @staticmethod
    def _call_preflight(ms_path: Path, workdir: Path, **overrides):
        from ms_modify.tclean import _collect_param_warnings

        kwargs = dict(
            field="T1",
            spw="",
            stokes="I",
            specmode="mfs",
            deconvolver="hogbom",
            gridder="standard",
            wprojplanes=None,
            cfcache=None,
            pblimit=-0.1,
            pbmask=0.1,
            usemask="pb",
            mask=None,
            nsigma=3.0,
            niter=100,
            nchan=None,
            start=None,
            width=None,
            outframe=None,
            scales=None,
            imagename=str(workdir / "img"),
            outlierfile_path=None,
            workdir_path=workdir,
            ms_str=str(ms_path),
            n_spw=2,
            datacolumn="corrected",
        )
        kwargs.update(overrides)
        return _collect_param_warnings(**kwargs)

    @staticmethod
    def _write_log(workdir: Path, entries: list[dict]) -> None:
        import json

        from ms_inspect.util.stage_log import STAGE_LOG_NAME

        (workdir / STAGE_LOG_NAME).write_text("\n".join(json.dumps(e) for e in entries) + "\n")

    def test_datacolumn_data_skips_target_probe_and_keeps_spw_provenance(
        self, tmp_path, monkeypatch
    ):
        from ms_modify import tclean

        ms = tmp_path / "obs.ms"
        ms.mkdir()
        wd = tmp_path / "work"
        wd.mkdir()
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1", "corrected_data": True},
                },
                {
                    "stage": "spw_amp_severity",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"datacolumn": "DATA", "spw": "0"},
                },
            ],
        )

        called = False

        def _unexpected_probe(_ms):
            nonlocal called
            called = True
            raise AssertionError("probe_target_fields must not be called for datacolumn='data'")

        monkeypatch.setattr(tclean, "probe_target_fields", _unexpected_probe)
        warnings, errors = self._call_preflight(ms, wd, datacolumn="data", spw="0,1", n_spw=2)
        assert not called
        assert errors == []
        assert not any("Pre-imaging target spectrum check" in w for w in warnings)
        assert any("SPW provenance mismatch" in w for w in warnings)

    def test_corrected_skips_target_probe_without_active_calflag_applycal(
        self, tmp_path, monkeypatch
    ):
        from ms_modify import tclean

        ms = tmp_path / "obs.ms"
        ms.mkdir()
        called = 0

        def _count_probe(_ms):
            nonlocal called
            called += 1
            return None, None, "CASANotAvailableError: missing", None

        monkeypatch.setattr(tclean, "probe_target_fields", _count_probe)

        cases = [
            ("empty_log", None),
            (
                "pre_applycal",
                [{"stage": "bandpass", "product": str(tmp_path / "bp.B"), "exists": True}],
            ),
            (
                "failed_applycal",
                [
                    {
                        "stage": "applycal",
                        "product": str(ms),
                        "exists": True,
                        "measurement": {"field": "T1", "corrected_data": False},
                    }
                ],
            ),
            (
                "calonly_only",
                [
                    {
                        "stage": "applycal",
                        "product": str(ms),
                        "exists": True,
                        "measurement": {
                            "field": "T1",
                            "corrected_data": True,
                            "applymode": "calonly",
                        },
                    }
                ],
            ),
            (
                "rolled_back_applycal",
                [
                    {
                        "stage": "applycal",
                        "product": str(ms),
                        "exists": True,
                        "measurement": {"field": "T1", "corrected_data": True},
                    },
                    {
                        "stage": "ms_casa_task:flagmanager",
                        "product": str(ms),
                        "exists": True,
                        "measurement": {
                            "modifies_in_place": [str(ms)],
                            "mode": "restore",
                            "versionname": "applycal_1",
                        },
                    },
                ],
            ),
        ]

        for label, entries in cases:
            wd = tmp_path / f"wd_{label}"
            wd.mkdir()
            if entries is not None:
                self._write_log(wd, entries)
            warnings, errors = self._call_preflight(ms, wd, datacolumn="corrected")
            assert errors == [], label
            assert not any("Pre-imaging target spectrum check" in w for w in warnings), label
        assert called == 0

    def test_corrected_active_applycal_per_field_postcal_restore_and_probe_err(
        self, tmp_path, monkeypatch
    ):
        from ms_modify import tclean

        ms = tmp_path / "obs.ms"
        ms.mkdir()
        wd = tmp_path / "work"
        wd.mkdir()

        monkeypatch.setattr(
            tclean,
            "probe_target_fields",
            lambda _ms: (["CAL", "T1", "T2"], {1, 2}, None, None),
        )

        # Interleaved per-field apply + check clears the missing-spectrum warning.
        entries = [
            {
                "stage": "applycal",
                "product": str(ms),
                "exists": True,
                "measurement": {"field": "T1", "corrected_data": True},
            }
        ]
        self._write_log(wd, entries)
        w1, _ = self._call_preflight(ms, wd)
        assert any("Pre-imaging target spectrum check missing" in w for w in w1)

        entries.extend(
            [
                {
                    "stage": "spw_amp_severity",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T1"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T2", "corrected_data": True},
                },
                {
                    "stage": "spw_amp_severity",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T2"},
                },
            ]
        )
        self._write_log(wd, entries)
        w2, _ = self._call_preflight(ms, wd)
        assert not any("Pre-imaging target spectrum check" in w for w in w2)

        # Postcal flag restore (before_rflag) re-triggers the missing-spectrum warning.
        entries.append(
            {
                "stage": "ms_casa_task:flagmanager",
                "product": str(ms),
                "exists": True,
                "measurement": {
                    "modifies_in_place": [str(ms)],
                    "mode": "restore",
                    "versionname": "before_rflag",
                },
            }
        )
        self._write_log(wd, entries)
        w3, _ = self._call_preflight(ms, wd)
        assert any("Pre-imaging target spectrum check missing" in w for w in w3)

        # Probe error emits warning cleanly without raising.
        monkeypatch.setattr(
            tclean,
            "probe_target_fields",
            lambda _ms: (None, None, "CASANotAvailableError: casatools missing", None),
        )
        w4, _ = self._call_preflight(ms, wd)
        assert any("Pre-imaging target spectrum check not evaluated" in w for w in w4)

    def test_narrowed_except_propagates_code_errors_and_handles_oserror(
        self, tmp_path, monkeypatch
    ):
        from ms_modify import tclean

        ms = tmp_path / "obs.ms"
        ms.mkdir()
        wd = tmp_path / "work"
        wd.mkdir()
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1", "corrected_data": True},
                }
            ],
        )

        monkeypatch.setattr(
            tclean, "probe_target_fields", lambda _ms: (["CAL", "T1"], {1}, None, None)
        )

        for exc_cls in (TypeError, AttributeError):

            def _boom(*_a, _exc=exc_cls, **_k):
                raise _exc("unexpected bug")

            monkeypatch.setattr(tclean, "target_postcal_checked", _boom)
            with pytest.raises(exc_cls, match="unexpected bug"):
                self._call_preflight(ms, wd)

        # Unreadable stage_log (OSError) degrades cleanly instead of raising.
        def _os_err(_wd):
            raise PermissionError("cannot read stage_log.jsonl")

        monkeypatch.setattr(tclean, "read_stage_log", _os_err)
        warnings, errors = self._call_preflight(ms, wd)
        assert errors == []
        assert not any("Pre-imaging target spectrum check" in w for w in warnings)


class TestTcleanPartialSpwAndPolPreflightGuards:
    """CASA-free tests for partial-SPW / full-pol hard errors and aggregated spw_amp_severity."""

    @staticmethod
    def _call_preflight(ms_path: Path, workdir: Path, **overrides):
        return TestTcleanPreflightStageLogGuards._call_preflight(ms_path, workdir, **overrides)

    @staticmethod
    def _write_log(workdir: Path, entries: list[dict]) -> None:
        TestTcleanPreflightStageLogGuards._write_log(workdir, entries)

    def test_parse_spw_ids_delegates_to_selection(self):
        from ms_modify.tclean import _parse_spw_ids

        assert _parse_spw_ids("", 4) == [0, 1, 2, 3]
        assert _parse_spw_ids("*", 4) == [0, 1, 2, 3]
        assert _parse_spw_ids("0,*", 4) == [0, 1, 2, 3]
        assert _parse_spw_ids("0:5~58,2~3:10~20", 4) == [0, 2, 3]
        with pytest.raises(ValueError, match="Reversed"):
            _parse_spw_ids("3~1", 4)
        with pytest.raises(ValueError, match="out of range"):
            _parse_spw_ids("5", 4)

    def test_partial_spw_applycal_hard_error_observed_vs_reindex_and_union(
        self, tmp_path, monkeypatch
    ):
        from ms_modify import tclean

        ms = tmp_path / "obs.ms"
        ms.mkdir()
        wd = tmp_path / "work"
        wd.mkdir()

        monkeypatch.setattr(
            tclean, "probe_target_fields", lambda _ms: (["CAL", "T1"], {1}, None, None)
        )
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1", "spw": "2~9", "corrected_data": True},
                },
                {
                    "stage": "spw_amp_severity",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T1", "spw": "2~9"},
                },
            ],
        )

        # 1. Observed non-fully-flagged SPWs = 0~15 -> spw='0~9' and spw='' HARD ERROR!
        monkeypatch.setattr(
            tclean, "probe_field_observed_spws", lambda _ms, _fids: {1: set(range(16))}
        )
        _w_sub, e_sub = self._call_preflight(ms, wd, field="T1", spw="0~9", n_spw=16)
        assert len(e_sub) == 1
        assert "0~1" in e_sub[0] and "spw='2~9'" in e_sub[0]

        _w_all, e_all = self._call_preflight(ms, wd, field="T1", spw="", n_spw=16)
        assert len(e_all) == 1
        assert "0~1,10~15" in e_all[0] and "spw='2~9'" in e_all[0]

        # Requesting only the calibrated subset passes with zero errors and zero false warnings.
        w_ok, e_ok = self._call_preflight(ms, wd, field="T1", spw="2~9", n_spw=16)
        assert e_ok == []
        assert not any("Pre-imaging target spectrum check missing" in w for w in w_ok)

        # 2. reindex=False MS (SPECTRAL_WINDOW has 16 rows, observed unflagged for T1 = 2~9):
        #    both spw='' and spw='0~9' PASS with zero errors AND zero false SPW provenance warnings!
        monkeypatch.setattr(
            tclean, "probe_field_observed_spws", lambda _ms, _fids: {1: set(range(2, 10))}
        )
        w_reidx_all, e_reidx_all = self._call_preflight(ms, wd, field="T1", spw="", n_spw=16)
        w_reidx_sub, e_reidx_sub = self._call_preflight(ms, wd, field="T1", spw="0~9", n_spw=16)
        assert e_reidx_all == []
        assert e_reidx_sub == []
        assert not any("SPW provenance mismatch" in w for w in w_reidx_all)
        assert not any("SPW provenance mismatch" in w for w in w_reidx_sub)

        # 3. Union: applycal('0~7') + applycal('8~15') covers observed 0~15 cleanly.
        monkeypatch.setattr(
            tclean, "probe_field_observed_spws", lambda _ms, _fids: {1: set(range(16))}
        )
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1", "spw": "0~7", "corrected_data": True},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1", "spw": "8~15", "corrected_data": True},
                },
            ],
        )
        _, e_union = self._call_preflight(ms, wd, field="T1", spw="", n_spw=16)
        assert e_union == []

        # 4. Disjoint calonly revocation on 8~15 blocks 0~15 (suggesting '0~7') while 0~7 passes.
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1", "spw": "0~15", "corrected_data": True},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {
                        "field": "T1",
                        "spw": "8~15",
                        "corrected_data": True,
                        "applymode": "calonly",
                    },
                },
            ],
        )
        _, e_rev_ok = self._call_preflight(ms, wd, field="T1", spw="0~7", n_spw=16)
        _, e_rev_bad = self._call_preflight(ms, wd, field="T1", spw="0~15", n_spw=16)
        assert e_rev_ok == []
        assert len(e_rev_bad) == 1 and "8~15" in e_rev_bad[0] and "spw='0~7'" in e_rev_bad[0]

        # Full calonly revocation after prior calflag hard-errors and NEVER suggests spw=''.
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1", "spw": "0~15", "corrected_data": True},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {
                        "field": "T1",
                        "spw": "0~15",
                        "corrected_data": True,
                        "applymode": "calonly",
                    },
                },
            ],
        )
        _, e_full_rev = self._call_preflight(ms, wd, field="T1", spw="0~15", n_spw=16)
        assert len(e_full_rev) == 1
        assert "spw=''" not in e_full_rev[0]
        assert "ms_applycal" in e_full_rev[0]

    def test_mock_ms_without_main_or_casa_still_catches_partial_spw_and_synthetic_fields(
        self, tmp_path, monkeypatch
    ):
        from ms_modify import tclean

        ms = tmp_path / "mock.ms"
        ms.mkdir()
        wd = tmp_path / "work"
        wd.mkdir()

        # Simulate complete CASA absence (probe_target_fields fails, probe_field_observed_spws -> None).
        monkeypatch.setattr(
            tclean,
            "probe_target_fields",
            lambda _ms: (None, None, "CASANotAvailableError: missing", None),
        )
        monkeypatch.setattr(tclean, "probe_field_observed_spws", lambda _ms, _fids: None)

        # Literal field name on mock MS with n_spw=None AND n_spw=16.
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1", "spw": "2~9", "corrected_data": True},
                }
            ],
        )
        for n_spw_val in (None, 16):
            _, e_wider = self._call_preflight(ms, wd, field="T1", spw="0~9", n_spw=n_spw_val)
            _, e_all = self._call_preflight(ms, wd, field="T1", spw="", n_spw=n_spw_val)
            _, e_ok = self._call_preflight(ms, wd, field="T1", spw="2~9", n_spw=n_spw_val)
            assert len(e_wider) == 1 and "0~1" in e_wider[0] and "spw='2~9'" in e_wider[0]
            assert len(e_all) == 1 and "spw='2~9'" in e_all[0]
            assert e_ok == []

        # Numeric field IDs do not conflate: applycal(field="1") blocks "1", never blocks "0".
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "1", "spw": "2~9", "corrected_data": True},
                }
            ],
        )
        _, e_same_id = self._call_preflight(ms, wd, field="1", spw="0~9", n_spw=None)
        _, e_diff_id = self._call_preflight(ms, wd, field="0", spw="0~9", n_spw=None)
        assert len(e_same_id) == 1 and "0~1" in e_same_id[0]
        assert e_diff_id == []

        # Empty field="" on both applycal and tclean is never bypassed.
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "", "spw": "2~9", "corrected_data": True},
                }
            ],
        )
        _, e_empty = self._call_preflight(ms, wd, field="", spw="", n_spw=None)
        assert len(e_empty) == 1 and "spw='2~9'" in e_empty[0]

        # Legacy entry without "spw" never false-blocks even without CASA.
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1", "corrected_data": True},
                }
            ],
        )
        _, e_legacy = self._call_preflight(ms, wd, field="T1", spw="", n_spw=None)
        assert e_legacy == []

    def test_full_pol_stokes_hard_error_guard(self, tmp_path, monkeypatch):
        from ms_modify import tclean

        ms = tmp_path / "pol.ms"
        ms.mkdir()
        wd = tmp_path / "work"
        wd.mkdir()

        monkeypatch.setattr(
            tclean, "probe_target_fields", lambda _ms: (["CAL", "T1"], {1}, None, None)
        )
        monkeypatch.setattr(
            tclean, "probe_field_observed_spws", lambda _ms, _fids: {1: set(range(16))}
        )

        # Stokes-I applycal on 0~15 + polcal applycal on 2~9 only.
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {
                        "field": "T1",
                        "spw": "0~15",
                        "corrected_data": True,
                        "pol_types": [],
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {
                        "field": "T1",
                        "spw": "2~9",
                        "corrected_data": True,
                        "pol_types": ["Kcross", "Df", "Xf"],
                    },
                },
            ],
        )

        # Stokes I on all SPWs passes; IQUV on 2~9 passes.
        _, e_i = self._call_preflight(ms, wd, field="T1", stokes="I", spw="", n_spw=16)
        _, e_iquv_ok = self._call_preflight(ms, wd, field="T1", stokes="IQUV", spw="2~9", n_spw=16)
        assert e_i == []
        assert e_iquv_ok == []

        # IQUV, QU, V on uncovered SPWs all HARD ERROR naming un-pol-calibrated SPWs & spw='2~9'.
        for stokes_val in ("IQUV", "QU", "V"):
            _, e_pol = self._call_preflight(ms, wd, field="T1", stokes=stokes_val, spw="", n_spw=16)
            assert len(e_pol) == 1, stokes_val
            assert "0~1,10~15" in e_pol[0] and "spw='2~9'" in e_pol[0]

        # Stokes-I-only applycal + stokes='IQUV' hard-errors and NEVER suggests spw=''.
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {
                        "field": "T1",
                        "spw": "0~15",
                        "corrected_data": True,
                        "pol_types": [],
                    },
                }
            ],
        )
        _, e_nopol = self._call_preflight(ms, wd, field="T1", stokes="IQUV", spw="0~15", n_spw=16)
        assert len(e_nopol) == 1
        assert "spw=''" not in e_nopol[0]
        assert "Kcross + Df + Xf" in e_nopol[0]

    def test_aggregated_spw_amp_severity_and_selective_field_revocation(
        self, tmp_path, monkeypatch
    ):
        from ms_modify import tclean

        ms = tmp_path / "agg.ms"
        ms.mkdir()
        wd = tmp_path / "work"
        wd.mkdir()

        monkeypatch.setattr(
            tclean, "probe_target_fields", lambda _ms: (["CAL", "T1", "T2"], {1, 2}, None, None)
        )
        monkeypatch.setattr(
            tclean,
            "probe_field_observed_spws",
            lambda _ms, _fids: {1: set(range(16)), 2: set(range(16))},
        )

        # 1. Disjoint spw_amp_severity(0~7) + spw_amp_severity(8~15) covers tclean(0~15)!
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1,T2", "spw": "0~15", "corrected_data": True},
                },
                {
                    "stage": "spw_amp_severity",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T1", "spw": "0~7"},
                },
                {
                    "stage": "spw_amp_severity",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T1", "spw": "8~15"},
                },
            ],
        )
        w_agg, e_agg = self._call_preflight(ms, wd, field="T1", spw="0~15", n_spw=16)
        assert e_agg == []
        assert not any("SPW provenance mismatch" in w for w in w_agg)

        # 2. All-fields spw_amp_severity(field="", spw="0~15") followed by applycal(T1, spw="8~15")
        #    revokes ONLY (T1, 8~15), leaving T2 fully verified and T1 0~7 verified!
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1,T2", "spw": "0~15", "corrected_data": True},
                },
                {
                    "stage": "spw_amp_severity",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"datacolumn": "CORRECTED_DATA", "field": "", "spw": "0~15"},
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1", "spw": "8~15", "corrected_data": True},
                },
            ],
        )
        w_t2, e_t2 = self._call_preflight(ms, wd, field="T2", spw="0~15", n_spw=16)
        assert e_t2 == []
        assert not any("SPW provenance mismatch" in w for w in w_t2)

        w_t1_all, _ = self._call_preflight(ms, wd, field="T1", spw="0~15", n_spw=16)
        assert any("SPW provenance mismatch" in w and "8" in w for w in w_t1_all)

        w_t1_low, _ = self._call_preflight(ms, wd, field="T1", spw="0~7", n_spw=16)
        assert not any("SPW provenance mismatch" in w for w in w_t1_low)

        # 3. Disjoint DATA-column spw_amp_severity checks aggregate without calling probe_target_fields.
        def _no_probe(_ms):
            raise AssertionError("probe_target_fields must not be called for datacolumn='data'")

        monkeypatch.setattr(tclean, "probe_target_fields", _no_probe)
        self._write_log(
            wd,
            [
                {
                    "stage": "spw_amp_severity",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"datacolumn": "DATA", "field": "T1", "spw": "0~7"},
                },
                {
                    "stage": "spw_amp_severity",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"datacolumn": "DATA", "field": "T1", "spw": "8~15"},
                },
            ],
        )
        w_data_ok, e_data_ok = self._call_preflight(
            ms, wd, field="T1", spw="0~15", n_spw=16, datacolumn="data"
        )
        assert e_data_ok == []
        assert not any("SPW provenance mismatch" in w for w in w_data_ok)

        # Wildcard-all selections ('*:5~58', '0,*') warn when n_spw is None and checks are finite.
        for wild_spw in ("*:5~58", "0,*"):
            w_wild, e_wild = self._call_preflight(
                ms, wd, field="T1", spw=wild_spw, n_spw=None, datacolumn="data"
            )
            assert e_wild == []
            assert any("SPW provenance mismatch" in w for w in w_wild), wild_spw

    def test_calibrator_only_and_t1_only_applycal_block_uncalibrated_target_on_real_ms(
        self, tmp_path, monkeypatch
    ):
        from ms_modify import tclean

        ms = tmp_path / "real_fields.ms"
        ms.mkdir()
        wd = tmp_path / "work"
        wd.mkdir()

        monkeypatch.setattr(
            tclean, "probe_target_fields", lambda _ms: (["CAL", "T1", "T2"], {1, 2}, None, None)
        )
        monkeypatch.setattr(
            tclean,
            "probe_field_observed_spws",
            lambda _ms, _fids: {fid: set(range(16)) for fid in _fids},
        )

        # 1. Calibrator-only applycal -> imaging T1 with datacolumn='corrected' MUST HARD ERROR.
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "CAL", "spw": "0~15", "corrected_data": True},
                }
            ],
        )
        _, e_cal_only = self._call_preflight(ms, wd, field="T1", spw="", n_spw=16)
        assert len(e_cal_only) == 1
        assert "T1" in e_cal_only[0] and "covered: none" in e_cal_only[0]
        assert "Pass spw=''" not in e_cal_only[0]
        assert "Run ms_applycal" in e_cal_only[0]

        # Stokes IQUV on uncalibrated T1 emits both uncalibrated and un-pol-calibrated hard errors.
        _, e_cal_only_pol = self._call_preflight(
            ms, wd, field="T1", stokes="IQUV", spw="", n_spw=16
        )
        assert len(e_cal_only_pol) == 2

        # 2. T1-only applycal -> imaging T2 or T1,T2 MUST HARD ERROR naming T2; T1 alone passes.
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"field": "T1", "spw": "0~15", "corrected_data": True},
                }
            ],
        )
        _, e_t1 = self._call_preflight(ms, wd, field="T1", spw="", n_spw=16)
        _, e_t2 = self._call_preflight(ms, wd, field="T2", spw="", n_spw=16)
        _, e_both = self._call_preflight(ms, wd, field="T1,T2", spw="", n_spw=16)
        assert e_t1 == []
        assert len(e_t2) == 1 and "T2" in e_t2[0] and "covered: none" in e_t2[0]
        assert len(e_both) == 1 and "T2" in e_both[0] and "covered: none" in e_both[0]

        # 3. Empty MS field list (req_fids == set()) must NOT emit a malformed empty error.
        monkeypatch.setattr(tclean, "probe_target_fields", lambda _ms: ([], set(), None, None))
        _, e_empty_fields = self._call_preflight(ms, wd, field="", spw="", n_spw=16)
        assert e_empty_fields == []

    def test_explicit_spw_warns_on_zero_row_uncalibrated_spws_with_pol_dedup(
        self, tmp_path, monkeypatch
    ):
        from ms_modify import tclean

        ms = tmp_path / "setup_spws.ms"
        ms.mkdir()
        wd = tmp_path / "work"
        wd.mkdir()

        monkeypatch.setattr(
            tclean, "probe_target_fields", lambda _ms: (["CAL", "T1"], {1}, None, None)
        )
        # SPWs 0,1 are 0-row setup SPWs on T1; T1 only has live rows in 2~9.
        monkeypatch.setattr(
            tclean, "probe_field_observed_spws", lambda _ms, _fids: {1: set(range(2, 10))}
        )

        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {
                        "field": "T1",
                        "spw": "2~9",
                        "corrected_data": True,
                        "pol_types": ["Kcross", "Df", "Xf"],
                    },
                },
                {
                    "stage": "spw_amp_severity",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T1", "spw": "2~9"},
                },
            ],
        )

        # spw="" and spw="2~9" produce zero errors and zero 0-row warnings.
        w_all, e_all = self._call_preflight(ms, wd, field="T1", spw="", n_spw=16)
        w_exact, e_exact = self._call_preflight(ms, wd, field="T1", spw="2~9", n_spw=16)
        assert e_all == [] and w_all == []
        assert e_exact == [] and w_exact == []

        # Explicit spw="0~9" warns cleanly about 0-row uncalibrated SPWs 0~1 without erroring.
        w_setup, e_setup = self._call_preflight(ms, wd, field="T1", spw="0~9", n_spw=16)
        assert e_setup == []
        unobs_warns = [w for w in w_setup if "0-row/unobserved" in w]
        assert len(unobs_warns) == 1
        assert "'0~1'" in unobs_warns[0] and "spw='2~9'" in unobs_warns[0]
        assert not any("SPW provenance mismatch" in w for w in w_setup)

        # Stokes IQUV when 0~1 are uncovered by BOTH calflag and pol emits ONE deduped warning.
        w_iquv, e_iquv = self._call_preflight(
            ms, wd, field="T1", stokes="IQUV", spw="0~9", n_spw=16
        )
        assert e_iquv == []
        assert len([w for w in w_iquv if "0-row/unobserved" in w]) == 1

        # Stokes IQUV when calflag covered 0~9 but pol covered only 2~9 emits the pol-only warning.
        self._write_log(
            wd,
            [
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {
                        "field": "T1",
                        "spw": "0~9",
                        "corrected_data": True,
                        "pol_types": [],
                    },
                },
                {
                    "stage": "applycal",
                    "product": str(ms),
                    "exists": True,
                    "measurement": {
                        "field": "T1",
                        "spw": "2~9",
                        "corrected_data": True,
                        "pol_types": ["Kcross", "Df", "Xf"],
                    },
                },
            ],
        )
        w_pol_only, e_pol_only = self._call_preflight(
            ms, wd, field="T1", stokes="IQUV", spw="0~9", n_spw=16
        )
        assert e_pol_only == []
        pol_unobs_warns = [w for w in w_pol_only if "full-polarization applycal coverage" in w]
        assert len(pol_unobs_warns) == 1 and "'0~1'" in pol_unobs_warns[0]

    def test_malformed_and_out_of_range_spw_errors_standalone_and_preserves_live_pid(
        self, tmp_path, monkeypatch
    ):
        import contextlib

        from ms_inspect.exceptions import ComputationError
        from ms_modify import tclean

        ms = tmp_path / "standalone.ms"
        ms.mkdir()
        (ms / "table.info").write_text("Type = Measurement Set\n")
        wd = tmp_path / "work"
        wd.mkdir()

        # Standalone (no stage_log.jsonl): rejects reversed, out-of-range, and malformed syntax.
        for bad_spw, n_spw_val, match in [
            ("3~1", 16, "Reversed"),
            ("99", 16, "out of range"),
            ("99,*", 16, "out of range"),
            ("0:5~58;1:5~58", 16, "multiple ':'"),
            (":5~58", 16, "Missing SpW"),
            ("!0", 16, "Negation"),
            ("3~1", None, "Reversed"),
            (":5~58", None, "Missing SpW"),
        ]:
            _, errs = self._call_preflight(ms, wd, spw=bad_spw, n_spw=n_spw_val)
            assert any("Invalid spw selection" in e and match in e for e in errs), bad_spw

        # Live-PID guard still runs even when spw is invalid.
        (wd / "tclean_active.py.pid").write_text(f"{os.getpid()}\n")
        _, errs_both = self._call_preflight(ms, wd, spw="3~1", n_spw=16)
        assert any("Invalid spw selection" in e for e in errs_both)
        assert any("Live tclean job detected" in e for e in errs_both)
        (wd / "tclean_active.py.pid").unlink()

        # End-to-end tclean.run() raises ComputationError on malformed/OOB spw without writing script.
        @contextlib.contextmanager
        def _fake_open_table(path, **_kw):
            p = str(path)
            if p.endswith("SPECTRAL_WINDOW"):

                class _SpwTb:
                    def nrows(self):
                        return 4

                    def getcell(self, _col, _sid):
                        return [1.4e9, 1.5e9]

                yield _SpwTb()
            elif p == str(ms):

                class _MainTb:
                    def colnames(self):
                        return ["DATA", "CORRECTED_DATA"]

                yield _MainTb()
            else:
                raise OSError("not mocked")

        monkeypatch.setattr(tclean, "open_table", _fake_open_table)
        for bad_spw in ("3~1", "99"):
            with pytest.raises(ComputationError, match="Invalid spw selection"):
                tclean.run(
                    str(ms),
                    str(wd / "bad_spw_img"),
                    field="0",
                    spw=bad_spw,
                    workdir=str(wd),
                    execute=False,
                )
        assert not list(wd.glob("tclean_bad_spw_img*.py"))

    def test_geometry_frequency_bounds_scoped_to_matched_field_observed_spws_casa_free(
        self, tmp_path, monkeypatch
    ):
        import contextlib
        import math

        import numpy as np

        from ms_modify import tclean

        ms = tmp_path / "multiband.ms"
        ms.mkdir()

        # SPW 0 = 8.4-8.6 GHz (X-band setup, 0 rows on target)
        # SPW 1 = 0.30-0.32 GHz (P-band setup, 0 rows on target)
        # SPW 2 = 1.0-1.5 GHz, SPW 3 = 1.5-2.0 GHz (L-band science, observed on T1 & T2)
        spw_freqs = [
            np.array([8.4e9, 8.6e9]),
            np.array([0.30e9, 0.32e9]),
            np.array([1.0e9, 1.5e9]),
            np.array([1.5e9, 2.0e9]),
        ]
        field_names = ["CAL", "T1", "T2"]
        field_dirs = [
            np.array([[math.radians(10.0)], [math.radians(20.0)]]),
            np.array([[math.radians(150.0)], [math.radians(30.0)]]),
            np.array([[math.radians(150.0)], [math.radians(30.5)]]),
        ]
        ant_pos = np.array([[0.0, 1000.0], [0.0, 0.0], [0.0, 0.0]])
        ant_diam = np.array([25.0, 25.0])

        @contextlib.contextmanager
        def _fake_open_table(path, **_kw):
            p = str(path)
            if p.endswith("/FIELD"):

                class _FieldTb:
                    def nrows(self):
                        return len(field_names)

                    def getcol(self, _col):
                        return field_names

                    def getcell(self, _col, fid):
                        return field_dirs[fid]

                yield _FieldTb()
            elif p.endswith("/SPECTRAL_WINDOW"):

                class _SpwTb:
                    def nrows(self):
                        return len(spw_freqs)

                    def getcell(self, _col, sid):
                        return spw_freqs[sid]

                yield _SpwTb()
            elif p.endswith("/ANTENNA"):

                class _AntTb:
                    def nrows(self):
                        return 2

                    def colnames(self):
                        return ["POSITION", "DISH_DIAMETER"]

                    def getcol(self, col):
                        return ant_pos if col == "POSITION" else ant_diam

                yield _AntTb()
            else:
                raise OSError("unexpected table")

        monkeypatch.setattr(tclean, "open_table", _fake_open_table)
        monkeypatch.setattr(
            tclean,
            "probe_field_spws",
            lambda _ms, fids: {fid: {2, 3} for fid in fids if fid in (1, 2)},
        )

        # 1. Nyquist check on T1 (spw="") uses L-band max_freq=2.0 GHz (beam ~ 30.9"),
        #    NOT 8.6 GHz setup SPW 0 (beam ~ 7.2"): cell="10arcsec" (~3.1 px/beam) passes!
        w_ok, e_ok, *_ = tclean._collect_ms_geometry_warnings(
            ms_str=str(ms),
            field="T1",
            spw="",
            gridder="standard",
            phasecenter="",
            cell="10arcsec",
            imsize=[512, 512],
        )
        assert e_ok == []
        assert not any("Nyquist" in w for w in w_ok)

        # Coarse cell errors citing max_freq=2.000 GHz (not 8.600 GHz).
        _, e_nyq, *_ = tclean._collect_ms_geometry_warnings(
            ms_str=str(ms),
            field="T1",
            spw="",
            gridder="standard",
            phasecenter="",
            cell="20arcsec",
            imsize=[512, 512],
        )
        assert any("max_freq=2.000 GHz" in e and "8.600 GHz" not in e for e in e_nyq)

        # 2. Mosaic FOV check on T1,T2 (spw="") uses L-band min_freq=1.0 GHz, NOT 0.30 GHz SPW 1!
        _, e_fov, *_ = tclean._collect_ms_geometry_warnings(
            ms_str=str(ms),
            field="T1,T2",
            spw="",
            gridder="mosaic",
            phasecenter="J2000 10h00m00.00s +30d15m00.0s",
            cell="10arcsec",
            imsize=[256, 256],
        )
        assert any("min_freq=1.000 GHz" in e and "0.300 GHz" not in e for e in e_fov)

        # 3. Synthetic FIELD rows with 0 observed SPWs degrade cleanly to all MS SPW bounds.
        monkeypatch.setattr(
            tclean, "probe_field_spws", lambda _ms, fids: {fid: set() for fid in fids}
        )
        _, e_fallback, *_ = tclean._collect_ms_geometry_warnings(
            ms_str=str(ms),
            field="T1",
            spw="",
            gridder="standard",
            phasecenter="",
            cell="10arcsec",
            imsize=[512, 512],
        )
        assert any("max_freq=8.600 GHz" in e for e in e_fallback)
