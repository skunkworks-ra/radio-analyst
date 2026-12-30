"""Unit tests for ms_inspect.tools.vis_amp_time_stats."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from ms_inspect.exceptions import ComputationError
from ms_inspect.tools import vis_amp_time_stats
from ms_inspect.util.formatting import wire_envelope


def _rec(
    *,
    field_id: int,
    field_name: str,
    amp_mean: float,
    npts: int = 1000,
    total_pts: int | None = None,
    scan: int = 1,
    time_mjd_s: float = 5.0e9,
    amp_median: float | None = None,
    amp_p95: float | None = None,
) -> dict:
    rec: dict = {
        "scan": scan,
        "time_mjd_s": time_mjd_s,
        "field_id": field_id,
        "field_name": field_name,
        "sum_amp": amp_mean * npts if npts > 0 else 0.0,
        "npts": npts,
        "total_pts": npts if total_pts is None else total_pts,
    }
    if amp_median is not None:
        rec["amp_median"] = amp_median
    if amp_p95 is not None:
        rec["amp_p95"] = amp_p95
    return rec


def _make_fake_ms_dir(tmp_path: Path, name: str = "demo.ms") -> Path:
    ms_dir = tmp_path / name
    ms_dir.mkdir()
    (ms_dir / "table.info").write_text("Type = Measurement Set\n")
    return ms_dir


# ---------------------------------------------------------------------------
# Zero-median fields & strict JSON safety
# ---------------------------------------------------------------------------


def test_zero_median_spikes_rank_above_finite_ratios_and_are_json_safe():
    records = [
        # Field 0: zero median with two RFI spikes (10 Jy and 500 Jy)
        *[
            _rec(field_id=0, field_name="ZERO_MED", amp_mean=0.0, time_mjd_s=5.0e9 + i)
            for i in range(4)
        ],
        _rec(field_id=0, field_name="ZERO_MED", amp_mean=10.0, time_mjd_s=5.0e9 + 4),
        _rec(field_id=0, field_name="ZERO_MED", amp_mean=500.0, time_mjd_s=5.0e9 + 5),
        # Field 1: normal quiet field (ratio = 1.0)
        *[
            _rec(field_id=1, field_name="QUIET", amp_mean=1.0, time_mjd_s=5.0e9 + 20 + i)
            for i in range(4)
        ],
        # Field 2: all-zero field (0 / 0 must NOT rank above 1.0x quiet integrations)
        *[
            _rec(field_id=2, field_name="ALL_ZERO", amp_mean=0.0, time_mjd_s=5.0e9 + 40 + i)
            for i in range(3)
        ],
    ]

    summary = vis_amp_time_stats.summarize_integration_amplitudes(records, top_k=7)
    json.dumps(summary, allow_nan=False)

    outliers = summary["top_outliers"]
    assert len(outliers) == 7
    # 500 Jy spike ranks #1, 10 Jy spike ranks #2 (tie-broken by amp_mean).
    assert outliers[0]["field_name"] == "ZERO_MED"
    assert outliers[0]["amp_mean"] == pytest.approx(500.0)
    assert outliers[0]["ratio_to_median"] is None
    assert outliers[0]["ratio_unbounded"] is True
    assert outliers[0]["sigma_above_median"] is None

    assert outliers[1]["field_name"] == "ZERO_MED"
    assert outliers[1]["amp_mean"] == pytest.approx(10.0)
    assert outliers[1]["ratio_to_median"] is None
    assert outliers[1]["ratio_unbounded"] is True

    # Quiet 1.0x integrations rank #3..#6 ahead of 0.0 / 0.0 integrations at #7.
    for out in outliers[2:6]:
        assert out["field_name"] == "QUIET"
        assert out["ratio_to_median"] == pytest.approx(1.0)
        assert "ratio_unbounded" not in out

    assert outliers[6]["amp_mean"] == pytest.approx(0.0)
    assert outliers[6]["ratio_to_median"] is None
    assert "ratio_unbounded" not in outliers[6]
    assert outliers[6]["sigma_above_median"] == pytest.approx(0.0)

    unbounded_warns = [w for w in summary["warnings"] if "unbounded ratio_to_median" in w]
    assert len(unbounded_warns) == 1
    assert "ZERO_MED" in unbounded_warns[0]
    assert "2 qualified" in unbounded_warns[0]
    assert "exceed any finite threshold" in unbounded_warns[0]


def test_all_zero_field_emits_no_unbounded_warning():
    records = [
        _rec(field_id=0, field_name="ALL_ZERO", amp_mean=0.0, time_mjd_s=5.0e9 + i)
        for i in range(4)
    ]
    summary = vis_amp_time_stats.summarize_integration_amplitudes(records, top_k=3)
    json.dumps(summary, allow_nan=False)
    assert summary["warnings"] == []
    for out in summary["top_outliers"]:
        assert out["ratio_to_median"] is None
        assert "ratio_unbounded" not in out
        assert out["sigma_above_median"] == pytest.approx(0.0)


def test_zero_median_low_npts_stub_ranks_below_qualified_burst_with_zero_qualified_warning():
    records = [
        # Field 0: zero-median field whose only positive point is a tiny low-npts stub
        *[
            _rec(field_id=0, field_name="ZERO_STUB", amp_mean=0.0, npts=1000, time_mjd_s=5.0e9 + i)
            for i in range(4)
        ],
        _rec(
            field_id=0,
            field_name="ZERO_STUB",
            amp_mean=500.0,
            npts=5,
            total_pts=1000,
            time_mjd_s=5.0e9 + 4,
        ),
        # Field 1: qualified full-npts integrations with a 3.5x RFI burst
        *[
            _rec(
                field_id=1, field_name="TARGET", amp_mean=1.0, npts=1000, time_mjd_s=5.0e9 + 20 + i
            )
            for i in range(5)
        ],
        _rec(field_id=1, field_name="TARGET", amp_mean=3.5, npts=1000, time_mjd_s=5.0e9 + 25),
    ]
    summary = vis_amp_time_stats.summarize_integration_amplitudes(records, top_k=5)
    json.dumps(summary, allow_nan=False)

    top = summary["top_outliers"][0]
    assert top["field_name"] == "TARGET"
    assert top["npts"] == 1000
    assert top["ratio_to_median"] == pytest.approx(3.5)

    unbounded_warns = [w for w in summary["warnings"] if "unbounded ratio_to_median" in w]
    assert len(unbounded_warns) == 1
    assert "0 qualified" in unbounded_warns[0]
    assert "exceed any finite threshold" not in unbounded_warns[0]


def test_all_nonfinite_sum_amp_and_nonfinite_optional_metrics_are_json_safe():
    # (a) All live records have non-finite sum_amp -> n_live == 0 still returns "warnings"
    bad_only = [
        {
            "scan": 1,
            "time_mjd_s": 5.0e9,
            "field_id": 0,
            "field_name": "BAD",
            "sum_amp": float("nan"),
            "npts": 100,
            "total_pts": 100,
        },
        {
            "scan": 1,
            "time_mjd_s": 5.0e9 + 1.0,
            "field_id": 0,
            "field_name": "BAD",
            "sum_amp": float("inf"),
            "npts": 100,
            "total_pts": 100,
        },
    ]
    empty_sum = vis_amp_time_stats.summarize_integration_amplitudes(bad_only, top_k=5)
    json.dumps(empty_sum, allow_nan=False)
    assert empty_sum["n_integrations"] == 2
    assert empty_sum["n_integrations_unflagged"] == 0
    assert empty_sum["median_amp"] is None
    assert "warnings" in empty_sum
    assert any("2 integration record(s) with non-finite" in w for w in empty_sum["warnings"])

    # (b) Non-finite optional amp_median / amp_p95 fall back cleanly to amp_mean
    mixed = [
        _rec(field_id=0, field_name="F0", amp_mean=1.0, time_mjd_s=5.0e9 + i) for i in range(3)
    ] + [
        _rec(
            field_id=0,
            field_name="F0",
            amp_mean=4.0,
            time_mjd_s=5.0e9 + 3,
            amp_median=float("nan"),
            amp_p95=float("inf"),
        )
    ]
    mixed_sum = vis_amp_time_stats.summarize_integration_amplitudes(mixed, top_k=2)
    json.dumps(mixed_sum, allow_nan=False)
    top = mixed_sum["top_outliers"][0]
    assert top["amp_median"] == pytest.approx(4.0)
    assert top["amp_p95"] == pytest.approx(4.0)


# ---------------------------------------------------------------------------
# Low-npts scan-edge stub starvation & heterogeneous mosaics
# ---------------------------------------------------------------------------


def test_low_npts_edge_stubs_cannot_starve_full_integration_rfi_burst():
    records = [
        # 5 scan-edge stubs with tiny npts and 10x amplitude ratios
        *[
            _rec(
                field_id=0,
                field_name="TGT",
                amp_mean=10.0 + i,
                npts=5,
                total_pts=1000,
                time_mjd_s=5.0e9 + i,
            )
            for i in range(5)
        ],
        # 9 quiet full-npts integrations + 1 genuine 3.5x RFI burst
        *[
            _rec(field_id=0, field_name="TGT", amp_mean=1.0, npts=1000, time_mjd_s=5.0e9 + 10 + i)
            for i in range(9)
        ],
        _rec(field_id=0, field_name="TGT", amp_mean=3.5, npts=1000, time_mjd_s=5.0e9 + 19),
    ]
    summary = vis_amp_time_stats.summarize_integration_amplitudes(records, top_k=5)
    assert summary["median_npts"] == 1000
    assert len(summary["top_outliers"]) == 5
    # Genuine 3.5x burst ranks #1; all 5 slots are qualified full-npts integrations.
    assert summary["top_outliers"][0]["ratio_to_median"] == pytest.approx(3.5)
    assert all(out["npts"] >= 0.25 * summary["median_npts"] for out in summary["top_outliers"])
    # Routine edge stubs on a field with normal field_median_npts must NOT emit low-npts field warning.
    assert not any("field_median_npts < 0.25" in w for w in summary["warnings"])


def test_fewer_qualified_than_top_k_fills_remaining_slots_with_stubs():
    records = [
        _rec(field_id=0, field_name="TGT", amp_mean=1.0, npts=1000, time_mjd_s=5.0e9 + 0),
        _rec(field_id=0, field_name="TGT", amp_mean=1.0, npts=1000, time_mjd_s=5.0e9 + 1),
        _rec(field_id=0, field_name="TGT", amp_mean=3.0, npts=1000, time_mjd_s=5.0e9 + 2),
        _rec(
            field_id=0,
            field_name="TGT",
            amp_mean=9.0,
            npts=10,
            total_pts=1000,
            time_mjd_s=5.0e9 + 3,
        ),
        _rec(
            field_id=0,
            field_name="TGT",
            amp_mean=7.0,
            npts=10,
            total_pts=1000,
            time_mjd_s=5.0e9 + 4,
        ),
    ]
    summary = vis_amp_time_stats.summarize_integration_amplitudes(records, top_k=5)
    npts_seq = [out["npts"] for out in summary["top_outliers"]]
    assert npts_seq == [1000, 1000, 1000, 10, 10]
    assert summary["top_outliers"][0]["amp_mean"] == pytest.approx(3.0)
    assert summary["top_outliers"][3]["amp_mean"] == pytest.approx(9.0)
    assert summary["top_outliers"][4]["amp_mean"] == pytest.approx(7.0)


def test_heterogeneous_mosaic_low_npts_field_emits_warning_and_top_k_zero_works():
    records = [
        *[
            _rec(field_id=0, field_name="FULL_FLD", amp_mean=1.0, npts=1000, time_mjd_s=5.0e9 + i)
            for i in range(6)
        ],
        *[
            _rec(
                field_id=1,
                field_name="SPARSE_FLD",
                amp_mean=1.0,
                npts=100,
                time_mjd_s=5.0e9 + 20 + i,
            )
            for i in range(4)
        ],
    ]
    summary = vis_amp_time_stats.summarize_integration_amplitudes(records, top_k=0)
    assert summary["top_outliers"] == []
    assert summary["median_npts"] == 1000
    low_warns = [w for w in summary["warnings"] if "field_median_npts < 0.25" in w]
    assert len(low_warns) == 1
    assert "SPARSE_FLD (id=1, median_npts=100)" in low_warns[0]


# ---------------------------------------------------------------------------
# 1-2 integration field blind spot (n < 3)
# ---------------------------------------------------------------------------


def test_short_fields_n1_and_n2_report_field_n_integrations_and_warning():
    # n == 1
    one = vis_amp_time_stats.summarize_integration_amplitudes(
        [_rec(field_id=0, field_name="SINGLE", amp_mean=1000.0, npts=500)],
        top_k=5,
    )
    assert one["top_outliers"][0]["field_n_integrations"] == 1
    assert one["top_outliers"][0]["ratio_to_median"] == pytest.approx(1.0)
    assert any(
        "< 3 unflagged integrations" in w and "SINGLE (id=0, n=1)" in w for w in one["warnings"]
    )

    # n == 2 with extreme 500x spike: ratio_to_median is strictly < 2.0
    two = vis_amp_time_stats.summarize_integration_amplitudes(
        [
            _rec(field_id=0, field_name="PAIR", amp_mean=1.0, npts=500, time_mjd_s=5.0e9 + 0),
            _rec(field_id=0, field_name="PAIR", amp_mean=500.0, npts=500, time_mjd_s=5.0e9 + 1),
            # Fully flagged integration must NOT inflate field_n_integrations
            _rec(
                field_id=0,
                field_name="PAIR",
                amp_mean=0.0,
                npts=0,
                total_pts=500,
                time_mjd_s=5.0e9 + 2,
            ),
        ],
        top_k=5,
    )
    assert two["top_outliers"][0]["field_n_integrations"] == 2
    assert two["top_outliers"][0]["ratio_to_median"] == pytest.approx(500.0 / 250.5, abs=1e-4)
    assert two["top_outliers"][0]["ratio_to_median"] < 2.0
    assert any(
        "< 3 unflagged integrations" in w and "PAIR (id=0, n=2)" in w for w in two["warnings"]
    )


def test_short_fields_warning_is_consolidated_and_deterministic_on_large_mosaic():
    # Insert fields in reverse order to verify deterministic sorting by field_id
    records = []
    for fid in reversed(range(20)):
        records.append(
            _rec(field_id=fid, field_name=f"P{fid:02d}", amp_mean=1.0, time_mjd_s=5.0e9 + fid * 10)
        )
        records.append(
            _rec(
                field_id=fid,
                field_name=f"P{fid:02d}",
                amp_mean=2.0,
                time_mjd_s=5.0e9 + fid * 10 + 1,
            )
        )

    summary = vis_amp_time_stats.summarize_integration_amplitudes(records, top_k=3)
    short_warns = [w for w in summary["warnings"] if "< 3 unflagged integrations" in w]
    assert len(short_warns) == 1
    assert "20 field(s)" in short_warns[0]
    assert (
        "P00 (id=0, n=2), P01 (id=1, n=2), P02 (id=2, n=2), P03 (id=3, n=2), P04 (id=4, n=2), +15 more"
        in short_warns[0]
    )


def test_n_ge_3_field_counts_unflagged_only_and_emits_no_short_warning():
    records = [
        *[
            _rec(field_id=0, field_name="GOOD", amp_mean=1.0, npts=100, time_mjd_s=5.0e9 + i)
            for i in range(3)
        ],
        _rec(
            field_id=0, field_name="GOOD", amp_mean=0.0, npts=0, total_pts=100, time_mjd_s=5.0e9 + 3
        ),
    ]
    summary = vis_amp_time_stats.summarize_integration_amplitudes(records, top_k=2)
    assert summary["top_outliers"][0]["field_n_integrations"] == 3
    assert summary["warnings"] == []


# ---------------------------------------------------------------------------
# run(): empty FIELD guard & mocked multi-field end-to-end deduplication
# ---------------------------------------------------------------------------


def test_run_empty_field_table_avoids_invalid_taql_and_returns_unavailable(tmp_path: Path):
    ms_dir = _make_fake_ms_dir(tmp_path, "empty_field.ms")

    fld_tb = MagicMock()
    fld_tb.__enter__.return_value = fld_tb
    fld_tb.nrows.return_value = 0

    spw_tb = MagicMock()
    spw_tb.__enter__.return_value = spw_tb
    spw_tb.nrows.return_value = 1

    dd_tb = MagicMock()
    dd_tb.__enter__.return_value = dd_tb
    dd_tb.nrows.return_value = 1
    dd_tb.getcol.return_value = [0]

    main_tb = MagicMock()
    main_tb.__enter__.return_value = main_tb
    main_tb.colnames.return_value = [
        "CORRECTED_DATA",
        "FLAG",
        "FLAG_ROW",
        "TIME",
        "SCAN_NUMBER",
        "FIELD_ID",
    ]

    def fake_open(path, **kw):
        p = str(path)
        if p.endswith("FIELD"):
            return fld_tb
        if p.endswith("SPECTRAL_WINDOW"):
            return spw_tb
        if p.endswith("DATA_DESCRIPTION"):
            return dd_tb
        return main_tb

    with (
        patch.object(vis_amp_time_stats, "open_table", side_effect=fake_open),
        patch.object(
            vis_amp_time_stats, "parallel_corr_by_ddid", return_value=[[(0, "RR"), (3, "LL")]]
        ),
    ):
        env = vis_amp_time_stats.run(str(ms_dir), field="", datacolumn="CORRECTED_DATA", top_k=5)
        # Invalid spw and missing datacolumn still raise ComputationError even when FIELD is empty.
        with pytest.raises(ComputationError):
            vis_amp_time_stats.run(str(ms_dir), field="", spw="99", datacolumn="CORRECTED_DATA")
        with pytest.raises(ComputationError):
            vis_amp_time_stats.run(str(ms_dir), field="", datacolumn="MODEL_DATA")
        with pytest.raises(ComputationError):
            vis_amp_time_stats.run(str(ms_dir), field="3C286", datacolumn="CORRECTED_DATA")

    main_tb.query.assert_not_called()
    fld_tb.getcol.assert_not_called()
    assert env["status"] == "ok"
    assert env["completeness_summary"] == "UNAVAILABLE"
    assert env["data"]["median_amp"]["note"] == "FIELD table is empty"
    assert any("FIELD table is empty" in w for w in env["warnings"])
    assert not any("tb.query(per DATA_DESC_ID)" in c for c in env["provenance"]["casa_calls"])

    wire = wire_envelope(env)
    json.dumps(wire, allow_nan=False)
    assert wire["data"]["selected_fields"] == []
    assert wire["data"]["n_integrations"] == 0
    assert wire["data"]["top_outliers"] == []


def test_run_multifield_end_to_end_ranking_second_pass_and_warnings(tmp_path: Path):
    """
    End-to-end mocked run() across 2 DDIDs and 3 fields:
    - Field 0 (ZERO_MED): 3 zero-amp integrations + 1 skewed 500 Jy spike (amp_median != amp_mean)
    - Field 1 (STUB_TARGET): 5 low-npts 10x stubs + 7 quiet full-npts + 1 skewed 4x full-npts burst
    - Field 2 (SHORT_PAIR): 2 integrations [1.0, 100.0] (n < 3 blind spot)

    Verifies run() delegates top-K selection to the shared ranking helper so
    second-pass exact amp_median/amp_p95 queries hit the genuine outliers (not
    low-npts stubs), zero-median spikes rank #1 with strict JSON safety, and
    both zero-median and n < 3 warnings propagate to the response envelope.
    """
    ms_dir = _make_fake_ms_dir(tmp_path, "multifield.ms")

    # Build per-DDID row tables: shape [n_corr=4, n_chan=4, n_rows]
    # Parallel indices are [0, 3] -> 2 * 4 = 8 points per unflagged row.
    # Full integration = 10 rows per DDID * 2 DDIDs = 160 npts.
    # Edge stub = 1 row in DDID 0 only -> 8 npts (< 0.25 * 160 = 40).
    ddid_rows: dict[int, list[dict]] = {0: [], 1: []}

    def add_integration(
        *,
        ddids: list[int],
        scan: int,
        t: float,
        fid: int,
        amps_per_row: list[float],
    ) -> None:
        for d in ddids:
            for amp_val in amps_per_row:
                vis = np.zeros((4, 4), dtype=np.complex128)
                vis[0, :] = amp_val
                vis[3, :] = amp_val
                ddid_rows[d].append(
                    {
                        "SCAN_NUMBER": scan,
                        "TIME": t,
                        "FIELD_ID": fid,
                        "FLAG_ROW": False,
                        "VIS": vis,
                        "FLAG": np.zeros((4, 4), dtype=bool),
                    }
                )

    t0 = 5.0e9
    # Field 0 (ZERO_MED): 3 zero integrations + 1 skewed spike (9 rows @ 100, 1 row @ 4100 -> mean=500, median=100, p95=4100)
    for k in range(3):
        add_integration(ddids=[0, 1], scan=1, t=t0 + k * 10.0, fid=0, amps_per_row=[0.0] * 10)
    add_integration(
        ddids=[0, 1],
        scan=1,
        t=t0 + 30.0,
        fid=0,
        amps_per_row=[100.0] * 9 + [4100.0],
    )

    # Field 1 (STUB_TARGET): 5 low-npts 10x stubs (DDID 0 only, 1 row -> npts=8)
    for k in range(5):
        add_integration(
            ddids=[0],
            scan=2,
            t=t0 + 100.0 + k * 10.0,
            fid=1,
            amps_per_row=[10.0 + k],
        )
    # Field 1: 7 quiet full-npts integrations (amp=1.0) so field_median_amp == 1.0
    for k in range(7):
        add_integration(
            ddids=[0, 1],
            scan=2,
            t=t0 + 200.0 + k * 10.0,
            fid=1,
            amps_per_row=[1.0] * 10,
        )
    # Field 1: 1 genuine full-npts 4x RFI burst with skewed distribution
    # (9 rows @ 1.0, 1 row @ 31.0 -> mean=4.0, median=1.0, p95=31.0)
    add_integration(
        ddids=[0, 1],
        scan=2,
        t=t0 + 270.0,
        fid=1,
        amps_per_row=[1.0] * 9 + [31.0],
    )

    # Field 2 (SHORT_PAIR): 2 integrations [1.0, 100.0] -> ratio_to_median = 100/50.5 = 1.9802 < 2.0
    add_integration(ddids=[0, 1], scan=3, t=t0 + 300.0, fid=2, amps_per_row=[1.0] * 10)
    add_integration(ddids=[0, 1], scan=3, t=t0 + 310.0, fid=2, amps_per_row=[100.0] * 10)

    def make_subtable(rows: list[dict]) -> MagicMock:
        sub = MagicMock()
        sub.nrows.return_value = len(rows)

        def getcol(col: str, startrow: int = 0, nrow: int = -1):
            sl = rows[startrow:] if nrow < 0 else rows[startrow : startrow + nrow]
            if col == "CORRECTED_DATA":
                return np.stack([r["VIS"] for r in sl], axis=2)
            if col == "FLAG":
                return np.stack([r["FLAG"] for r in sl], axis=2)
            return np.array([r[col] for r in sl])

        sub.getcol.side_effect = getcol
        return sub

    def main_query(expr: str) -> MagicMock:
        m_dd = re.search(r"DATA_DESC_ID == (\d+)", expr)
        assert m_dd is not None
        ddid = int(m_dd.group(1))
        rows = ddid_rows[ddid]

        m_fids = re.search(r"FIELD_ID IN \[([^\]]*)\]", expr)
        if m_fids is not None:
            allowed_fids = {int(x) for x in m_fids.group(1).split(",") if x.strip()}
            rows = [r for r in rows if r["FIELD_ID"] in allowed_fids]

        m_fid = re.search(r"FIELD_ID == (\d+)", expr)
        if m_fid is not None:
            rows = [r for r in rows if r["FIELD_ID"] == int(m_fid.group(1))]

        m_sc = re.search(r"SCAN_NUMBER == (\d+)", expr)
        if m_sc is not None:
            rows = [r for r in rows if r["SCAN_NUMBER"] == int(m_sc.group(1))]

        m_t = re.search(r"ABS\(TIME - ([0-9.]+)\) < 0\.002", expr)
        if m_t is not None:
            target_t = float(m_t.group(1))
            rows = [r for r in rows if abs(r["TIME"] - target_t) < 0.002]

        return make_subtable(rows)

    fld_tb = MagicMock()
    fld_tb.__enter__.return_value = fld_tb
    fld_tb.nrows.return_value = 3
    fld_tb.getcol.return_value = ["ZERO_MED", "STUB_TARGET", "SHORT_PAIR"]

    spw_tb = MagicMock()
    spw_tb.__enter__.return_value = spw_tb
    spw_tb.nrows.return_value = 2

    dd_tb = MagicMock()
    dd_tb.__enter__.return_value = dd_tb
    dd_tb.nrows.return_value = 2
    dd_tb.getcol.return_value = [0, 1]

    main_tb = MagicMock()
    main_tb.__enter__.return_value = main_tb
    main_tb.colnames.return_value = [
        "CORRECTED_DATA",
        "FLAG",
        "FLAG_ROW",
        "TIME",
        "SCAN_NUMBER",
        "FIELD_ID",
    ]
    main_tb.query.side_effect = main_query

    def fake_open(path, **kw):
        p = str(path)
        if p.endswith("FIELD"):
            return fld_tb
        if p.endswith("SPECTRAL_WINDOW"):
            return spw_tb
        if p.endswith("DATA_DESCRIPTION"):
            return dd_tb
        return main_tb

    with (
        patch.object(vis_amp_time_stats, "open_table", side_effect=fake_open),
        patch.object(
            vis_amp_time_stats,
            "parallel_corr_by_ddid",
            return_value=[[(0, "RR"), (3, "LL")], [(0, "RR"), (3, "LL")]],
        ),
    ):
        env = vis_amp_time_stats.run(str(ms_dir), field="", datacolumn="CORRECTED_DATA", top_k=3)

    wire = wire_envelope(env)
    json.dumps(wire, allow_nan=False)
    assert wire["status"] == "ok"
    assert wire["completeness_summary"] == "COMPLETE"
    assert wire["data"]["selected_spws"] == [0, 1]
    assert wire["data"]["median_npts"] == 160

    outliers = wire["data"]["top_outliers"]
    assert len(outliers) == 3

    # #1: ZERO_MED 500 Jy spike with exact second-pass amp_median=100.0 and amp_p95=4100.0
    assert outliers[0]["field_name"] == "ZERO_MED"
    assert outliers[0]["field_n_integrations"] == 4
    assert outliers[0]["amp_mean"] == pytest.approx(500.0)
    assert outliers[0]["amp_median"] == pytest.approx(100.0)
    assert outliers[0]["amp_p95"] == pytest.approx(4100.0)
    assert outliers[0]["ratio_to_median"] is None
    assert outliers[0]["ratio_unbounded"] is True

    # #2: STUB_TARGET 4x full-npts burst (NOT starved by 5 low-npts 10x stubs),
    # with exact second-pass amp_median=1.0 and amp_p95=31.0
    assert outliers[1]["field_name"] == "STUB_TARGET"
    assert outliers[1]["field_n_integrations"] == 13
    assert outliers[1]["npts"] == 160
    assert outliers[1]["amp_mean"] == pytest.approx(4.0)
    assert outliers[1]["amp_median"] == pytest.approx(1.0)
    assert outliers[1]["amp_p95"] == pytest.approx(31.0)
    assert outliers[1]["ratio_to_median"] == pytest.approx(4.0)
    assert "ratio_unbounded" not in outliers[1]

    # #3: SHORT_PAIR 100 Jy dump (ratio = 100 / 50.5 = 1.9802, field_n_integrations = 2)
    assert outliers[2]["field_name"] == "SHORT_PAIR"
    assert outliers[2]["field_n_integrations"] == 2
    assert outliers[2]["ratio_to_median"] == pytest.approx(100.0 / 50.5, abs=1e-4)

    # Both warnings propagated cleanly into the envelope
    assert any("unbounded ratio_to_median" in w and "ZERO_MED" in w for w in wire["warnings"])
    assert any(
        "< 3 unflagged integrations" in w and "SHORT_PAIR (id=2, n=2)" in w
        for w in wire["warnings"]
    )
