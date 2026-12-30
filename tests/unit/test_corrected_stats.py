"""
Unit tests for ms_inspect/tools/corrected_stats.py pure numeric core.

No CASA required — exercises parallel-hand selection and the per-field
amplitude/phase statistics on synthetic visibility arrays.
"""

from __future__ import annotations

import numpy as np
import pytest

from ms_inspect.tools.corrected_stats import _field_stats, _parallel_indices
from ms_inspect.util.formatting import wire_envelope


class TestParallelIndices:
    def test_circular_basis(self):
        # RR RL LR LL  → codes 5 6 7 8 ; parallel = RR(0), LL(3)
        assert _parallel_indices([5, 6, 7, 8]) == [0, 3]

    def test_linear_basis(self):
        # XX XY YX YY → codes 9 10 11 12 ; parallel = XX(0), YY(3)
        assert _parallel_indices([9, 10, 11, 12]) == [0, 3]

    def test_parallel_only(self):
        assert _parallel_indices([5, 8]) == [0, 1]

    def test_unknown_falls_back_to_all(self):
        assert _parallel_indices([99, 98]) == [0, 1]


class TestFieldStats:
    def _block(self, amp, phase_deg, n_chan=10, n_rows=20, n_corr=4):
        """Build a [n_corr, n_chan, n_rows] complex block at fixed amp/phase."""
        val = amp * np.exp(1j * np.deg2rad(phase_deg))
        return np.full((n_corr, n_chan, n_rows), val, dtype=complex)

    def test_point_source_clean(self):
        data = self._block(15.0, 0.0)
        flag = np.zeros_like(data, dtype=bool)
        s = _field_stats(data, flag, [0, 3], None, None)
        assert abs(s["amp_median"] - 15.0) < 1e-6
        assert s["amp_robust_std"] == 0.0
        assert abs(s["phase_rms_deg"]) < 1e-6
        # channel-averaged: one sample per (parallel corr, row) = 2 * 20
        assert s["n_samples"] == 2 * 20

    def test_channel_range_excludes_edges(self):
        data = self._block(1.0, 0.0)
        # Corrupt edge channels (0 and 9) with huge amplitude.
        data[:, 0, :] = 1000.0
        data[:, 9, :] = 1000.0
        flag = np.zeros_like(data, dtype=bool)
        # Without edge exclusion the median is pulled up.
        s_all = _field_stats(data, flag, [0, 3], None, None)
        assert s_all["amp_p95"] > 100
        # In-band channels 1..8 only → clean.
        s_in = _field_stats(data, flag, [0, 3], 1, 9)
        assert abs(s_in["amp_median"] - 1.0) < 1e-6
        assert s_in["amp_p95"] < 2.0

    def test_all_flagged(self):
        data = self._block(5.0, 0.0)
        flag = np.ones_like(data, dtype=bool)
        s = _field_stats(data, flag, [0, 3], None, None)
        assert s["amp_median"] is None
        assert s["phase_rms_deg"] is None
        assert s["n_samples"] == 0

    def test_phase_rms(self):
        # Half the rows at +30 deg, half at -30 deg → RMS = 30 deg.
        data = self._block(2.0, 0.0, n_rows=20)
        data[:, :, :10] = 2.0 * np.exp(1j * np.deg2rad(30.0))
        data[:, :, 10:] = 2.0 * np.exp(1j * np.deg2rad(-30.0))
        flag = np.zeros_like(data, dtype=bool)
        s = _field_stats(data, flag, [0, 3], None, None)
        assert abs(s["phase_rms_deg"] - 30.0) < 0.5

    def test_flag_row_masks_flagged_rows(self):
        data = self._block(5.0, 0.0, n_rows=20)
        data[:, :, 10:] = 9999.0 + 0j
        flag = np.zeros_like(data, dtype=bool)
        flag_row = np.array([False] * 10 + [True] * 10, dtype=bool)
        s = _field_stats(data, flag, [0, 3], None, None, flag_row=flag_row)
        assert abs(s["amp_median"] - 5.0) < 1e-6
        assert s["amp_p95"] == 5.0
        assert s["n_samples"] == 2 * 10

    def test_flag_row_all_true(self):
        data = self._block(5.0, 0.0, n_rows=8)
        flag = np.zeros_like(data, dtype=bool)
        flag_row = np.ones(8, dtype=bool)
        s = _field_stats(data, flag, [0, 3], None, None, flag_row=flag_row)
        assert s["n_samples"] == 0
        assert s["amp_median"] is None
        assert s["amp_robust_std"] is None
        assert s["amp_p95"] is None
        assert s["phase_rms_deg"] is None

    def test_flag_row_rejects_wrong_rank_or_length(self):
        data4 = self._block(1.0, 0.0, n_rows=4)
        flag4 = np.zeros_like(data4, dtype=bool)
        # 2D (2, 2) has total size 4 matching n_rows=4, but wrong rank.
        with pytest.raises(ValueError, match="1D"):
            _field_stats(data4, flag4, [0, 3], None, None, flag_row=np.zeros((2, 2), dtype=bool))
        with pytest.raises(ValueError, match="1D"):
            _field_stats(data4, flag4, [0, 3], None, None, flag_row=np.zeros(3, dtype=bool))
        # 0D scalar True has total size 1 matching n_rows=1, but wrong rank.
        data1 = self._block(1.0, 0.0, n_rows=1)
        flag1 = np.zeros_like(data1, dtype=bool)
        with pytest.raises(ValueError, match="1D"):
            _field_stats(data1, flag1, [0, 3], None, None, flag_row=np.array(True))


def test_mixed_polarization_rows_and_mixed_channel_counts_per_ddid(tmp_path):
    """Multi-row POLARIZATION ([RR,LL] row 0 + [RR,RL,LR,LL] row 1) with mixed
    channel counts (16 vs 64) must neither crash on getcol nor mis-index RL as LL."""
    from unittest.mock import MagicMock, patch

    from ms_inspect.tools import corrected_stats

    ms_dir = tmp_path / "mixed_pol.ms"
    ms_dir.mkdir()
    (ms_dir / "table.info").write_text("Type = Measurement Set\n")

    # DDID 0: 2 corrs [RR, LL], 16 chans, amp = 2.0 Jy
    d0 = np.full((2, 16, 4), 2.0 + 0j, dtype=complex)
    f0 = np.zeros_like(d0, dtype=bool)
    # DDID 1: 4 corrs [RR, RL, LR, LL], 64 chans; RR=LL=2.0 Jy, RL=LR=999.0 Jy!
    # If POLARIZATION row 0 ([0, 1]) were wrongly applied to DDID 1, index 1 would
    # read RL=999.0 Jy instead of LL=2.0 Jy.
    d1 = np.full((4, 64, 4), 2.0 + 0j, dtype=complex)
    d1[1, :, :] = 999.0 + 0j
    d1[2, :, :] = 999.0 + 0j
    f1 = np.zeros_like(d1, dtype=bool)

    def make_dd_sub(dd):
        sub = MagicMock()
        sub.nrows.return_value = 4
        data, flag = (d0, f0) if dd == 0 else (d1, f1)
        sub.getcol.side_effect = lambda col, **kw: data if col == "CORRECTED_DATA" else flag
        return sub

    field_sub = MagicMock()
    field_sub.nrows.return_value = 8
    field_sub.getcol.return_value = np.array([0, 0, 0, 0, 1, 1, 1, 1])

    main_tb = MagicMock()
    main_tb.__enter__.return_value = main_tb
    main_tb.colnames.return_value = ["DATA", "CORRECTED_DATA", "FLAG"]
    main_tb.query.side_effect = lambda expr: (
        make_dd_sub(int(expr.split("DATA_DESC_ID ==")[1].strip()))
        if "DATA_DESC_ID ==" in expr
        else field_sub
    )

    field_tb = MagicMock()
    field_tb.__enter__.return_value = field_tb
    field_tb.getcol.return_value = ["TARGET"]

    def fake_open(path, **kw):
        return field_tb if str(path).endswith("FIELD") else main_tb

    with (
        patch.object(corrected_stats, "open_table", side_effect=fake_open),
        patch.object(
            corrected_stats,
            "parallel_corr_by_ddid",
            return_value=[[(0, "RR"), (1, "LL")], [(0, "RR"), (3, "LL")]],
        ),
    ):
        res = corrected_stats.run(str(ms_dir), field="TARGET")

    assert res["status"] == "ok"
    pf = res["data"]["per_field"][0]
    assert pf["amp_median"]["value"] == 2.0
    assert pf["amp_p95"]["value"] == 2.0
    assert pf["n_samples"]["value"] == 16  # 2 parallel corrs * 4 rows * 2 DDIDs


def _run_with_rows(tmp_path, field, n_rows):
    from unittest.mock import MagicMock, patch

    from ms_inspect.tools import corrected_stats

    ms_dir = tmp_path / "x.ms"
    ms_dir.mkdir()
    (ms_dir / "table.info").write_text("Type = Measurement Set\n")
    sub = MagicMock()
    sub.nrows.return_value = n_rows
    sub.getcol.side_effect = lambda col, **kw: (
        np.zeros(n_rows, dtype=int)
        if col == "DATA_DESC_ID"
        else np.zeros((2, 4, n_rows), dtype=bool)
        if col == "FLAG"
        else np.ones((2, 4, n_rows), dtype=complex)
    )
    main_tb = MagicMock()
    main_tb.__enter__.return_value = main_tb
    main_tb.colnames.return_value = ["CORRECTED_DATA", "FLAG"]
    main_tb.query.return_value = sub
    field_tb = MagicMock()
    field_tb.__enter__.return_value = field_tb
    field_tb.getcol.return_value = ["TARGET", "CAL"]
    with (
        patch.object(
            corrected_stats,
            "open_table",
            side_effect=lambda path, **kw: field_tb if str(path).endswith("FIELD") else main_tb,
        ),
        patch.object(
            corrected_stats, "parallel_corr_by_ddid", return_value=[[(0, "RR"), (1, "LL")]]
        ),
    ):
        return corrected_stats.run(str(ms_dir), field=field)


def test_unknown_field_is_unavailable(tmp_path):
    res = _run_with_rows(tmp_path, "TYPO", 3)
    assert res["data"]["per_field"]["flag"] == "UNAVAILABLE"
    assert res["completeness_summary"] == "UNAVAILABLE"
    assert "TYPO" in res["warnings"][0]


def test_partly_unknown_field_is_named(tmp_path):
    res = _run_with_rows(tmp_path, "TARGET,TYPO", 3)
    assert [p["field_name"] for p in res["data"]["per_field"]] == ["TARGET"]
    assert res["data"]["fields_not_measured"]["value"] == ["TYPO"]
    assert res["completeness_summary"] == "PARTIAL"


def test_fields_without_rows_do_not_raise(tmp_path):
    res = _run_with_rows(tmp_path, "TARGET", 0)
    assert res["data"]["per_field"]["flag"] == "UNAVAILABLE"
    assert res["data"]["fields_not_measured"]["value"] == ["TARGET"]


def _run_mock_ms(
    tmp_path,
    field_names: list[str],
    per_fid_spec: dict[int, dict],
    *,
    field: str = "",
    max_rows: int = 500_000,
    include_flag_row: bool = True,
    empty_field_table_raises: bool = False,
    forbid_flag_row_getcol: bool = False,
):
    """Run corrected_stats.run() against a mocked MS with per-FIELD_ID control."""
    import re
    from unittest.mock import MagicMock, patch

    from ms_inspect.tools import corrected_stats

    ms_dir = tmp_path / "mock.ms"
    ms_dir.mkdir(exist_ok=True)
    (ms_dir / "table.info").write_text("Type = Measurement Set\n")

    recorded_getcol: list[tuple[int, str, int]] = []

    def make_field_sub(fid: int):
        spec = per_fid_spec.get(fid)
        sub = MagicMock()
        if not spec or spec.get("n_rows", 0) == 0:
            sub.nrows.return_value = 0
            return sub
        n_rows = int(spec["n_rows"])
        sub.nrows.return_value = n_rows
        sub.getcol.side_effect = lambda col, **kw: np.zeros(n_rows, dtype=int)
        return sub

    def make_dd_sub(fid: int):
        spec = per_fid_spec[fid]
        n_rows = int(spec["n_rows"])
        data = spec.get("data", np.full((2, 4, n_rows), 3.0 + 0j, dtype=complex))
        flag = spec.get("flag", np.zeros((2, 4, n_rows), dtype=bool))
        flag_row = spec.get("flag_row", np.zeros(n_rows, dtype=bool))
        sub = MagicMock()
        sub.nrows.return_value = n_rows

        def _getcol(col, **kw):
            step = int(kw.get("rowincr", 1))
            recorded_getcol.append((fid, col, step))
            if col == "CORRECTED_DATA":
                return data[:, :, ::step]
            if col == "FLAG":
                return flag[:, :, ::step]
            if col == "FLAG_ROW":
                if forbid_flag_row_getcol:
                    raise RuntimeError("FLAG_ROW should not be queried when absent")
                return flag_row[::step]
            raise KeyError(col)

        sub.getcol.side_effect = _getcol
        return sub

    def _query(expr: str):
        m = re.search(r"FIELD_ID == (\d+)", expr)
        assert m is not None, f"Unexpected TaQL: {expr}"
        fid = int(m.group(1))
        if "DATA_DESC_ID ==" in expr:
            return make_dd_sub(fid)
        return make_field_sub(fid)

    main_tb = MagicMock()
    main_tb.__enter__.return_value = main_tb
    cols = ["CORRECTED_DATA", "FLAG"] + (["FLAG_ROW"] if include_flag_row else [])
    main_tb.colnames.return_value = cols
    main_tb.query.side_effect = _query

    field_tb = MagicMock()
    field_tb.__enter__.return_value = field_tb
    field_tb.nrows.return_value = len(field_names)
    if empty_field_table_raises and len(field_names) == 0:
        field_tb.getcol.side_effect = RuntimeError("empty FIELD table")
    else:
        field_tb.getcol.return_value = list(field_names)

    with (
        patch.object(
            corrected_stats,
            "open_table",
            side_effect=lambda path, **kw: field_tb if str(path).endswith("FIELD") else main_tb,
        ),
        patch.object(
            corrected_stats, "parallel_corr_by_ddid", return_value=[[(0, "RR"), (1, "LL")]]
        ),
    ):
        res = corrected_stats.run(str(ms_dir), field=field, max_rows=max_rows)
    return res, recorded_getcol


def test_fields_not_measured_schema_and_wire_envelope_all_paths(tmp_path):
    # 1. All-unknown early return
    res_unknown, _ = _run_mock_ms(tmp_path, ["TARGET", "CAL"], {0: {"n_rows": 4}}, field="TYPO")
    assert res_unknown["data"]["fields_not_measured"] == {
        "value": ["TYPO"],
        "flag": "UNAVAILABLE",
        "note": "not in the FIELD table",
    }
    assert res_unknown["completeness_summary"] == "UNAVAILABLE"
    wire_unknown = wire_envelope(res_unknown)
    assert wire_unknown["data"]["per_field"] == []
    assert wire_unknown["data"]["fields_not_measured"] == ["TYPO"]
    assert wire_unknown["field_flags"]["per_field"]["flag"] == "UNAVAILABLE"
    assert wire_unknown["field_flags"]["fields_not_measured"] == {
        "flag": "UNAVAILABLE",
        "note": "not in the FIELD table",
    }

    # 2. Duplicate unknown tokens deduplicated in both warnings and fields_not_measured
    res_dup_tok, _ = _run_mock_ms(tmp_path, ["TARGET"], {0: {"n_rows": 4}}, field="TYPO,TYPO")
    assert res_dup_tok["data"]["fields_not_measured"]["value"] == ["TYPO"]
    assert res_dup_tok["warnings"][0].count("TYPO") == 1

    # 3. Partial unknown + valid
    res_part, _ = _run_mock_ms(tmp_path, ["TARGET", "CAL"], {0: {"n_rows": 4}}, field="TARGET,TYPO")
    assert res_part["data"]["fields_not_measured"] == {
        "value": ["TYPO"],
        "flag": "PARTIAL",
        "note": "not in the FIELD table",
    }
    assert res_part["completeness_summary"] == "PARTIAL"
    wire_part = wire_envelope(res_part)
    assert wire_part["data"]["fields_not_measured"] == ["TYPO"]
    assert wire_part["field_flags"] == {
        "fields_not_measured": {"flag": "PARTIAL", "note": "not in the FIELD table"}
    }

    # 4. Explicit 0-row field (nothing measured) -> UNAVAILABLE on both per_field & fields_not_measured
    res_zero, _ = _run_mock_ms(tmp_path, ["TARGET"], {0: {"n_rows": 0}}, field="TARGET")
    assert res_zero["data"]["per_field"]["flag"] == "UNAVAILABLE"
    assert res_zero["data"]["fields_not_measured"] == {
        "value": ["TARGET"],
        "flag": "UNAVAILABLE",
        "note": "no rows",
    }
    wire_zero = wire_envelope(res_zero)
    assert wire_zero["completeness_summary"] == "UNAVAILABLE"
    assert wire_zero["field_flags"]["per_field"]["flag"] == "UNAVAILABLE"
    assert wire_zero["field_flags"]["fields_not_measured"] == {
        "flag": "UNAVAILABLE",
        "note": "no rows",
    }

    # 5. Combined valid + explicit 0-row + unknown -> PARTIAL
    res_combo, _ = _run_mock_ms(
        tmp_path,
        ["TARGET", "SETUP"],
        {0: {"n_rows": 4}, 1: {"n_rows": 0}},
        field="TARGET,SETUP,TYPO",
    )
    assert res_combo["data"]["fields_not_measured"] == {
        "value": ["TYPO", "SETUP"],
        "flag": "PARTIAL",
        "note": "not in the FIELD table, or no rows",
    }
    assert res_combo["completeness_summary"] == "PARTIAL"
    wire_combo = wire_envelope(res_combo)
    assert wire_combo["field_flags"]["fields_not_measured"]["flag"] == "PARTIAL"

    # 6. Combined explicit 0-row + unknown (nothing measured) -> UNAVAILABLE
    res_none, _ = _run_mock_ms(
        tmp_path,
        ["TARGET", "SETUP"],
        {0: {"n_rows": 4}, 1: {"n_rows": 0}},
        field="SETUP,TYPO",
    )
    assert res_none["data"]["fields_not_measured"] == {
        "value": ["TYPO", "SETUP"],
        "flag": "UNAVAILABLE",
        "note": "not in the FIELD table, or no rows",
    }
    assert res_none["completeness_summary"] == "UNAVAILABLE"


def test_empty_field_table_guard_and_whitespace_selection(tmp_path):
    for sel in ("", " , "):
        res, _ = _run_mock_ms(tmp_path, [], {}, field=sel, empty_field_table_raises=True)
        assert res["completeness_summary"] == "UNAVAILABLE"
        assert res["data"]["per_field"] == {
            "value": [],
            "flag": "UNAVAILABLE",
            "note": "FIELD table is empty.",
        }
        assert res["data"]["fields_not_measured"] == {
            "value": [],
            "flag": "UNAVAILABLE",
            "note": "FIELD table is empty",
        }
        assert res["warnings"] == ["FIELD table is empty; no fields measured."]
        wire = wire_envelope(res)
        assert wire["data"]["per_field"] == []
        assert wire["data"]["fields_not_measured"] == []
        assert wire["field_flags"]["per_field"]["note"] == "FIELD table is empty."
        assert wire["field_flags"]["fields_not_measured"]["note"] == "FIELD table is empty"

    res_explicit, _ = _run_mock_ms(tmp_path, [], {}, field="TYPO", empty_field_table_raises=True)
    assert res_explicit["completeness_summary"] == "UNAVAILABLE"
    assert res_explicit["data"]["per_field"]["note"] == "No fields matched selection 'TYPO'."
    assert res_explicit["data"]["fields_not_measured"] == {
        "value": ["TYPO"],
        "flag": "UNAVAILABLE",
        "note": "not in the FIELD table",
    }
    assert "(fields: none)" in res_explicit["warnings"][0]


def test_duplicate_field_name_handling(tmp_path):
    # FIELD 0 ("3C286") has 0 rows; FIELD 1 ("3C286") has 4 rows at 10 Jy; FIELD 2 ("TARGET") 4 rows
    spec = {
        0: {"n_rows": 0},
        1: {"n_rows": 4, "data": np.full((2, 4, 4), 10.0 + 0j, dtype=complex)},
        2: {"n_rows": 4, "data": np.full((2, 4, 4), 2.0 + 0j, dtype=complex)},
    }
    names = ["3C286", "3C286", "TARGET"]

    # By name: populated duplicate measures "3C286" -> NOT listed in fields_not_measured, COMPLETE.
    res_by_name, _ = _run_mock_ms(tmp_path, names, spec, field="3C286")
    assert res_by_name["completeness_summary"] == "COMPLETE"
    assert len(res_by_name["data"]["per_field"]) == 1
    assert res_by_name["data"]["per_field"][0]["field_id"] == 1
    assert res_by_name["data"]["per_field"][0]["amp_median"]["value"] == 10.0
    assert "fields_not_measured" not in res_by_name["data"]
    assert res_by_name["warnings"] == []
    assert wire_envelope(res_by_name)["field_flags"] == {}

    # All fields: neither fields_not_measured nor empty_fields lists "3C286".
    res_all, _ = _run_mock_ms(tmp_path, names, spec, field="")
    assert res_all["completeness_summary"] == "COMPLETE"
    assert [p["field_id"] for p in res_all["data"]["per_field"]] == [1, 2]
    assert "fields_not_measured" not in res_all["data"]
    assert "empty_fields" not in res_all["data"]
    assert res_all["warnings"] == []

    # Numeric ID targeting ONLY the 0-row duplicate -> UNAVAILABLE + named in fields_not_measured.
    res_id0, _ = _run_mock_ms(tmp_path, names, spec, field="0")
    assert res_id0["completeness_summary"] == "UNAVAILABLE"
    assert res_id0["data"]["per_field"]["flag"] == "UNAVAILABLE"
    assert res_id0["data"]["fields_not_measured"] == {
        "value": ["3C286"],
        "flag": "UNAVAILABLE",
        "note": "no rows",
    }

    # Numeric ID targeting 0-row duplicate alongside a populated field -> PARTIAL.
    res_id02, _ = _run_mock_ms(tmp_path, names, spec, field="0,2")
    assert res_id02["completeness_summary"] == "PARTIAL"
    assert [p["field_id"] for p in res_id02["data"]["per_field"]] == [2]
    assert res_id02["data"]["fields_not_measured"] == {
        "value": ["3C286"],
        "flag": "PARTIAL",
        "note": "no rows",
    }

    # Both duplicates have 0 rows -> deduplicated in fields_not_measured and warnings.
    res_both_zero, _ = _run_mock_ms(
        tmp_path, ["3C286", "3C286"], {0: {"n_rows": 0}, 1: {"n_rows": 0}}, field="3C286"
    )
    assert res_both_zero["completeness_summary"] == "UNAVAILABLE"
    assert res_both_zero["data"]["fields_not_measured"]["value"] == ["3C286"]
    assert res_both_zero["warnings"] == ["No rows for field(s): 3C286."]

    # Populated duplicate is all-flagged while second duplicate has 0 rows ->
    # measured entry is in per_field (UNAVAILABLE) and NOT duplicated in fields_not_measured.
    res_all_flagged_dup, _ = _run_mock_ms(
        tmp_path,
        ["3C286", "3C286"],
        {
            0: {"n_rows": 10, "flag_row": np.ones(10, dtype=bool)},
            1: {"n_rows": 0},
        },
        field="3C286",
    )
    assert res_all_flagged_dup["completeness_summary"] == "UNAVAILABLE"
    assert len(res_all_flagged_dup["data"]["per_field"]) == 1
    assert res_all_flagged_dup["data"]["per_field"][0]["amp_median"]["flag"] == "UNAVAILABLE"
    assert res_all_flagged_dup["data"]["per_field"][0]["amp_median"]["note"] == "all data flagged"
    assert "fields_not_measured" not in res_all_flagged_dup["data"]
    assert res_all_flagged_dup["warnings"] == []


def test_unused_setup_fields_empty_selection_vs_explicit(tmp_path):
    names = ["SETUP_DUMMY", "TARGET", "SETUP_DUMMY"]
    spec = {0: {"n_rows": 0}, 1: {"n_rows": 4}, 2: {"n_rows": 0}}

    # field="" skips unused 0-row setup FIELD rows without downgrading completeness.
    res_all, _ = _run_mock_ms(tmp_path, names, spec, field="")
    assert res_all["completeness_summary"] == "COMPLETE"
    assert [p["field_name"] for p in res_all["data"]["per_field"]] == ["TARGET"]
    assert "fields_not_measured" not in res_all["data"]
    assert res_all["data"]["empty_fields"] == ["SETUP_DUMMY"]
    assert res_all["warnings"] == []
    wire_all = wire_envelope(res_all)
    assert wire_all["completeness_summary"] == "COMPLETE"
    assert wire_all["field_flags"] == {}
    assert wire_all["data"]["empty_fields"] == ["SETUP_DUMMY"]

    # Explicit request naming the 0-row setup field still reports PARTIAL.
    res_exp, _ = _run_mock_ms(tmp_path, names, spec, field="TARGET,SETUP_DUMMY")
    assert res_exp["completeness_summary"] == "PARTIAL"
    assert res_exp["data"]["fields_not_measured"] == {
        "value": ["SETUP_DUMMY"],
        "flag": "PARTIAL",
        "note": "no rows",
    }
    assert "empty_fields" not in res_exp["data"]
    assert res_exp["warnings"] == ["No rows for field(s): SETUP_DUMMY."]

    # field="" when ALL fields in the MS have 0 rows MUST return UNAVAILABLE, never COMPLETE.
    res_all_empty, _ = _run_mock_ms(
        tmp_path,
        ["SETUP_DUMMY", "TARGET", "SETUP_DUMMY"],
        {0: {"n_rows": 0}, 1: {"n_rows": 0}, 2: {"n_rows": 0}},
        field="",
    )
    assert res_all_empty["completeness_summary"] == "UNAVAILABLE"
    assert res_all_empty["data"]["per_field"] == {
        "value": [],
        "flag": "UNAVAILABLE",
        "note": "no fields in the MS have rows",
    }
    assert res_all_empty["data"]["fields_not_measured"] == {
        "value": ["SETUP_DUMMY", "TARGET"],
        "flag": "UNAVAILABLE",
        "note": "no rows",
    }
    assert "empty_fields" not in res_all_empty["data"]
    wire_empty = wire_envelope(res_all_empty)
    assert wire_empty["completeness_summary"] == "UNAVAILABLE"
    assert wire_empty["field_flags"]["per_field"]["flag"] == "UNAVAILABLE"
    assert wire_empty["field_flags"]["fields_not_measured"]["flag"] == "UNAVAILABLE"


def test_run_flag_row_masking_striding_and_missing_column_degradation(tmp_path):
    # 6 rows sampled with max_rows=3 -> step=2 picks rows [0, 2, 4].
    # Row 2 has FLAG_ROW=True with huge corrupted amplitude; rows 0 and 4 are clean at 4.0 Jy.
    data = np.full((2, 4, 6), 4.0 + 0j, dtype=complex)
    data[:, :, 2] = 9999.0 + 0j
    flag_row = np.array([False, False, True, False, False, False], dtype=bool)
    res, calls = _run_mock_ms(
        tmp_path,
        ["TARGET"],
        {0: {"n_rows": 6, "data": data, "flag_row": flag_row}},
        field="TARGET",
        max_rows=3,
        include_flag_row=True,
    )
    assert res["completeness_summary"] == "COMPLETE"
    pf = res["data"]["per_field"][0]
    assert pf["amp_median"]["value"] == 4.0
    assert pf["amp_p95"]["value"] == 4.0
    assert pf["n_samples"]["value"] == 4  # 2 parallel corrs * 2 unflagged sampled rows
    assert (0, "CORRECTED_DATA", 2) in calls
    assert (0, "FLAG", 2) in calls
    assert (0, "FLAG_ROW", 2) in calls
    assert any("FLAG_ROW" in c for c in res["provenance"]["casa_calls"])

    # All rows FLAG_ROW=True -> UNAVAILABLE on all metric fields + wire_envelope field_flags.
    res_all_flagged, _ = _run_mock_ms(
        tmp_path,
        ["TARGET"],
        {0: {"n_rows": 4, "flag_row": np.ones(4, dtype=bool)}},
        field="TARGET",
        include_flag_row=True,
    )
    assert res_all_flagged["completeness_summary"] == "UNAVAILABLE"
    pf_f = res_all_flagged["data"]["per_field"][0]
    assert pf_f["n_samples"]["value"] == 0
    for key in ("amp_median", "amp_robust_std", "amp_p95", "phase_rms_deg"):
        assert pf_f[key]["value"] is None
        assert pf_f[key]["flag"] == "UNAVAILABLE"
    assert pf_f["amp_median"]["note"] == "all data flagged"
    wire_f = wire_envelope(res_all_flagged)
    assert wire_f["completeness_summary"] == "UNAVAILABLE"
    for key in ("amp_median", "amp_robust_std", "amp_p95", "phase_rms_deg"):
        assert wire_f["field_flags"][f"per_field[0].{key}"]["flag"] == "UNAVAILABLE"

    # Mocked table without FLAG_ROW column degrades cleanly without calling getcol("FLAG_ROW").
    res_no_col, calls_no_col = _run_mock_ms(
        tmp_path,
        ["TARGET"],
        {0: {"n_rows": 4}},
        field="TARGET",
        include_flag_row=False,
        forbid_flag_row_getcol=True,
    )
    assert res_no_col["completeness_summary"] == "COMPLETE"
    assert not any(col == "FLAG_ROW" for _, col, _ in calls_no_col)
    assert not any("FLAG_ROW" in c for c in res_no_col["provenance"]["casa_calls"])


def test_field_token_exact_fallback_for_numeric_and_glob_names(tmp_path):
    res, _ = _run_mock_ms(
        tmp_path,
        ["12345", "SRC[1]", "TARGET"],
        {0: {"n_rows": 2}, 1: {"n_rows": 2}, 2: {"n_rows": 2}},
        field="12345,SRC[1]",
    )
    assert res["completeness_summary"] == "COMPLETE"
    assert [p["field_name"] for p in res["data"]["per_field"]] == ["12345", "SRC[1]"]
