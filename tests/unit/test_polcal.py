"""
Unit tests for ms_polcal.

Includes CASA-backed tests (using real_ms_raw) and CASA-free unit tests
covering whole-SpW validation, spwmap pre-flight checks, execute=True parity
(including _safe_rm_table), server schema wiring, and adversarial escaping.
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


def _make_stub_ms(tmp_path: Path) -> Path:
    ms = tmp_path / "stub.ms"
    ms.mkdir()
    (ms / "table.info").write_text("Type = Measurement Set\n")
    return ms


class TestSpwAndSpwmapCasaFree:
    def test_spw_forwarded_to_script_data_and_coverage(self, tmp_path, monkeypatch):
        from ms_inspect.util import spw_coverage

        ms = _make_stub_ms(tmp_path)
        wd = _make_workdir(tmp_path)
        caltable = str(wd / "pol.df")
        cov_calls: list[tuple] = []

        def fake_cov(ms_str, field, spw, target_fields="", require_cross_hands=False):
            cov_calls.append((field, spw, target_fields, require_cross_hands))
            return []

        monkeypatch.setattr(spw_coverage, "check_spw_coverage", fake_cov)
        res = run(
            str(ms),
            "3C147",
            caltable,
            str(wd),
            poltype="Df",
            spw=" 2~9 ",
            execute=False,
        )
        assert res["status"] == "ok"
        assert res["data"]["spw"] == "2~9"
        assert cov_calls == [("3C147", "2~9", "", True)]
        script = Path(res["data"]["script_path"]["value"]).read_text()
        assert "    spw='2~9'," in script
        assert "{\"poltype\": 'Df', \"spw\": '2~9'}" in script

    def test_channel_spec_rejected_with_whole_spw_suggestion(self, tmp_path):
        from ms_inspect.exceptions import ComputationError

        ms = _make_stub_ms(tmp_path)
        wd = _make_workdir(tmp_path)
        with pytest.raises(ComputationError, match=r"spw='2~5'") as exc:
            run(
                str(ms),
                "3C147",
                str(wd / "pol.df"),
                str(wd),
                poltype="Df",
                spw="2~5:5~58",
            )
        assert exc.value.ms_path == str(ms)
        assert not (wd / "polcal_pol_df.py").exists()

    def test_out_of_range_spw_and_wildcard_bounds_checked_when_n_spw_readable(
        self, tmp_path, monkeypatch
    ):
        import contextlib

        from ms_inspect.exceptions import ComputationError
        from ms_modify import polcal

        ms = _make_stub_ms(tmp_path)
        wd = _make_workdir(tmp_path)

        @contextlib.contextmanager
        def fake_open_table(path, **kw):
            if str(path).endswith("SPECTRAL_WINDOW"):

                class _T:
                    def nrows(self):
                        return 4

                yield _T()
            else:
                raise OSError("unreadable")

        monkeypatch.setattr(polcal, "open_table", fake_open_table)

        for bad in ("4", "2~5", "99,*"):
            with pytest.raises(ComputationError, match="out of range"):
                run(str(ms), "3C147", str(wd / "pol.df"), str(wd), poltype="Df", spw=bad)

        # Wildcard '*' and '0,*' succeed when all explicit IDs are in range.
        for ok_spw in ("*", "0,*"):
            res = run(str(ms), "3C147", str(wd / "pol.df"), str(wd), poltype="Df", spw=ok_spw)
            assert res["status"] == "ok"
            assert res["data"]["spw"] == ok_spw

    def test_spwmap_structural_errors_and_numpy_coercion(self, tmp_path):
        import numpy as np

        from ms_inspect.exceptions import ComputationError

        ms = _make_stub_ms(tmp_path)
        wd = _make_workdir(tmp_path)
        prior = wd / "kcross.K"
        prior.mkdir()

        # Length mismatch error uses [solved_spw] * n_spw_total (not [0,0,0,0]).
        with pytest.raises(ComputationError, match=r"solved_spw.*n_spw_total") as exc:
            run(
                str(ms),
                "3C147",
                str(wd / "pol.df"),
                str(wd),
                poltype="Df",
                gaintable=[str(prior)],
                spwmap=[],
            )
        assert "[0,0,0,0]" not in str(exc.value)

        for bad_map in ([[-1]], [[True]], [["0"]]):
            with pytest.raises(ComputationError, match="non-negative integers"):
                run(
                    str(ms),
                    "3C147",
                    str(wd / "pol.df"),
                    str(wd),
                    poltype="Df",
                    gaintable=[str(prior)],
                    spwmap=bad_map,
                )

        # Empty inner list [[]] is CASA identity -> zero spwmap warnings on stub table.
        res_id = run(
            str(ms),
            "3C147",
            str(wd / "pol.df"),
            str(wd),
            poltype="Df",
            gaintable=[str(prior)],
            spwmap=[[]],
        )
        assert not any("spwmap[" in w for w in res_id["warnings"])

        # NumPy integer elements are coerced to plain Python ints in generated script.
        res_np = run(
            str(ms),
            "3C147",
            str(wd / "pol.df"),
            str(wd),
            poltype="Df",
            gaintable=[str(prior)],
            spwmap=[[np.int64(2), np.int64(2)]],
        )
        script = Path(res_np["data"]["script_path"]["value"]).read_text()
        assert "spwmap=[[2, 2]]," in script
        assert "np.int64" not in script

    def test_spwmap_preflight_length_caltable_missing_dummy_and_special_cases(
        self, tmp_path, monkeypatch
    ):
        import contextlib

        from ms_modify import polcal

        ms = _make_stub_ms(tmp_path)
        wd = _make_workdir(tmp_path)
        kcross = wd / "kcross.K"
        kcross.mkdir()
        prior_antpos = wd / "antpos.ap"
        prior_antpos.mkdir()
        empty_ct = wd / "empty.K"
        empty_ct.mkdir()

        table_spws: dict[str, list[int]] = {
            str(kcross): [2],
            str(prior_antpos): [-1],
            str(empty_ct): [],
        }

        @contextlib.contextmanager
        def fake_open_table(path, **kw):
            p = str(path)
            if p.endswith("SPECTRAL_WINDOW"):

                class _SpwT:
                    def nrows(self):
                        return 16

                yield _SpwT()
            elif p in table_spws:
                vals = table_spws[p]

                class _CalT:
                    def colnames(self):
                        return ["SPECTRAL_WINDOW_ID"]

                    def nrows(self):
                        return len(vals)

                    def getcol(self, col):
                        return vals

                yield _CalT()
            else:
                raise OSError("unreadable")

        monkeypatch.setattr(polcal, "open_table", fake_open_table)

        # 1. Short spwmap [2,2,2,2] for spw='2~9' -> warns on unmapped 4~9 + identity miss + [2] * 16.
        res_short = run(
            str(ms),
            "3C147",
            str(wd / "pol.df"),
            str(wd),
            poltype="Df",
            gaintable=[str(kcross)],
            spwmap=[[2, 2, 2, 2]],
            spw="2~9",
        )
        short_warns = [w for w in res_short["warnings"] if "spwmap[0]" in w]
        assert len(short_warns) == 1
        assert "4~9" in short_warns[0]
        assert "identity fallback" in short_warns[0]
        assert "[2] * 16" in short_warns[0]

        # 2. Full-length wrong target [0]*16 -> warns 0 absent from [2], suggests [2] * 16.
        res_wrong = run(
            str(ms),
            "3C147",
            str(wd / "pol.df"),
            str(wd),
            poltype="Df",
            gaintable=[str(kcross)],
            spwmap=[[0] * 16],
            spw="2~9",
        )
        wrong_warns = [w for w in res_wrong["warnings"] if "spwmap[0]" in w]
        assert len(wrong_warns) == 1
        assert "absent from kcross.K" in wrong_warns[0]
        assert "[2] * 16" in wrong_warns[0]

        # 3. Dummy unselected indices [0, 0, 2, ..., 2] for spw='2~9' -> ZERO spwmap warnings.
        res_dummy = run(
            str(ms),
            "3C147",
            str(wd / "pol.df"),
            str(wd),
            poltype="Df",
            gaintable=[str(kcross)],
            spwmap=[[0, 0] + [2] * 8],
            spw="2~9",
        )
        assert not any("spwmap[" in w for w in res_dummy["warnings"])

        # 4. SPW-independent priorcal (SPECTRAL_WINDOW_ID=-1) -> ZERO missing-SpW warnings.
        res_neg1 = run(
            str(ms),
            "3C147",
            str(wd / "pol.df"),
            str(wd),
            poltype="Df",
            gaintable=[str(prior_antpos)],
            spwmap=[[0] * 16],
            spw="2~9",
        )
        assert not any("spwmap[" in w for w in res_neg1["warnings"])

        # 5. Openable 0-row caltable -> warns about 0 rows.
        res_zero = run(
            str(ms),
            "3C147",
            str(wd / "pol.df"),
            str(wd),
            poltype="Df",
            gaintable=[str(empty_ct)],
            spwmap=[[2] * 16],
            spw="2~9",
        )
        assert any("0 rows" in w for w in res_zero["warnings"])

    def test_execute_true_parity_safe_rm_table_and_stage_log(self, tmp_path, monkeypatch):
        import json
        import sys
        import types

        from ms_inspect.exceptions import CASANotAvailableError
        from ms_inspect.util.stage_log import STAGE_LOG_NAME
        from ms_modify import polcal

        ms = _make_stub_ms(tmp_path)
        wd = _make_workdir(tmp_path)
        caltable = wd / "pol.df"
        caltable.mkdir()
        (caltable / "marker.txt").write_text("prior-attempt")

        # Missing casatasks must NOT archive existing caltable.
        monkeypatch.setitem(sys.modules, "casatasks", None)
        with pytest.raises(CASANotAvailableError):
            run(str(ms), "3C147", str(caltable), str(wd), poltype="Df", spw="2~9", execute=True)
        assert (caltable / "marker.txt").read_text() == "prior-attempt"
        assert not (wd / "pol.df.attempt1").exists()

        # Execute succeeds: archives old caltable, passes spw='2~9', records stage_log with spw.
        calls: list[dict] = []

        def fake_polcal(**kw):
            assert not caltable.exists()
            assert (wd / "pol.df.attempt1" / "marker.txt").read_text() == "prior-attempt"
            calls.append(dict(kw))
            caltable.mkdir()

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(polcal=fake_polcal))
        res = run(str(ms), "3C147", str(caltable), str(wd), poltype="Df", spw="2~9", execute=True)
        assert res["status"] == "ok"
        assert res["data"]["spw"] == "2~9"
        assert len(calls) == 1
        assert calls[0]["spw"] == "2~9"
        assert any("spw='2~9'" in c for c in res["provenance"]["casa_calls"])
        entries = [json.loads(ln) for ln in (wd / STAGE_LOG_NAME).read_text().splitlines() if ln]
        assert entries[-1]["measurement"] == {"poltype": "Df", "spw": "2~9"}

        # _safe_rm_table RuntimeError is NOT wrapped as PolcalFailedError.
        monkeypatch.setattr(
            polcal,
            "_safe_rm_table",
            lambda _p: (_ for _ in ()).throw(RuntimeError("Refusing to touch MS")),
        )
        with pytest.raises(RuntimeError, match="Refusing to touch MS"):
            run(str(ms), "3C147", str(caltable), str(wd), poltype="Df", execute=True)

    def test_server_schema_order_and_spw_forwarding(self, tmp_path, monkeypatch):
        import asyncio

        from ms_modify import polcal, server

        fields = list(server.PolcalInput.model_fields)
        assert fields[fields.index("field") + 1] == "spw"
        assert fields[-2:] == ["debug", "debug_params"]
        assert "[0,0,0,0]" not in (server.PolcalInput.model_fields["spwmap"].description or "")

        captured: dict = {}

        async def fake_run_tool(fn, *args, **kwargs):
            captured["fn"] = fn
            captured["args"] = args
            captured["kwargs"] = kwargs
            return '{"status": "ok"}'

        monkeypatch.setattr(server, "_run_tool", fake_run_tool)
        params = server.PolcalInput(
            ms_path=str(tmp_path / "x.ms"),
            field="3C147",
            spw="2~9",
            caltable=str(tmp_path / "p.D"),
            workdir=str(tmp_path),
            poltype="Df",
        )
        asyncio.run(server.ms_polcal(params))
        assert captured["fn"] is polcal.run
        assert captured["kwargs"]["spw"] == "2~9"
