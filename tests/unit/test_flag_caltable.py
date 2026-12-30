"""
Unit tests for ms_flag_caltable.

No CASA required. Tests cover:
- _resolve_mode: VisCal-type auto-routing, K refusal, override validation
- _build_script: mode-specific threshold kwargs, sigma embedding
- run: workdir/path/sigma validation, script generation (mocking VisCal read)
- manual mode: selection validation, K allowed, interval check skipped
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ms_inspect.exceptions import ComputationError
from ms_modify.flag_caltable import (
    _build_script,
    _resolve_mode,
    check_intervals,
    check_selection,
    summarize_intervals,
)

# ---------------------------------------------------------------------------
# _resolve_mode
# ---------------------------------------------------------------------------


class TestResolveMode:
    def test_bandpass_routes_to_tfcrop(self):
        assert _resolve_mode("B", None) == "tfcrop"

    def test_gain_routes_to_rflag(self):
        assert _resolve_mode("G", None) == "rflag"

    def test_tsys_routes_to_rflag(self):
        assert _resolve_mode("T", None) == "rflag"

    def test_leakage_routes_to_rflag(self):
        assert _resolve_mode("Df", None) == "rflag"

    def test_first_token_used(self):
        # VisCal strings can carry extra tokens after the type
        assert _resolve_mode("B TSYS", None) == "tfcrop"

    def test_delay_refused(self):
        with pytest.raises(ComputationError, match="delay/position"):
            _resolve_mode("K", None)

    def test_kcross_refused(self):
        with pytest.raises(ComputationError, match="delay/position"):
            _resolve_mode("Kcross", None)

    def test_unknown_type_refused_without_override(self):
        with pytest.raises(ComputationError, match="auto-route"):
            _resolve_mode("ZZ", None)

    def test_override_wins_over_routing(self):
        # Even a K table can be forced if the caller insists on a valid mode
        assert _resolve_mode("K", "rflag") == "rflag"

    def test_invalid_override_rejected(self):
        with pytest.raises(ComputationError, match="rflag.*tfcrop.*manual"):
            _resolve_mode("G", "bogus")


# ---------------------------------------------------------------------------
# _build_script
# ---------------------------------------------------------------------------


class TestBuildScript:
    def test_tfcrop_uses_cutoff_kwargs(self):
        s = _build_script("cal.B", "tfcrop", "CPARAM", 5.0, True)
        assert "timecutoff=5.0" in s
        assert "freqcutoff=5.0" in s
        assert "timedevscale" not in s

    def test_rflag_uses_devscale_kwargs(self):
        s = _build_script("cal.G", "rflag", "CPARAM", 6.0, True)
        assert "timedevscale=6.0" in s
        assert "freqdevscale=6.0" in s
        assert "timecutoff" not in s

    def test_datacolumn_embedded(self):
        s = _build_script("cal.G", "rflag", "CPARAM", 5.0, False)
        assert "CPARAM" in s

    def test_summary_before_and_after(self):
        s = _build_script("cal.G", "rflag", "CPARAM", 5.0, True)
        assert s.count('mode="summary"') == 2

    def test_flagbackup_value_embedded(self):
        s = _build_script("cal.G", "rflag", "CPARAM", 5.0, False)
        assert "flagbackup=False" in s


# ---------------------------------------------------------------------------
# run — validation paths (no VisCal read reached)
# ---------------------------------------------------------------------------


class TestRunValidation:
    def _make_caltable(self, tmp_path) -> Path:
        ct = tmp_path / "test.G"
        ct.mkdir()
        (ct / "table.info").write_text("Type = Calibration\n")
        return ct

    def test_missing_caltable_raises(self, tmp_path):
        from ms_modify.flag_caltable import run

        with pytest.raises(ComputationError, match="not found"):
            run(str(tmp_path / "nope.G"), str(tmp_path), execute=False)

    def test_not_a_table_raises(self, tmp_path):
        from ms_modify.flag_caltable import run

        bare = tmp_path / "bare.G"
        bare.mkdir()  # no table.info
        with pytest.raises(ComputationError, match="not a CASA table"):
            run(str(bare), str(tmp_path), execute=False)

    def test_missing_workdir_raises(self, tmp_path):
        from ms_modify.flag_caltable import run

        ct = self._make_caltable(tmp_path)
        with pytest.raises(ComputationError, match="workdir does not exist"):
            run(str(ct), str(tmp_path / "nodir"), execute=False)

    def test_nonpositive_sigma_raises(self, tmp_path):
        from ms_modify.flag_caltable import run

        ct = self._make_caltable(tmp_path)
        workdir = tmp_path / "work"
        workdir.mkdir()
        with pytest.raises(ComputationError, match="sigma must be"):
            run(str(ct), str(workdir), sigma=0.0, execute=False)


# ---------------------------------------------------------------------------
# run — script generation with VisCal read mocked
# ---------------------------------------------------------------------------


class TestRunScriptGen:
    def _make_caltable(self, tmp_path, suffix=".G") -> Path:
        ct = tmp_path / f"test{suffix}"
        ct.mkdir()
        (ct / "table.info").write_text("Type = Calibration\n")
        return ct

    def test_generates_script_and_routes_mode(self, tmp_path, monkeypatch):
        import ms_modify.flag_caltable as mod

        monkeypatch.setattr(mod, "_read_viscal_type", lambda _p: "B")
        monkeypatch.setattr(mod, "_read_intervals", lambda _p: summarize_intervals([], [], [], []))
        ct = self._make_caltable(tmp_path, ".B")
        workdir = tmp_path / "work"
        workdir.mkdir()
        result = mod.run(str(ct), str(workdir), execute=False)
        assert result["status"] == "ok"
        assert result["data"]["mode"]["value"] == "tfcrop"
        assert result["data"]["viscal_type"]["value"] == "B"
        assert (workdir / "flag_caltable.py").exists()

    def test_delay_table_refused_in_run(self, tmp_path, monkeypatch):
        import ms_modify.flag_caltable as mod

        monkeypatch.setattr(mod, "_read_viscal_type", lambda _p: "K")
        ct = self._make_caltable(tmp_path, ".K")
        workdir = tmp_path / "work"
        workdir.mkdir()
        with pytest.raises(ComputationError, match="delay/position"):
            mod.run(str(ct), str(workdir), execute=False)


# ---------------------------------------------------------------------------
# solution-interval counting and the gain-table gate
# ---------------------------------------------------------------------------

FEW = {"min": 2, "median": 2.0, "max": 3, "n_groups": 26}
MANY = {"min": 120, "median": 140.0, "max": 160, "n_groups": 26}


class TestIntervals:
    def test_summarize_counts_distinct_times_per_group(self):
        # field 0: ant 0 has 3 intervals, ant 1 has 2; field 1 ant 0 has 1
        f = [0, 0, 0, 0, 0, 1]
        s = [0, 0, 0, 0, 0, 0]
        a = [0, 0, 0, 1, 1, 0]
        t = [1.0, 2.0, 3.0, 1.0, 2.0, 9.0]
        out = summarize_intervals(f, s, a, t)
        assert out == {"min": 1, "median": 2.0, "max": 3, "n_groups": 3}

    def test_summarize_empty(self):
        assert summarize_intervals([], [], [], [])["median"] is None

    def test_gain_few_intervals_refused_when_auto_routed(self):
        with pytest.raises(ComputationError, match="min_intervals=10"):
            check_intervals("G", None, FEW, 10)

    def test_gain_few_intervals_explicit_mode_warns(self):
        w = check_intervals("G", "rflag", FEW, 10)
        assert w and "median of 2" in w and "explicitly" in w

    def test_gain_many_intervals_passes(self):
        assert check_intervals("G", None, MANY, 10) is None

    def test_bandpass_and_dterms_not_gated(self):
        # B and D vary along frequency, not time: interval count is irrelevant
        assert check_intervals("B", None, FEW, 10) is None
        assert check_intervals("Df", None, FEW, 10) is None

    def test_run_refuses_gain_table_with_two_scans(self, tmp_path, monkeypatch):
        import ms_modify.flag_caltable as mod

        monkeypatch.setattr(mod, "_read_viscal_type", lambda _p: "G")
        monkeypatch.setattr(mod, "_read_intervals", lambda _p: FEW)
        ct = tmp_path / "gain.G"
        ct.mkdir()
        (ct / "table.info").write_text("Type = Calibration\n")
        work = tmp_path / "work"
        work.mkdir()
        with pytest.raises(ComputationError, match="solution intervals"):
            mod.run(str(ct), str(work), execute=False)


# ---------------------------------------------------------------------------
# manual mode
# ---------------------------------------------------------------------------


class TestManualMode:
    def test_manual_allowed_on_delay_table(self):
        assert _resolve_mode("K", "manual") == "manual"

    def test_empty_selection_refused(self):
        # flagdata(mode='manual') with no selection flags the whole table
        with pytest.raises(ComputationError, match="entire caltable"):
            check_selection("manual", {"antenna": "", "scan": "  "}, "bad")

    def test_reason_required(self):
        with pytest.raises(ComputationError, match="reason"):
            check_selection("manual", {"antenna": "ea05"}, "  ")

    def test_returns_non_empty_entries_stripped(self):
        out = check_selection("manual", {"antenna": " ea05 ", "spw": ""}, "amp jump")
        assert out == {"antenna": "ea05"}

    def test_unsupported_key_refused(self):
        # uvrange / intent / correlation are not supported in manual mode on caltables
        with pytest.raises(ComputationError, match="Unsupported caltable"):
            check_selection("manual", {"uvrange": "<1km"}, "x")

    def test_selection_with_autoflag_refused(self):
        with pytest.raises(ComputationError, match="only to mode='manual'"):
            check_selection("rflag", {"antenna": "ea05"}, "")

    def test_autoflag_without_selection_passes(self):
        assert check_selection("tfcrop", {"antenna": ""}, "") == {}

    def test_interval_check_skipped(self):
        assert check_intervals("G", "manual", FEW, 10) is None

    def test_script_carries_selection_and_reason(self):
        s = _build_script(
            "gain.G", "manual", "CPARAM", 5.0, True, {"antenna": "ea05", "scan": "3"}, "phase jump"
        )
        assert "mode='manual'" in s
        assert "antenna='ea05', scan='3'" in s
        assert "Reason: phase jump" in s
        assert "timedevscale" not in s and "timecutoff" not in s
        assert s.count('mode="summary"') == 2

    def test_run_manual_on_two_scan_gain_table(self, tmp_path, monkeypatch):
        import ms_modify.flag_caltable as mod

        monkeypatch.setattr(mod, "_read_viscal_type", lambda _p: "G")
        monkeypatch.setattr(mod, "_read_intervals", lambda _p: FEW)
        ct = tmp_path / "gain.G"
        ct.mkdir()
        (ct / "table.info").write_text("Type = Calibration\n")
        work = tmp_path / "work"
        work.mkdir()
        result = mod.run(
            str(ct),
            str(work),
            mode="manual",
            antenna="ea05",
            field="J1331+3030",
            reason="ea05 amp 40% low on 3C286",
        )
        assert result["status"] == "ok"
        assert result["data"]["mode"]["value"] == "manual"
        assert result["data"]["selection"] == {"antenna": "ea05", "field": "J1331+3030"}
        assert result["data"]["reason"] == "ea05 amp 40% low on 3C286"
        assert result["data"]["solution_intervals"] == FEW
        assert "antenna='ea05'" in (work / "flag_caltable.py").read_text()


class TestSummaryDatacolumnAndFparamTables:
    @pytest.mark.parametrize(
        ("mode", "selection", "reason"),
        [
            ("rflag", None, ""),
            ("tfcrop", None, ""),
            ("manual", {"antenna": "ea05"}, "bad antenna"),
        ],
    )
    def test_summary_calls_omit_datacolumn_in_generated_script(self, mode, selection, reason):
        import ast

        s = _build_script("cal.K", mode, "CPARAM", 5.0, True, selection=selection, reason=reason)
        compile(s, "flag_caltable.py", "exec")
        tree = ast.parse(s)
        summary_calls = []
        apply_calls = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "flagdata"
            ):
                kw_map = {kw.arg: kw.value for kw in node.keywords}
                mode_node = kw_map.get("mode")
                if isinstance(mode_node, ast.Constant) and mode_node.value == "summary":
                    summary_calls.append(kw_map)
                else:
                    apply_calls.append(kw_map)
        assert len(summary_calls) == 2
        for kw_map in summary_calls:
            assert "datacolumn" not in kw_map
        assert len(apply_calls) == 1
        if mode == "manual":
            assert "datacolumn" not in s
            assert "datacolumn" not in apply_calls[0]
        else:
            assert "datacolumn" in apply_calls[0]

    def test_kcross_uppercase_and_kantpos_refused_for_auto_route(self):
        with pytest.raises(ComputationError, match="delay/position"):
            _resolve_mode("KCROSS", None)
        with pytest.raises(ComputationError, match="delay/position"):
            _resolve_mode("KAntPos", None)

    @pytest.mark.parametrize("viscal", ["K", "Kcross", "KCROSS", "KAntPos"])
    def test_fparam_tables_auto_default_to_fparam_in_non_manual_modes(
        self, tmp_path, monkeypatch, viscal
    ):
        import sys
        import types

        import ms_modify.flag_caltable as mod

        monkeypatch.setattr(mod, "_read_viscal_type", lambda _p: viscal)
        monkeypatch.setattr(mod, "_read_intervals", lambda _p: summarize_intervals([], [], [], []))
        ct = tmp_path / f"cal_{viscal}.K"
        ct.mkdir()
        (ct / "table.info").write_text("Type = Calibration\n")
        work = tmp_path / "work"
        work.mkdir()

        calls: list[dict] = []

        def fake_flagdata(**kw):
            calls.append(dict(kw))
            return {"flagged": 2, "total": 20} if kw.get("mode") == "summary" else None

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(flagdata=fake_flagdata))

        res = mod.run(str(ct), str(work), mode="rflag", execute=True)
        assert res["data"]["datacolumn"] == "FPARAM"
        assert any("FPARAM" in w for w in res["warnings"])
        script = Path(res["data"]["script_path"]["value"]).read_text()
        assert "datacolumn='FPARAM'" in script
        assert "datacolumn='CPARAM'" not in script
        assert len(calls) == 3
        assert "datacolumn" not in calls[0]
        assert calls[1]["datacolumn"] == "FPARAM"
        assert "datacolumn" not in calls[2]

        # Explicit FPARAM produces no switch warning.
        calls.clear()
        res_explicit = mod.run(str(ct), str(work), mode="rflag", datacolumn="FPARAM", execute=True)
        assert res_explicit["data"]["datacolumn"] == "FPARAM"
        assert not any("FPARAM" in w for w in res_explicit["warnings"])

    def test_manual_mode_execute_true_on_k_table_omits_datacolumn_everywhere(
        self, tmp_path, monkeypatch
    ):
        import sys
        import types

        import ms_modify.flag_caltable as mod

        monkeypatch.setattr(mod, "_read_viscal_type", lambda _p: "KCROSS")
        monkeypatch.setattr(mod, "_read_intervals", lambda _p: summarize_intervals([], [], [], []))
        ct = tmp_path / "kcross.K"
        ct.mkdir()
        (ct / "table.info").write_text("Type = Calibration\n")
        work = tmp_path / "work"
        work.mkdir()

        calls: list[dict] = []

        def fake_flagdata(**kw):
            calls.append(dict(kw))
            return {"flagged": 1, "total": 10} if kw.get("mode") == "summary" else None

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(flagdata=fake_flagdata))
        res = mod.run(
            str(ct),
            str(work),
            mode="manual",
            antenna="ea05",
            reason="bad delay antenna",
            execute=True,
        )
        assert res["status"] == "ok"
        assert not any("FPARAM" in w for w in res["warnings"])
        assert len(calls) == 3
        assert all("datacolumn" not in c for c in calls)
        script = Path(res["data"]["script_path"]["value"]).read_text()
        assert "datacolumn" not in script

    @pytest.mark.parametrize("viscal", ["", "   "])
    def test_blank_and_whitespace_viscal_type_never_raises_index_error(self, viscal):
        from ms_modify.flag_caltable import _resolve_datacolumn

        assert check_intervals(viscal, None, FEW, 10) is None
        assert _resolve_datacolumn(viscal, "rflag", "CPARAM") == ("CPARAM", None)
        assert _resolve_mode(viscal, "rflag") == "rflag"
        with pytest.raises(ComputationError, match="auto-route"):
            _resolve_mode(viscal, None)
