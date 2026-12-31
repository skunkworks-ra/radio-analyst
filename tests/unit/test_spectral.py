"""CASA-free unit tests for ms_correlator_config and ms_spectral_window_list."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from ms_inspect.tools import spectral
from ms_inspect.util.telescope import profile_from_name


def _make_ms_dir(tmp_path: Path, name: str = "obs.ms", *, with_dd: bool = True) -> Path:
    ms_dir = tmp_path / name
    ms_dir.mkdir(exist_ok=True)
    (ms_dir / "table.info").write_text("Type = Measurement Set\n")
    (ms_dir / "POLARIZATION").mkdir(exist_ok=True)
    if with_dd:
        (ms_dir / "DATA_DESCRIPTION").mkdir(exist_ok=True)
    return ms_dir


def _mock_msmd_basic(n_spw: int = 1) -> MagicMock:
    msmd = MagicMock()
    msmd.__enter__.return_value = msmd
    msmd.fieldnames.return_value = ["SRC"]
    msmd.scannumbers.return_value = [1]
    msmd.nspw.return_value = n_spw
    msmd.timesforscans.return_value = [5.1e9, 5.1e9 + 10.0, 5.1e9 + 20.0]
    return msmd


def _mock_main_table(nrows: object, getcol_fn) -> MagicMock:
    tb = MagicMock()
    tb.__enter__.return_value = tb
    tb.nrows.return_value = nrows
    tb.getcol.side_effect = getcol_fn
    return tb


class TestCorrelatorConfigActiveDdids:
    def test_mstransform_reindex_false_2corr_split_not_full_stokes(self, tmp_path):
        """mstransform(reindex=False) keeps unused 4-corr DATA_DESCRIPTION & POLARIZATION rows;
        filtering by active MAIN.DATA_DESC_ID reports full_stokes=False and n_pol_setups=1."""
        ms_dir = _make_ms_dir(tmp_path, "reindex_false_2corr.ms")
        main_tb = _mock_main_table(
            12,
            lambda col, startrow=0, nrow=12: np.zeros(nrow, dtype=np.int32),
        )

        with (
            patch.object(
                spectral,
                "_read_polarization_table",
                return_value=({0: [5, 8], 1: [5, 6, 7, 8]}, ["tb.open(POLARIZATION)"]),
            ),
            patch.object(
                spectral,
                "_read_data_description_table",
                return_value=({0: (0, 0), 1: (1, 1)}, ["tb.open(DATA_DESCRIPTION)"]),
            ),
            patch.object(spectral, "open_table", return_value=main_tb),
            patch.object(spectral, "open_msmd", return_value=_mock_msmd_basic()),
        ):
            res = spectral.run_correlator_config(str(ms_dir))

        data = res["data"]
        assert data["full_stokes"]["value"] is False
        assert data["polarization_basis"]["value"] == "circular"
        assert data["correlation_products"]["value"] == ["LL", "RR"]
        assert data["n_pol_setups"] == 1
        assert any(
            "unreferenced" in w and "active MAIN DATA_DESC_ID / DATA_DESCRIPTION row" in w
            for w in res["warnings"]
        )
        assert any("unique DATA_DESC_ID" in c for c in res["provenance"]["casa_calls"])

    def test_multi_chunk_main_discovers_late_ddid(self, tmp_path):
        """Bounded chunked reads scan beyond the first 200k rows to find DDIDs in later chunks."""
        ms_dir = _make_ms_dir(tmp_path, "multi_chunk.ms")
        total_rows = spectral._DATA_DESC_CHUNK_ROWS * 2 + 50
        calls: list[tuple[int, int]] = []

        def getcol(col, startrow=0, nrow=0):
            calls.append((startrow, nrow))
            if startrow < spectral._DATA_DESC_CHUNK_ROWS * 2:
                return np.zeros(nrow, dtype=np.int32)
            return np.ones(nrow, dtype=np.int32)

        main_tb = _mock_main_table(total_rows, getcol)

        with (
            patch.object(
                spectral,
                "_read_polarization_table",
                return_value=({0: [5, 8], 1: [5, 6, 7, 8]}, []),
            ),
            patch.object(
                spectral,
                "_read_data_description_table",
                return_value=({0: (0, 0), 1: (1, 1)}, []),
            ),
            patch.object(spectral, "open_table", return_value=main_tb),
            patch.object(spectral, "open_msmd", return_value=_mock_msmd_basic(n_spw=2)),
        ):
            res = spectral.run_correlator_config(str(ms_dir))

        assert len(calls) == 3
        assert res["data"]["full_stokes"]["value"] is True
        assert res["data"]["n_pol_setups"] == 2

    def test_early_exit_once_all_expected_ddids_seen(self, tmp_path):
        """Chunk loop stops immediately once all expected DATA_DESCRIPTION rows are observed."""
        ms_dir = _make_ms_dir(tmp_path, "early_exit.ms")
        total_rows = spectral._DATA_DESC_CHUNK_ROWS * 3
        calls: list[tuple[int, int]] = []

        def getcol(col, startrow=0, nrow=0):
            calls.append((startrow, nrow))
            arr = np.zeros(nrow, dtype=np.int32)
            arr[-1] = 1
            return arr

        main_tb = _mock_main_table(total_rows, getcol)
        with patch.object(spectral, "open_table", return_value=main_tb):
            active = spectral._read_active_ddids(str(ms_dir), expected_n_dd=2)

        assert active == {0, 1}
        assert len(calls) == 1

    @pytest.mark.parametrize(
        "nrows,col_val",
        [
            (0, np.array([], dtype=np.int32)),
            (-5, np.array([], dtype=np.int32)),
            (True, np.array([0], dtype=np.int32)),
            ("10", np.array([0], dtype=np.int32)),
            (MagicMock(), np.array([0], dtype=np.int32)),
            (4, np.array([0.0, 1.0, 0.0, 1.0], dtype=np.float64)),
            (4, np.array([True, False, True, False], dtype=bool)),
            (4, np.array(["0", "1", "0", "1"])),
        ],
    )
    def test_read_active_ddids_mock_safe_fallbacks(self, tmp_path, nrows, col_val):
        ms_dir = _make_ms_dir(tmp_path, "fallback.ms")
        main_tb = _mock_main_table(nrows, lambda col, **kw: col_val)
        with patch.object(spectral, "open_table", return_value=main_tb):
            assert spectral._read_active_ddids(str(ms_dir), expected_n_dd=2) is None

    def test_read_active_ddids_zero_expected_or_open_error(self, tmp_path):
        ms_dir = _make_ms_dir(tmp_path, "err.ms")
        assert spectral._read_active_ddids(str(ms_dir), expected_n_dd=0) is None
        with patch.object(spectral, "open_table", side_effect=RuntimeError("no casa")):
            assert spectral._read_active_ddids(str(ms_dir), expected_n_dd=2) is None

    def test_out_of_range_main_ddid_falls_back_with_warning(self, tmp_path):
        ms_dir = _make_ms_dir(tmp_path, "bad_ddid.ms")
        main_tb = _mock_main_table(4, lambda col, **kw: np.full(4, 99, dtype=np.int32))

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
            patch.object(spectral, "open_table", return_value=main_tb),
            patch.object(spectral, "open_msmd", return_value=_mock_msmd_basic()),
        ):
            res = spectral.run_correlator_config(str(ms_dir))

        assert res["data"]["full_stokes"]["value"] is False
        assert res["data"]["n_pol_setups"] == 1
        assert any("did not match any DATA_DESCRIPTION row" in w for w in res["warnings"])
        assert any("not cited by DATA_DESCRIPTION;" in w for w in res["warnings"])


class TestSpectralWindowNameStripping:
    def test_whitespace_only_and_padded_spw_names_stripped(self, tmp_path):
        ms_dir = _make_ms_dir(tmp_path, "spw_names.ms")
        msmd = MagicMock()
        msmd.__enter__.return_value = msmd
        msmd.nspw.return_value = 4
        msmd.chanfreqs.side_effect = lambda sid: np.linspace(1.4e9, 1.5e9, 64)
        msmd.chanwidths.side_effect = lambda sid: np.full(64, 1.5625e6)
        msmd.intentsforspw.return_value = ["OBSERVE_TARGET#ON_SOURCE"]

        with (
            patch.object(spectral, "resolve_telescope", return_value=profile_from_name("VLA")),
            patch.object(
                spectral,
                "_read_spw_names",
                return_value={0: "   ", 1: "\t\n", 2: "  EVLA_L#A0C0#0  ", 3: ""},
            ),
            patch.object(spectral, "_read_polarization_table", return_value=({0: [5, 8]}, [])),
            patch.object(
                spectral,
                "_read_data_description_table",
                return_value=({0: (0, 0), 1: (1, 0), 2: (2, 0), 3: (3, 0)}, []),
            ),
            patch.object(spectral, "open_msmd", return_value=msmd),
        ):
            res = spectral.run_spectral_window_list(str(ms_dir))

        names = [w["spw_name"] for w in res["data"]["spectral_windows"]]
        assert names == [None, None, "EVLA_L#A0C0#0", None]

    def test_read_spw_names_strips_table_values_and_alma_science_spws(self, tmp_path):
        ms_dir = _make_ms_dir(tmp_path, "alma_spw.ms")
        spw_tb = MagicMock()
        spw_tb.__enter__.return_value = spw_tb
        spw_tb.getcol.return_value = ["  WVR#NOMINAL  ", "  ALMA_RB_06#BB_1#SW-01#FULL_RES  "]

        with patch.object(spectral, "open_table", return_value=spw_tb):
            parsed = spectral._read_spw_names(str(ms_dir))
        assert parsed == {0: "WVR#NOMINAL", 1: "ALMA_RB_06#BB_1#SW-01#FULL_RES"}

        msmd = MagicMock()
        msmd.__enter__.return_value = msmd
        msmd.nspw.return_value = 2
        msmd.chanfreqs.side_effect = lambda sid: (
            np.linspace(183e9, 184e9, 4) if sid == 0 else np.linspace(230e9, 232e9, 64)
        )
        msmd.chanwidths.side_effect = lambda sid: (
            np.full(4, 2.5e8) if sid == 0 else np.full(64, 3.125e7)
        )
        msmd.intentsforspw.side_effect = lambda sid: (
            [] if sid == 0 else ["OBSERVE_TARGET#ON_SOURCE"]
        )

        with (
            patch.object(spectral, "resolve_telescope", return_value=profile_from_name("ALMA")),
            patch.object(
                spectral,
                "_read_spw_names",
                return_value={0: "  WVR#NOMINAL  ", 1: "  ALMA_RB_06#BB_1#SW-01#FULL_RES  "},
            ),
            patch.object(spectral, "_read_polarization_table", return_value=({0: [9, 12]}, [])),
            patch.object(
                spectral, "_read_data_description_table", return_value=({0: (0, 0), 1: (1, 0)}, [])
            ),
            patch.object(spectral, "open_msmd", return_value=msmd),
        ):
            res = spectral.run_spectral_window_list(str(ms_dir))

        assert res["data"]["suggested"]["restricted_to_science_spws"] == [1]
        assert res["data"]["spectral_windows"][1]["spw_name"] == "ALMA_RB_06#BB_1#SW-01#FULL_RES"
        assert res["data"]["science_spw_selection"]["cross_check"]["wvr_name_agrees"] is True


class TestSpectralWindowListActiveDdids:
    """Active DATA_DESC_ID tagging (has_data) and suggested SPW/channel strings."""

    def test_mstransform_reindex_false_excludes_ghost_spws_from_suggested(self, tmp_path):
        ms_dir = _make_ms_dir(tmp_path, "reindex_false_18spw.ms")
        msmd = MagicMock()
        msmd.__enter__.return_value = msmd
        msmd.nspw.return_value = 18
        msmd.chanfreqs.side_effect = lambda sid: np.linspace(
            1.0e9 + sid * 1e8, 1.1e9 + sid * 1e8, 64
        )
        msmd.chanwidths.side_effect = lambda sid: np.full(64, 1.5625e6)
        msmd.intentsforspw.return_value = ["OBSERVE_TARGET#ON_SOURCE"]

        dd_map = {sid: (sid, 0) for sid in range(18)}
        main_tb = _mock_main_table(
            14,
            lambda col, startrow=0, nrow=14: np.arange(2, 16, dtype=np.int32),
        )

        with (
            patch.object(spectral, "resolve_telescope", return_value=profile_from_name("VLA")),
            patch.object(spectral, "_read_spw_names", return_value={}),
            patch.object(
                spectral, "_read_polarization_table", return_value=({0: [5, 6, 7, 8]}, [])
            ),
            patch.object(spectral, "_read_data_description_table", return_value=(dd_map, [])),
            patch.object(spectral, "open_table", return_value=main_tb),
            patch.object(spectral, "open_msmd", return_value=msmd),
        ):
            res = spectral.run_spectral_window_list(str(ms_dir))

        spws = res["data"]["spectral_windows"]
        for rec in spws:
            expected_active = 2 <= rec["spw_id"] <= 15
            assert rec["has_data"] is expected_active

        suggested = res["data"]["suggested"]
        assert suggested["all_spw_string"] == "2~15"
        center_sids = [
            int(tok.split(":")[0]) for tok in suggested["center_channels_string"].split(",")
        ]
        wide_sids = [int(tok.split(":")[0]) for tok in suggested["wide_channels_string"].split(",")]
        assert center_sids == list(range(2, 16))
        assert wide_sids == list(range(2, 16))
        assert any("0~1,16~17" in w and "has_data=False" in w for w in res["warnings"])
        assert any("unique DATA_DESC_ID" in c for c in res["provenance"]["casa_calls"])

    def test_non_contiguous_active_spws_and_out_of_range_dd_spw_filtered(self, tmp_path):
        ms_dir = _make_ms_dir(tmp_path, "non_contig.ms")
        msmd = MagicMock()
        msmd.__enter__.return_value = msmd
        msmd.nspw.return_value = 10
        msmd.chanfreqs.side_effect = lambda sid: np.linspace(1.4e9, 1.5e9, 64)
        msmd.chanwidths.side_effect = lambda sid: np.full(64, 1.5625e6)
        msmd.intentsforspw.return_value = []

        # DDID 10 points to out-of-range SPW 99 and must not pollute all_spw_string.
        dd_map = {sid: (sid, 0) for sid in range(10)}
        dd_map[10] = (99, 0)
        active_dds = np.array([2, 3, 4, 7, 8, 9, 10], dtype=np.int32)
        main_tb = _mock_main_table(len(active_dds), lambda col, **kw: active_dds)

        with (
            patch.object(spectral, "resolve_telescope", return_value=profile_from_name("VLA")),
            patch.object(spectral, "_read_spw_names", return_value={}),
            patch.object(spectral, "_read_polarization_table", return_value=({0: [5, 8]}, [])),
            patch.object(spectral, "_read_data_description_table", return_value=(dd_map, [])),
            patch.object(spectral, "open_table", return_value=main_tb),
            patch.object(spectral, "open_msmd", return_value=msmd),
        ):
            res = spectral.run_spectral_window_list(str(ms_dir))

        assert res["data"]["suggested"]["all_spw_string"] == "2~4,7~9"
        assert [r["spw_id"] for r in res["data"]["spectral_windows"] if r["has_data"]] == [
            2,
            3,
            4,
            7,
            8,
            9,
        ]

    def test_stub_none_and_out_of_range_main_ddids_fallback_to_all_has_data_true(self, tmp_path):
        ms_dir = _make_ms_dir(tmp_path, "stub_fallback.ms")
        msmd = MagicMock()
        msmd.__enter__.return_value = msmd
        msmd.nspw.return_value = 3
        msmd.chanfreqs.side_effect = lambda sid: np.linspace(1.4e9, 1.5e9, 32)
        msmd.chanwidths.side_effect = lambda sid: np.full(32, 3.125e6)
        msmd.intentsforspw.return_value = []
        dd_map = {0: (0, 0), 1: (1, 0), 2: (2, 0)}

        # Case 1: _read_active_ddids returns None (stub MS without readable MAIN).
        with (
            patch.object(spectral, "resolve_telescope", return_value=profile_from_name("VLA")),
            patch.object(spectral, "_read_spw_names", return_value={}),
            patch.object(spectral, "_read_polarization_table", return_value=({0: [5, 8]}, [])),
            patch.object(spectral, "_read_data_description_table", return_value=(dd_map, [])),
            patch.object(spectral, "_read_active_ddids", return_value=None),
            patch.object(spectral, "open_msmd", return_value=msmd),
        ):
            res_none = spectral.run_spectral_window_list(str(ms_dir))
        assert all(r["has_data"] is True for r in res_none["data"]["spectral_windows"])
        assert res_none["data"]["suggested"]["all_spw_string"] == "0~2"

        # Case 2: MAIN has only out-of-range DDID 99 -> warns and falls back to all SPWs.
        with (
            patch.object(spectral, "resolve_telescope", return_value=profile_from_name("VLA")),
            patch.object(spectral, "_read_spw_names", return_value={}),
            patch.object(spectral, "_read_polarization_table", return_value=({0: [5, 8]}, [])),
            patch.object(spectral, "_read_data_description_table", return_value=(dd_map, [])),
            patch.object(spectral, "_read_active_ddids", return_value={99}),
            patch.object(spectral, "open_msmd", return_value=msmd),
        ):
            res_oor = spectral.run_spectral_window_list(str(ms_dir))
        assert all(r["has_data"] is True for r in res_oor["data"]["spectral_windows"])
        assert res_oor["data"]["suggested"]["all_spw_string"] == "0~2"
        assert any("did not match any valid DATA_DESCRIPTION" in w for w in res_oor["warnings"])

    def test_alma_reindex_false_intersects_all_four_suggested_science_fields(self, tmp_path):
        ms_dir = _make_ms_dir(tmp_path, "alma_reindex.ms")
        msmd = MagicMock()
        msmd.__enter__.return_value = msmd
        msmd.nspw.return_value = 3
        msmd.chanfreqs.side_effect = lambda sid: (
            np.linspace(183e9, 184e9, 4) if sid == 0 else np.linspace(230e9, 232e9, 64)
        )
        msmd.chanwidths.side_effect = lambda sid: (
            np.full(4, 2.5e8) if sid == 0 else np.full(64, 3.125e7)
        )
        msmd.intentsforspw.side_effect = lambda sid: (
            [] if sid == 0 else ["OBSERVE_TARGET#ON_SOURCE"]
        )

        # SPWs 1 and 2 are both ALMA science SPWs, but only SPW 2 has rows in MAIN.
        with (
            patch.object(spectral, "resolve_telescope", return_value=profile_from_name("ALMA")),
            patch.object(
                spectral,
                "_read_spw_names",
                return_value={
                    0: "WVR#NOMINAL",
                    1: "ALMA_RB_06#BB_1#SW-01#FULL_RES",
                    2: "ALMA_RB_06#BB_2#SW-01#FULL_RES",
                },
            ),
            patch.object(spectral, "_read_polarization_table", return_value=({0: [9, 12]}, [])),
            patch.object(
                spectral,
                "_read_data_description_table",
                return_value=({0: (0, 0), 1: (1, 0), 2: (2, 0)}, []),
            ),
            patch.object(spectral, "_read_active_ddids", return_value={2}),
            patch.object(spectral, "open_msmd", return_value=msmd),
        ):
            res = spectral.run_spectral_window_list(str(ms_dir))

        suggested = res["data"]["suggested"]
        assert suggested["all_spw_string"] == "2"
        assert suggested["restricted_to_science_spws"] == [2]
        assert suggested["science_spw_string"] == "2"
        assert suggested["center_channels_string"].startswith("2:")
        assert "," not in suggested["center_channels_string"]
        assert suggested["wide_channels_string"].startswith("2:")
        assert "," not in suggested["wide_channels_string"]
        assert [r["has_data"] for r in res["data"]["spectral_windows"]] == [False, False, True]
