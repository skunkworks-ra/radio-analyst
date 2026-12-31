"""
Unit tests for ms_gaincal.

This tool had no dedicated unit-test file at all before this — see
tests/unit/test_bandpass.py's module docstring for the shared reason
(check_spw_coverage needs a real MS, tests/unit/conftest.py, to be
exercised for real rather than silently falling back).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ms_modify.gaincal import run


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
                "",
                str(tmp_path / "nodir" / "gain.g"),
                str(tmp_path / "nodir"),
            )


class TestScriptGeneration:
    def test_writes_script(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / "gain.g")
        result = run(real_ms_raw, "3C147", "", caltable, str(workdir), execute=False)
        assert result["status"] == "ok"
        script_path = Path(result["data"]["script_path"]["value"])
        assert script_path.exists()
        assert "field='3C147'" in script_path.read_text()

    def test_gainfield_written_when_given(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        prior = workdir / "gain.fluxscaled"
        prior.mkdir()
        result = run(
            real_ms_raw,
            "3C147",
            "",
            str(workdir / "pcal1.g"),
            str(workdir),
            gaintable=[str(prior)],
            interp=["linear"],
            gainfield=["J1331+3030"],
            execute=False,
        )
        text = Path(result["data"]["script_path"]["value"]).read_text()
        assert "gainfield=['J1331+3030']," in text

    def test_gainfield_omitted_by_default(self, real_ms_raw, tmp_path):
        # Scripts for calls that pass no gainfield stay as they were.
        workdir = _make_workdir(tmp_path)
        result = run(real_ms_raw, "3C147", "", str(workdir / "gain.g"), str(workdir))
        text = Path(result["data"]["script_path"]["value"]).read_text()
        assert "gainfield=" not in text

    def test_uvrange_written_when_given(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        result = run(
            real_ms_raw, "3C147", "", str(workdir / "g.G"), str(workdir), uvrange="<40klambda"
        )
        assert "    uvrange='<40klambda'," in (workdir / "gaincal_g_G.py").read_text()
        assert result["data"]["uvrange"] == "<40klambda"

    def test_uvrange_omitted_by_default(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        run(real_ms_raw, "3C147", "", str(workdir / "g.G"), str(workdir))
        assert "uvrange=" not in (workdir / "gaincal_g_G.py").read_text()

    def test_uvrange_by_field_limits_only_the_named_field(self, real_ms_raw, tmp_path, monkeypatch):
        import casatasks

        workdir = _make_workdir(tmp_path)
        caltable = workdir / "gain.G"
        calls = []

        def fake_gaincal(**kw):
            calls.append((kw["field"], kw.get("uvrange", ""), kw["append"]))
            caltable.mkdir(exist_ok=True)

        monkeypatch.setattr(casatasks, "gaincal", fake_gaincal)
        # The generated script sets environment variables; keep them out of other tests.
        monkeypatch.setattr(os, "environ", dict(os.environ))
        args = (real_ms_raw, "3C147,J0555+3948,J0203+1134", "", str(caltable), str(workdir))
        by_field = {"3C147": "<40klambda"}
        want = [("J0555+3948,J0203+1134", "", False), ("3C147", "<40klambda", True)]

        run(*args, uvrange_by_field=by_field)
        script = (workdir / "gaincal_gain_G.py").read_text()
        exec(compile(script, "gaincal_gain_G.py", "exec"), {"__name__": "__main__"})
        assert calls == want

        calls.clear()
        run(*args, uvrange_by_field=by_field, execute=True)
        assert calls == want

    def test_uvrange_by_field_only_field_is_one_plain_solve(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        run(
            real_ms_raw,
            "3C147",
            "",
            str(workdir / "g.G"),
            str(workdir),
            uvrange_by_field={"3C147": "<40klambda"},
        )
        text = (workdir / "gaincal_g_G.py").read_text()
        assert "    uvrange='<40klambda'," in text
        assert "append=" not in text

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"uvrange_by_field": {"3C48": "<40klambda"}}, "not in field"),
            ({"uvrange_by_field": {"3C147": "<40klambda"}, "uvrange": "<5klambda"}, "not both"),
            (
                {
                    "uvrange_by_field": {"3C147": "<40klambda"},
                    "debug": True,
                    "debug_params": {"gaincal": {"uvrange": ""}},
                },
                "may not override",
            ),
        ],
    )
    def test_uvrange_by_field_bad_calls_raise(self, real_ms_raw, tmp_path, kwargs, match):
        from ms_inspect.exceptions import ComputationError

        workdir = _make_workdir(tmp_path)
        with pytest.raises(ComputationError, match=match):
            run(real_ms_raw, "3C147,J0555+3948", "", str(workdir / "g.G"), str(workdir), **kwargs)

    def test_gainfield_length_mismatch_raises(self, real_ms_raw, tmp_path):
        from ms_inspect.exceptions import ComputationError

        workdir = _make_workdir(tmp_path)
        prior = workdir / "gain.fluxscaled"
        prior.mkdir()
        with pytest.raises(ComputationError, match="gainfield length"):
            run(
                real_ms_raw,
                "3C147",
                "",
                str(workdir / "pcal1.g"),
                str(workdir),
                gaintable=[str(prior)],
                gainfield=["a", "b"],
            )


class TestSpwCoverageWiring:
    def test_warning_surfaces_when_solve_field_misses_a_spw(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / "gain.g")
        result = run(
            real_ms_raw,
            "J1331+3030",
            "",
            caltable,
            str(workdir),
            target_fields="3C147",
            execute=False,
        )
        assert any("SpW coverage gap" in w for w in result["warnings"])

    def test_no_warning_when_solve_field_covers_every_spw(self, real_ms_raw, tmp_path):
        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / "gain.g")
        result = run(real_ms_raw, "3C147", "", caltable, str(workdir), execute=False)
        assert not any("SpW coverage gap" in w for w in result["warnings"])


def _make_stub_ms(tmp_path: Path) -> Path:
    ms = tmp_path / "stub.ms"
    ms.mkdir()
    (ms / "table.info").write_text("Type = Measurement Set\n")
    return ms


class TestUvrangeAndCombineCasaFree:
    def test_whitespace_uvrange_normalized_and_omitted(self, tmp_path, monkeypatch):
        import sys
        import types

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "g.G"

        res = run(str(ms), "3C147", "", str(caltable), str(workdir), uvrange="   ", execute=False)
        assert res["data"]["uvrange"] == ""
        script = (workdir / "gaincal_g_G.py").read_text()
        assert "uvrange=" not in script
        assert "append=" not in script

        calls: list[dict] = []

        def fake_gaincal(**kw):
            calls.append(dict(kw))
            caltable.mkdir(exist_ok=True)

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(gaincal=fake_gaincal))
        res_exec = run(
            str(ms), "3C147", "", str(caltable), str(workdir), uvrange="   ", execute=True
        )
        assert res_exec["data"]["uvrange"] == ""
        assert len(calls) == 1
        assert "uvrange" not in calls[0]
        assert "append" not in calls[0]

    def test_whitespace_uvrange_allows_uvrange_by_field(self, tmp_path):
        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        res = run(
            str(ms),
            "3C147,J0555+3948",
            "",
            str(workdir / "g.G"),
            str(workdir),
            uvrange="   ",
            uvrange_by_field={"3C147": " <40klambda "},
            execute=False,
        )
        assert res["data"]["uvrange"] == ""
        assert res["data"]["uvrange_by_field"] == {"3C147": "<40klambda"}
        script = (workdir / "gaincal_g_G.py").read_text()
        assert "'<40klambda'" in script

    def test_whitespace_by_field_values_do_not_conflict_or_leak(self, tmp_path):
        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)

        res1 = run(
            str(ms),
            "3C147,J0555+3948",
            "",
            str(workdir / "g1.G"),
            str(workdir),
            uvrange_by_field={"3C147": "   "},
            execute=False,
        )
        assert res1["data"]["uvrange_by_field"] == {}
        s1 = (workdir / "gaincal_g1_G.py").read_text()
        assert "uvrange=" not in s1
        assert "append=" not in s1

        res2 = run(
            str(ms),
            "3C147,J0555+3948",
            "",
            str(workdir / "g2.G"),
            str(workdir),
            uvrange=" <5klambda ",
            uvrange_by_field={"3C147": "   "},
            execute=False,
        )
        assert res2["data"]["uvrange"] == "<5klambda"
        assert res2["data"]["uvrange_by_field"] == {}
        s2 = (workdir / "gaincal_g2_G.py").read_text()
        assert "    uvrange='<5klambda'," in s2
        assert "append=" not in s2

        res3 = run(
            str(ms),
            "3C147,J0555+3948",
            "",
            str(workdir / "g3.G"),
            str(workdir),
            uvrange_by_field={},
            execute=False,
        )
        assert res3["data"]["uvrange_by_field"] == {}
        assert "append=" not in (workdir / "gaincal_g3_G.py").read_text()

    def test_solves_errors_carry_ms_path_including_unknown_whitespace_value(self, tmp_path):
        from ms_inspect.exceptions import ComputationError

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)

        with pytest.raises(ComputationError, match="not in field") as exc_unknown:
            run(
                str(ms),
                "3C147,J0555+3948",
                "",
                str(workdir / "g.G"),
                str(workdir),
                uvrange_by_field={"3C48": "  "},
            )
        assert exc_unknown.value.ms_path == str(ms)

        with pytest.raises(ComputationError, match="not both") as exc_both:
            run(
                str(ms),
                "3C147,J0555+3948",
                "",
                str(workdir / "g.G"),
                str(workdir),
                uvrange="<5klambda",
                uvrange_by_field={"3C147": "<40klambda"},
            )
        assert exc_both.value.ms_path == str(ms)

    @pytest.mark.parametrize("combine", ["field", "FIELD", "spw,field", " scan , Field "])
    def test_combine_field_rejected_for_multi_solve(self, tmp_path, combine):
        from ms_inspect.exceptions import ComputationError

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        with pytest.raises(ComputationError, match="combine") as exc:
            run(
                str(ms),
                "3C147,J0555+3948",
                "",
                str(workdir / "g.G"),
                str(workdir),
                combine=combine,
                uvrange_by_field={"3C147": "<40klambda"},
            )
        assert exc.value.ms_path == str(ms)

    def test_debug_combine_field_rejected_for_multi_solve(self, tmp_path):
        from ms_inspect.exceptions import ComputationError

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        with pytest.raises(ComputationError, match="combine") as exc:
            run(
                str(ms),
                "3C147,J0555+3948",
                "",
                str(workdir / "g.G"),
                str(workdir),
                combine="",
                uvrange_by_field={"3C147": "<40klambda"},
                debug=True,
                debug_params={"gaincal": {"combine": "spw,FIELD"}},
            )
        assert exc.value.ms_path == str(ms)

    def test_combine_allowed_when_no_field_or_single_solve(self, tmp_path):
        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)

        # Multi-solve without 'field' in combine is allowed.
        res1 = run(
            str(ms),
            "3C147,J0555+3948",
            "",
            str(workdir / "g1.G"),
            str(workdir),
            combine="scan,spw",
            uvrange_by_field={"3C147": "<40klambda"},
        )
        assert res1["status"] == "ok"

        # Single solve (shared uvrange across all fields) with combine='field' is allowed.
        res2 = run(
            str(ms),
            "3C147,J0555+3948",
            "",
            str(workdir / "g2.G"),
            str(workdir),
            combine="field",
            uvrange_by_field={"3C147": "<40klambda", "J0555+3948": "<40klambda"},
        )
        assert res2["status"] == "ok"
        assert "append=" not in (workdir / "gaincal_g2_G.py").read_text()

        # Single solve (whitespace-only uvrange_by_field) with combine='field' is allowed.
        res3 = run(
            str(ms),
            "3C147,J0555+3948",
            "",
            str(workdir / "g3.G"),
            str(workdir),
            combine="field",
            uvrange_by_field={"3C147": "  "},
        )
        assert res3["status"] == "ok"


class TestExecuteParityAndZeroRowGuardCasaFree:
    def test_single_solve_execute_archives_existing_and_omits_append(self, tmp_path, monkeypatch):
        import sys
        import types

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "gain.G"
        caltable.mkdir()
        (caltable / "marker.txt").write_text("old-attempt")

        calls: list[dict] = []

        def fake_gaincal(**kw):
            # Previous caltable must already be archived before gaincal runs.
            assert not caltable.exists()
            assert (workdir / "gain.G.attempt1" / "marker.txt").read_text() == "old-attempt"
            calls.append(dict(kw))
            caltable.mkdir()

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(gaincal=fake_gaincal))
        res = run(
            str(ms),
            "3C147",
            "",
            str(caltable),
            str(workdir),
            uvrange=" <40klambda ",
            execute=True,
        )
        assert res["status"] == "ok"
        assert len(calls) == 1
        assert calls[0]["uvrange"] == "<40klambda"
        assert "append" not in calls[0]
        assert not any("append=" in c for c in res["provenance"]["casa_calls"])

    def test_missing_casatasks_does_not_archive_existing_caltable(self, tmp_path, monkeypatch):
        import sys

        from ms_inspect.exceptions import CASANotAvailableError

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "gain.G"
        caltable.mkdir()
        (caltable / "marker.txt").write_text("keep")

        monkeypatch.setitem(sys.modules, "casatasks", None)
        with pytest.raises(CASANotAvailableError):
            run(str(ms), "3C147", "", str(caltable), str(workdir), execute=True)
        assert (caltable / "marker.txt").read_text() == "keep"
        assert not (workdir / "gain.G.attempt1").exists()

    def test_safe_rm_table_runtime_error_not_wrapped_as_gaincal_failed(self, tmp_path, monkeypatch):
        import sys
        import types

        import ms_modify.gaincal as mod

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "gain.G"

        monkeypatch.setitem(
            sys.modules, "casatasks", types.SimpleNamespace(gaincal=lambda **kw: None)
        )
        monkeypatch.setattr(
            mod,
            "_safe_rm_table",
            lambda _p: (_ for _ in ()).throw(RuntimeError("Refusing to touch MS")),
        )
        with pytest.raises(RuntimeError, match="Refusing to touch MS"):
            run(str(ms), "3C147", "", str(caltable), str(workdir), execute=True)

    def test_multi_solve_execute_fresh_kwargs_and_casa_calls(self, tmp_path, monkeypatch):
        import sys
        import types

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "gain.G"
        calls: list[dict] = []

        def fake_gaincal(**kw):
            calls.append(dict(kw))
            caltable.mkdir(exist_ok=True)

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(gaincal=fake_gaincal))
        monkeypatch.setitem(sys.modules, "casatools", None)
        res = run(
            str(ms),
            "3C147,J0555+3948,J0203+1134",
            "",
            str(caltable),
            str(workdir),
            uvrange_by_field={"3C147": "<40klambda", "J0203+1134": ">5klambda"},
            execute=True,
        )
        assert [(c["field"], c["uvrange"], c["append"]) for c in calls] == [
            ("J0555+3948", "", False),
            ("3C147", "<40klambda", True),
            ("J0203+1134", ">5klambda", True),
        ]
        gc_calls = [c for c in res["provenance"]["casa_calls"] if "casatasks.gaincal" in c]
        assert any("append=False" in c for c in gc_calls)
        assert sum("append=True" in c for c in gc_calls) == 2

    @pytest.mark.parametrize(
        ("row_plan", "expect_warning_substr"),
        [
            ([20, 20], "solve group 2/2"),
            ([0, 15], "solve group 1/2"),
            ([20, 35], None),
        ],
    )
    def test_zero_row_group_check_in_execute_and_script(
        self, tmp_path, monkeypatch, capsys, row_plan, expect_warning_substr
    ):
        import sys
        import types

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "gain.G"

        def _make_fakes():
            state = {"step": 0, "rows": 0}

            def fake_gaincal(**kw):
                rows = row_plan[state["step"]]
                state["step"] += 1
                state["rows"] = rows
                if rows > 0:
                    caltable.mkdir(exist_ok=True)

            class FakeTable:
                def __init__(self):
                    self.closed = False

                def open(self, path, nomodify=True):
                    return os.path.exists(path)

                def nrows(self):
                    return state["rows"]

                def close(self):
                    self.closed = True

            return fake_gaincal, FakeTable

        # 1) execute=True path
        fake_gc, fake_tb = _make_fakes()
        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(gaincal=fake_gc))
        monkeypatch.setitem(sys.modules, "casatools", types.SimpleNamespace(table=fake_tb))
        res = run(
            str(ms),
            "3C147,J0555+3948",
            "",
            str(caltable),
            str(workdir),
            uvrange_by_field={"3C147": "<40klambda"},
            execute=True,
        )
        if expect_warning_substr:
            assert any(expect_warning_substr in w and "added 0 rows" in w for w in res["warnings"])
        else:
            assert not any("added 0 rows" in w for w in res["warnings"])

        # 2) Generated script exec() path
        fake_gc2, fake_tb2 = _make_fakes()
        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(gaincal=fake_gc2))
        monkeypatch.setitem(sys.modules, "casatools", types.SimpleNamespace(table=fake_tb2))
        monkeypatch.setattr(os, "environ", dict(os.environ))
        script = (workdir / "gaincal_gain_G.py").read_text()
        capsys.readouterr()
        exec(compile(script, "gaincal_gain_G.py", "exec"), {"__name__": "__main__"})
        out = capsys.readouterr().out
        if expect_warning_substr:
            assert "WARNING:" in out and expect_warning_substr in out and "added 0 rows" in out
        else:
            assert "WARNING:" not in out

    def test_zero_row_check_skips_cleanly_when_table_open_fails(
        self, tmp_path, monkeypatch, capsys
    ):
        import sys
        import types

        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        caltable = workdir / "gain.G"
        close_calls: list[bool] = []

        class UnopenableTable:
            def open(self, path, nomodify=True):
                return False

            def close(self):
                close_calls.append(True)

        def fake_gaincal(**kw):
            caltable.mkdir(exist_ok=True)

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(gaincal=fake_gaincal))
        monkeypatch.setitem(sys.modules, "casatools", types.SimpleNamespace(table=UnopenableTable))
        res = run(
            str(ms),
            "3C147,J0555+3948",
            "",
            str(caltable),
            str(workdir),
            uvrange_by_field={"3C147": "<40klambda"},
            execute=True,
        )
        assert not any("added 0 rows" in w for w in res["warnings"])

        close_calls.clear()
        monkeypatch.setattr(os, "environ", dict(os.environ))
        script = (workdir / "gaincal_gain_G.py").read_text()
        capsys.readouterr()
        exec(compile(script, "gaincal_gain_G.py", "exec"), {"__name__": "__main__"})
        assert "WARNING:" not in capsys.readouterr().out
        assert close_calls == []


class TestScriptSafetyAndDocstringCasaFree:
    def test_docstring_has_gaincal_prefix(self, tmp_path):
        ms = _make_stub_ms(tmp_path)
        workdir = _make_workdir(tmp_path)
        run(str(ms), "3C147", "", str(workdir / "gain.G"), str(workdir), execute=False)
        script = (workdir / "gaincal_gain_G.py").read_text()
        assert "Run with: python gaincal_gain_G.py" in script

    @pytest.mark.parametrize("name", ["g'a\"b\\xc{d}.G", 'g"""x.G'])
    def test_adversarial_caltable_compiles_and_executes_cleanly(
        self, tmp_path, monkeypatch, capsys, name
    ):
        import sys
        import types
        import warnings

        from ms_modify.gaincal import _build_script

        workdir = _make_workdir(tmp_path)
        caltable = str(workdir / name)

        for solves in (
            [("3C147", "")],
            [("J0555+3948", ""), ("3C147", "<40klambda")],
        ):
            script = _build_script(
                ms_str=str(tmp_path / "stub.ms"),
                caltable=caltable,
                workdir=str(workdir),
                field=solves[0][0],
                spw="",
                gaintype="G",
                calmode="ap",
                solint="inf",
                combine="",
                refant="ea01",
                minsnr=3.0,
                minblperant=4,
                solnorm=False,
                gaintable=[],
                interp=[],
                parang=True,
                uvrange=solves[0][1],
                solves=solves,
            )
            with warnings.catch_warnings():
                warnings.simplefilter("error", SyntaxWarning)
                code = compile(script, "<gaincal>", "exec")

            class ZeroRowTable:
                def open(self, path, nomodify=True):
                    return True

                def nrows(self):
                    return 0

                def close(self):
                    pass

            def fake_gaincal(**kw):
                Path(kw["caltable"]).mkdir(exist_ok=True)

            monkeypatch.setitem(
                sys.modules, "casatasks", types.SimpleNamespace(gaincal=fake_gaincal)
            )
            monkeypatch.setitem(sys.modules, "casatools", types.SimpleNamespace(table=ZeroRowTable))
            monkeypatch.setattr(os, "environ", dict(os.environ))
            capsys.readouterr()
            exec(code, {"__name__": "__main__"})
            out = capsys.readouterr().out
            assert f"Done. Caltable written to: {caltable}" in out
            if len(solves) > 1:
                assert "WARNING:" in out and caltable in out


class TestKcrossCoverageAndSpwmapHygieneCasaFree:
    @pytest.mark.parametrize(
        ("gaintype", "expected_cross_hands"),
        [
            ("KCROSS", True),
            ("kcross", True),
            (" Kcross ", True),
            ("G", False),
            ("K", False),
        ],
    )
    def test_require_cross_hands_forwarded_for_kcross_only(
        self, tmp_path, monkeypatch, gaintype, expected_cross_hands
    ):
        from ms_inspect.util import spw_coverage

        ms = _make_stub_ms(tmp_path)
        wd = _make_workdir(tmp_path)
        seen: list[bool] = []

        def fake_cov(ms_str, field, spw, target_fields="", require_cross_hands=False):
            seen.append(require_cross_hands)
            return []

        monkeypatch.setattr(spw_coverage, "check_spw_coverage", fake_cov)
        res = run(
            str(ms),
            "3C286",
            "2~9",
            str(wd / "cal.K"),
            str(wd),
            gaintype=gaintype,
            execute=False,
        )
        assert res["status"] == "ok"
        assert seen == [expected_cross_hands]

    def test_spwmap_mismatch_error_uses_solved_spw_placeholder(self, tmp_path):
        from ms_inspect.exceptions import ComputationError

        ms = _make_stub_ms(tmp_path)
        wd = _make_workdir(tmp_path)
        prior = wd / "prior.K"
        prior.mkdir()
        with pytest.raises(ComputationError, match=r"solved_spw.*n_spw_total") as exc:
            run(
                str(ms),
                "3C147",
                "",
                str(wd / "g.G"),
                str(wd),
                gaintable=[str(prior)],
                spwmap=[],
            )
        assert "[0,0,0,0]" not in str(exc.value)
