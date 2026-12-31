"""
Unit tests for ms_refant scoring helpers.

No CASA required. Tests cover _geo_score, _geo_distances and _flag_score with
synthetic hand-built inputs. Nothing here reads a real ANTENNA subtable.
"""

from __future__ import annotations

import numpy as np
import pytest

from ms_inspect.tools.refant import _flag_score, _geo_score

# ---------------------------------------------------------------------------
# _geo_score tests
# ---------------------------------------------------------------------------


class TestGeoScore:
    def test_centre_antenna_scores_highest(self):
        """
        3-antenna array: antenna 1 at centre, 0 and 2 equidistant outward.
        Antenna 1 should score highest.
        """
        # Positions shape (3, n_ant): X component only varies
        positions = np.array(
            [
                [-100.0, 0.0, 100.0],  # X
                [0.0, 0.0, 0.0],  # Y
                [0.0, 0.0, 0.0],  # Z
            ]
        )
        flags = [False, False, False]
        scores = _geo_score(positions, flags)

        assert scores[1] > scores[0]
        assert scores[1] > scores[2]
        # Outer two are equidistant → equal scores
        assert scores[0] == pytest.approx(scores[2])

    def test_equidistant_antennas_equal_scores(self):
        """
        4 antennas at corners of a square: (-1,-1), (-1,+1), (+1,-1), (+1,+1).
        Component-wise median = (0, 0) — the geometric centre.
        All are equidistant (sqrt(2)) → scores should be equal.
        """
        positions = np.array(
            [
                [-1.0, -1.0, 1.0, 1.0],  # X
                [-1.0, 1.0, -1.0, 1.0],  # Y
                [0.0, 0.0, 0.0, 0.0],  # Z
            ]
        )
        flags = [False, False, False, False]
        scores = _geo_score(positions, flags)

        assert scores[0] == pytest.approx(scores[1], abs=1e-6)
        assert scores[1] == pytest.approx(scores[2], abs=1e-6)
        assert scores[2] == pytest.approx(scores[3], abs=1e-6)

    def test_flagged_antenna_scores_zero(self):
        """Antennas with FLAG_ROW=True should score 0."""
        positions = np.array(
            [
                [-500.0, 0.0, 500.0],
                [0.0, 0.0, 0.0],
                [0.0, 0.0, 0.0],
            ]
        )
        flags = [True, False, False]
        scores = _geo_score(positions, flags)

        assert scores[0] == pytest.approx(0.0)
        # Active antennas score >= 0
        assert scores[1] >= 0.0
        assert scores[2] >= 0.0

    def test_n_antennas_normalisation(self):
        """
        Maximum possible score for any antenna is n_antennas (for the antenna
        at the exact centre, distance=0). Centre antenna should return n_antennas.
        """
        # Antenna 0 at the same location as the median (the centre)
        positions = np.array(
            [
                [0.0, 0.0, 1000.0],
                [0.0, 0.0, 0.0],
                [0.0, 0.0, 0.0],
            ]
        )
        flags = [False, False, False]
        scores = _geo_score(positions, flags)
        n_ant = positions.shape[1]

        # The median of [0, 0, 1000] = 0, so antenna 0 is at the centre
        assert scores[0] == pytest.approx(float(n_ant))


# ---------------------------------------------------------------------------
# _flag_score tests
# ---------------------------------------------------------------------------


class TestFlagScore:
    def _make_summary(self, ant_data: dict[str, tuple[float, float]]) -> dict:
        """
        Build a flagdata summary dict from {name: (flagged, total)}.
        """
        return {"antenna": {name: {"flagged": f, "total": t} for name, (f, t) in ant_data.items()}}

    def test_unflagged_data_scores_highest(self):
        """Antenna with most unflagged data should score highest."""
        ant_names = ["ea01", "ea02", "ea03"]
        summary = self._make_summary(
            {
                "ea01": (0, 1000),  # 0% flagged → good = 1000
                "ea02": (500, 1000),  # 50% flagged → good = 500
                "ea03": (900, 1000),  # 90% flagged → good = 100
            }
        )
        scores = _flag_score(ant_names, summary)

        assert scores[0] > scores[1] > scores[2]

    def test_fully_flagged_scores_zero(self):
        """Antenna with all data flagged should score 0."""
        ant_names = ["ea01", "ea02"]
        summary = self._make_summary(
            {
                "ea01": (1000, 1000),  # 100% flagged
                "ea02": (0, 1000),  # 0% flagged
            }
        )
        scores = _flag_score(ant_names, summary)

        assert scores[0] == pytest.approx(0.0)
        assert scores[1] == pytest.approx(float(len(ant_names)))

    def test_missing_antenna_in_summary_scores_zero(self):
        """An antenna absent from the flagdata summary should score 0."""
        ant_names = ["ea01", "ea02", "ea03"]
        summary = self._make_summary(
            {
                "ea01": (0, 1000),
                # ea02 and ea03 missing
            }
        )
        scores = _flag_score(ant_names, summary)

        assert scores[1] == pytest.approx(0.0)
        assert scores[2] == pytest.approx(0.0)
        assert scores[0] > 0.0

    def test_empty_summary_returns_zeros(self):
        """An empty flagdata summary should return all zeros."""
        ant_names = ["ea01", "ea02"]
        scores = _flag_score(ant_names, {})
        assert np.all(scores == 0.0)


# ---------------------------------------------------------------------------
# Combined ranking tests
# ---------------------------------------------------------------------------


class TestCombinedRanking:
    """Verify that combined score = geo + flag ranks correctly."""

    def test_agreement_ranks_correctly(self):
        """
        When geometry and flagging agree on the best antenna, it should
        rank first in the combined score.
        """
        # Positions: X = [1000, 500, 0] → median = 500 → ant1 (X=500) is centre
        # Antenna 0: worst geo (far), heavily flagged
        # Antenna 1: best geo (centre), minimal flags  ← should win
        # Antenna 2: mid geo, mid flags
        positions = np.array(
            [
                [1000.0, 500.0, 0.0],
                [0.0, 0.0, 0.0],
                [0.0, 0.0, 0.0],
            ]
        )
        geo = _geo_score(positions, [False, False, False])

        ant_names = ["ea01", "ea02", "ea03"]
        summary = {
            "antenna": {
                "ea01": {"flagged": 900, "total": 1000},
                "ea02": {"flagged": 10, "total": 1000},
                "ea03": {"flagged": 500, "total": 1000},
            }
        }
        flag = _flag_score(ant_names, summary)
        combined = geo + flag

        best_idx = int(np.argmax(combined))
        assert ant_names[best_idx] == "ea02"

    def test_disagreement_flagging_overrides_geometry(self):
        """
        Central antenna (best geo) is >90% flagged.
        A more distant antenna with clean data should win.
        """
        # Antenna 0: at centre (geo=n=3), but 95% flagged → flag=0.1*3=0.3
        # Antenna 1: far from centre (geo≈0), but 0% flagged → flag=3
        # Combined: ant1 wins
        positions = np.array(
            [
                [0.0, 1000.0],
                [0.0, 0.0],
                [0.0, 0.0],
            ]
        )
        geo = _geo_score(positions, [False, False])

        ant_names = ["ea01", "ea02"]
        summary = {
            "antenna": {
                "ea01": {"flagged": 950, "total": 1000},  # 95% flagged
                "ea02": {"flagged": 0, "total": 1000},  # 0% flagged
            }
        }
        flag = _flag_score(ant_names, summary)
        combined = geo + flag

        best_idx = int(np.argmax(combined))
        assert ant_names[best_idx] == "ea02"


# ---------------------------------------------------------------------------
# _geo_distances — the inputs behind geo_score
# ---------------------------------------------------------------------------


class TestGeoDistances:
    """Arithmetic of the geometry term on hand-built ECEF positions.

    Scope, stated precisely because it is narrow. These tests show one thing:
    that (1 - d/d_max) * n_ant compresses when d_max is much larger than the
    spread among the antennas being compared, and that d itself does not. The
    positions are a constructed shape, not a real array configuration.

    They do NOT show anything about the combined ranking. flag_score is not
    exercised here, so the relative influence of the geometry and flagging
    terms — which are summed with equal weight — is untested here and
    unmeasured on any real dataset.
    """

    @staticmethod
    def _extended_config():
        """Ten antennas spread over 1 km, plus one outlier at 30 km.

        A constructed shape chosen so the normalising antenna is far outside
        the spread of the antennas being compared. It is not a model of any
        real array configuration.
        """
        core_x = np.linspace(-500.0, 500.0, 10)
        x = np.concatenate([core_x, [30000.0]])
        zeros = np.zeros_like(x)
        return np.array([x, zeros, zeros])

    def test_geo_score_saturates_across_the_core(self):
        positions = self._extended_config()
        flags = [False] * positions.shape[1]

        scores = _geo_score(positions, flags)
        n_ant = positions.shape[1]

        core_scores = scores[:10] / n_ant  # normalise out the n_ant factor
        # Every core antenna lands above 0.94 of the maximum possible score:
        # geo_score cannot separate them.
        assert core_scores.min() > 0.94
        assert core_scores.max() - core_scores.min() < 0.06

    def test_distance_still_separates_what_geo_score_cannot(self):
        from ms_inspect.tools.refant import _geo_distances

        positions = self._extended_config()
        flags = [False] * positions.shape[1]

        scores = _geo_score(positions, flags)
        distances, max_dist = _geo_distances(positions, flags)

        # The two extreme core antennas are ~1 km apart in distance-from-centre
        # terms while their geo_scores differ by a few percent of full scale.
        spread_m = distances[:10].max() - distances[:10].min()
        assert spread_m > 400.0

        n_ant = positions.shape[1]
        score_spread_frac = (scores[:10].max() - scores[:10].min()) / n_ant
        assert score_spread_frac < 0.06

        # And max_distance_m makes the cause of the saturation visible.
        assert max_dist == pytest.approx(distances[10])
        assert max_dist > 25000.0

    def test_all_flagged_returns_zeros(self):
        from ms_inspect.tools.refant import _geo_distances

        positions = self._extended_config()
        distances, max_dist = _geo_distances(positions, [True] * positions.shape[1])

        assert max_dist == 0.0
        assert np.all(distances == 0.0)

    def test_distances_are_reported_for_flagged_antennas_too(self):
        from ms_inspect.tools.refant import _geo_distances

        positions = self._extended_config()
        flags = [False] * 10 + [True]  # the far outlier is flagged
        distances, max_dist = _geo_distances(positions, flags)

        # max_dist normalises over unflagged antennas only ...
        assert max_dist < 1000.0
        # ... but the flagged antenna's own distance is still measured.
        assert distances[10] > 25000.0


def test_failed_flag_summary_gives_null_flag_score(real_ms_raw, monkeypatch):
    """A failed flag summary is not a 100%-flagged antenna (flag_score 0.0)."""
    import sys
    import types

    from ms_inspect.tools import refant

    def boom(**kwargs):
        raise RuntimeError("table lock timeout")

    monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(flagdata=boom))
    data = refant.run(real_ms_raw)["data"]
    assert data["use_flagging"] is False
    assert data["ranked"] and all(r["flag_score"] is None for r in data["ranked"])


# ---------------------------------------------------------------------------
# CASA-free tests for refant.run() edge cases and scoring combinations
# ---------------------------------------------------------------------------


def _make_fake_ms(tmp_path) -> str:
    ms_dir = tmp_path / "synth.ms"
    ms_dir.mkdir(exist_ok=True)
    (ms_dir / "table.info").write_text("Type = Measurement Set\n")
    return str(ms_dir)


def _mock_antenna_table(ant_names: list[str], positions: np.ndarray, flag_row: list[bool]):
    from unittest.mock import MagicMock

    tb = MagicMock()
    tb.__enter__.return_value = tb

    def getcol(name):
        if name == "NAME":
            return list(ant_names)
        if name == "POSITION":
            return positions
        if name == "FLAG_ROW":
            return list(flag_row)
        raise KeyError(name)

    tb.getcol.side_effect = getcol
    return tb


class TestRefantGuardsAndCombinations:
    def test_empty_ant_names_flag_and_geo_helpers_no_error(self):
        from ms_inspect.tools.refant import _geo_distances

        scores = _flag_score([], {"antenna": {"ea01": {"flagged": 0, "total": 100}}})
        assert scores.shape == (0,)

        dists_1d, max_d_1d = _geo_distances(np.empty(0), [])
        assert dists_1d.shape == (0,) and max_d_1d == 0.0
        geo_1d = _geo_score(np.empty(0), [])
        assert geo_1d.shape == (0,)

        dists_2d, max_d_2d = _geo_distances(np.empty((3, 0)), [])
        assert dists_2d.shape == (0,) and max_d_2d == 0.0

    def test_flag_score_ignores_non_finite_entries(self):
        ant_names = ["ea01", "ea02", "ea03"]
        summary = {
            "antenna": {
                "ea01": {"flagged": float("nan"), "total": 1000},
                "ea02": {"flagged": 0, "total": 1000},
                "ea03": {"flagged": 500, "total": float("inf")},
            }
        }
        scores = _flag_score(ant_names, summary)
        assert np.all(np.isfinite(scores))
        assert scores[0] == pytest.approx(0.0)
        assert scores[1] == pytest.approx(3.0)
        assert scores[2] == pytest.approx(0.0)

    @pytest.mark.parametrize(
        "bad_summary",
        [
            {},
            None,
            {"total": 100, "flagged": 0},
            {"antenna": {}},
            {"antenna": {"other_ant": {"flagged": 0, "total": 1000}}},
            {"antenna": {"ea01": {"flagged": 0, "total": 0}}},
            {"antenna": {"ea01": {"flagged": 0, "total": None}}},
            {"antenna": {"ea01": {"flagged": 0, "total": float("nan")}}},
            {"antenna": {"ea01": {"flagged": 0, "total": True}}},
        ],
    )
    def test_degenerate_flag_summary_sets_null_flag_score(self, tmp_path, monkeypatch, bad_summary):
        import sys
        import types
        from unittest.mock import patch

        from ms_inspect.tools import refant

        ms_str = _make_fake_ms(tmp_path)
        ant_names = ["ea01", "ea02", "ea03"]
        positions = np.array([[-100.0, 0.0, 100.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]])
        tb = _mock_antenna_table(ant_names, positions, [False, False, False])

        monkeypatch.setitem(
            sys.modules,
            "casatasks",
            types.SimpleNamespace(flagdata=lambda **kw: bad_summary),
        )
        with patch.object(refant, "open_table", return_value=tb):
            res = refant.run(ms_str)

        data = res["data"]
        assert data["use_flagging"] is False
        assert data["use_geometry"] is True
        assert data["refant"]["value"] == "ea02"
        assert data["refant"]["flag"] == "INFERRED"
        assert all(r["flag_score"] is None for r in data["ranked"])
        assert all(r["geo_score"] is not None for r in data["ranked"])
        assert any("no per-antenna statistics" in w for w in res["warnings"])

    def test_truly_100pct_flagged_summary_keeps_zero_flag_score(self, tmp_path, monkeypatch):
        import sys
        import types
        from unittest.mock import patch

        from ms_inspect.tools import refant

        ms_str = _make_fake_ms(tmp_path)
        ant_names = ["ea01", "ea02"]
        positions = np.array([[0.0, 100.0], [0.0, 0.0], [0.0, 0.0]])
        tb = _mock_antenna_table(ant_names, positions, [False, False])
        summary = {
            "antenna": {
                "ea01": {"flagged": 1000, "total": 1000},
                "ea02": {"flagged": 1000, "total": 1000},
            }
        }

        monkeypatch.setitem(
            sys.modules, "casatasks", types.SimpleNamespace(flagdata=lambda **kw: summary)
        )
        with patch.object(refant, "open_table", return_value=tb):
            res = refant.run(ms_str)

        data = res["data"]
        assert data["use_flagging"] is True
        assert data["refant"]["flag"] == "COMPLETE"
        assert all(r["flag_score"] == 0.0 for r in data["ranked"])

    def test_use_geometry_false_use_flagging_true(self, tmp_path, monkeypatch):
        import sys
        import types
        from unittest.mock import patch

        from ms_inspect.tools import refant

        ms_str = _make_fake_ms(tmp_path)
        ant_names = ["ea01", "ea02", "ea03"]
        positions = np.array([[-100.0, 0.0, 100.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]])
        tb = _mock_antenna_table(ant_names, positions, [False, False, False])
        summary = {
            "antenna": {
                "ea01": {"flagged": 900, "total": 1000},
                "ea02": {"flagged": 500, "total": 1000},
                "ea03": {"flagged": 0, "total": 1000},
            }
        }

        monkeypatch.setitem(
            sys.modules, "casatasks", types.SimpleNamespace(flagdata=lambda **kw: summary)
        )
        with patch.object(refant, "open_table", return_value=tb):
            res = refant.run(ms_str, use_geometry=False, use_flagging=True)

        data = res["data"]
        assert data["use_geometry"] is False
        assert data["use_flagging"] is True
        assert data["max_distance_m"] is None
        assert data["refant"]["value"] == "ea03"
        assert data["refant"]["flag"] == "INFERRED"
        assert all(r["geo_score"] is None for r in data["ranked"])
        assert all(r["distance_from_centre_m"] is None for r in data["ranked"])
        assert all(r["flag_score"] is not None for r in data["ranked"])
        assert [r["rank"] for r in data["ranked"]] == [1, 2, 3]

    def test_both_heuristics_disabled_returns_unavailable(self, tmp_path):
        from unittest.mock import patch

        from ms_inspect.tools import refant

        ms_str = _make_fake_ms(tmp_path)
        ant_names = ["ea01", "ea02", "ea03"]
        positions = np.array([[-100.0, 0.0, 100.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]])
        tb = _mock_antenna_table(ant_names, positions, [True, False, False])

        with patch.object(refant, "open_table", return_value=tb):
            res = refant.run(ms_str, use_geometry=False, use_flagging=False)

        data = res["data"]
        assert res["completeness_summary"] == "UNAVAILABLE"
        assert data["refant"]["value"] is None
        assert data["refant"]["flag"] == "UNAVAILABLE"
        assert data["refant_list"]["value"] == []
        assert data["refant_list"]["flag"] == "UNAVAILABLE"
        assert data["max_distance_m"] is None
        assert [r["antenna"] for r in data["ranked"]] == ant_names
        assert all(r["geo_score"] is None for r in data["ranked"])
        assert all(r["flag_score"] is None for r in data["ranked"])
        assert all(r["combined_score"] is None for r in data["ranked"])
        assert all(r["distance_from_centre_m"] is None for r in data["ranked"])
        assert all(r["rank"] is None for r in data["ranked"])
        assert any("unscored" in w for w in res["warnings"])

    def test_use_geometry_false_and_failed_flagdata_no_geometry_fallback_claim(
        self, tmp_path, monkeypatch
    ):
        import sys
        import types
        from unittest.mock import patch

        from ms_inspect.tools import refant

        ms_str = _make_fake_ms(tmp_path)
        ant_names = ["ea01", "ea02"]
        positions = np.array([[0.0, 100.0], [0.0, 0.0], [0.0, 0.0]])
        tb = _mock_antenna_table(ant_names, positions, [False, False])

        def boom(**kwargs):
            raise RuntimeError("lock timeout")

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(flagdata=boom))
        with patch.object(refant, "open_table", return_value=tb):
            res = refant.run(ms_str, use_geometry=False, use_flagging=True)

        assert res["completeness_summary"] == "UNAVAILABLE"
        assert res["data"]["refant"]["value"] is None
        assert res["data"]["refant_list"]["value"] == []
        assert any("No scoring heuristic remains available" in w for w in res["warnings"])
        assert not any("geometry-only" in w.lower() for w in res["warnings"])

    @pytest.mark.parametrize("positions", [np.empty(0), np.empty((3, 0))])
    def test_empty_antenna_table_returns_unavailable(self, tmp_path, monkeypatch, positions):
        import sys
        import types
        from unittest.mock import patch

        from ms_inspect.tools import refant

        ms_str = _make_fake_ms(tmp_path)
        tb = _mock_antenna_table([], positions, [])
        called = []

        def fail_if_called(**kwargs):
            called.append(kwargs)
            return {}

        monkeypatch.setitem(
            sys.modules, "casatasks", types.SimpleNamespace(flagdata=fail_if_called)
        )
        with patch.object(refant, "open_table", return_value=tb):
            res = refant.run(ms_str, use_geometry=True, use_flagging=True)

        assert called == []
        data = res["data"]
        assert res["completeness_summary"] == "UNAVAILABLE"
        assert data["n_antennas"] == 0
        assert data["refant"]["value"] is None
        assert data["refant"]["flag"] == "UNAVAILABLE"
        assert data["refant_list"]["value"] == []
        assert data["ranked"] == []
        assert data["max_distance_m"] is None


class TestRefantSpwSupport:
    def test_spw_forwarded_to_flagdata_and_recorded(self, tmp_path, monkeypatch):
        import sys
        import types
        from unittest.mock import patch

        from ms_inspect.tools import refant

        ms_str = _make_fake_ms(tmp_path)
        ant_names = ["ea01", "ea02"]
        positions = np.array([[0.0, 100.0], [0.0, 0.0], [0.0, 0.0]])
        captured_kwargs: list[dict] = []

        def fake_flagdata(**kwargs):
            captured_kwargs.append(kwargs)
            return {
                "antenna": {
                    "ea01": {"flagged": 900, "total": 1000},
                    "ea02": {"flagged": 0, "total": 1000},
                }
            }

        monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(flagdata=fake_flagdata))
        with patch.object(
            refant,
            "open_table",
            side_effect=lambda *a, **kw: _mock_antenna_table(ant_names, positions, [False, False]),
        ):
            res_default = refant.run(ms_str)
            res_spw = refant.run(ms_str, field="3C286", spw=" 2~9:5~58 ")

        assert "spw" not in captured_kwargs[0]
        assert res_default["data"]["spw"] == ""

        assert captured_kwargs[1]["field"] == "3C286"
        assert captured_kwargs[1]["spw"] == "2~9:5~58"
        assert res_spw["data"]["spw"] == "2~9:5~58"
        assert any("spw='2~9:5~58'" in c for c in res_spw["provenance"]["casa_calls"])

    def test_empty_summary_warning_names_spw_and_server_forwards_spw(self, tmp_path, monkeypatch):
        import asyncio
        import inspect
        import sys
        import types
        from unittest.mock import patch

        from ms_inspect import server as inspect_srv
        from ms_inspect.tools import refant

        ms_str = _make_fake_ms(tmp_path)
        ant_names = ["ea01", "ea02"]
        positions = np.array([[0.0, 100.0], [0.0, 0.0], [0.0, 0.0]])
        tb = _mock_antenna_table(ant_names, positions, [False, False])

        monkeypatch.setitem(
            sys.modules, "casatasks", types.SimpleNamespace(flagdata=lambda **kw: {})
        )
        with patch.object(refant, "open_table", return_value=tb):
            res = refant.run(ms_str, spw="2~9")
        assert any("spw='2~9'" in w for w in res["warnings"])

        captured: list[tuple[object, tuple, dict]] = []

        async def fake_run_tool(tool_fn, *args, **kwargs):
            captured.append((tool_fn, args, kwargs))
            return {"status": "ok"}

        with patch.object(inspect_srv, "_run_tool", side_effect=fake_run_tool):
            asyncio.run(
                inspect_srv.ms_refant(
                    inspect_srv.RefAntInput(ms_path="/data/test.ms", field="3C286", spw="2~9")
                )
            )
        sig = inspect.signature(refant.run)
        fn, args, kwargs = captured[0]
        assert fn is refant.run
        bound = sig.bind(*args, **kwargs)
        assert bound.arguments["spw"] == "2~9"
