"""
Unit tests for the SpW-coverage guardrail (ms_inspect.util.spw_coverage).

The pure set-math (`evaluate_coverage`) is tested directly. The msmd wrapper
(`check_spw_coverage`) is driven by a fake msmetadata object so the intent
inference, the STOP-and-ask raise, and the graceful msmd-failure degrade are all
covered without CASA.

The modelled trap is the AB1345 / G55.7+3.4 case: 3C286 recorded under two field
IDs with disjoint SpWs (0,1 vs 2-9), where the target lives only in 2-9.
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from ms_inspect.exceptions import ComputationError
from ms_inspect.util import spw_coverage
from ms_inspect.util.spw_coverage import check_spw_coverage, evaluate_coverage

# ---------------------------------------------------------------------------
# Pure set math
# ---------------------------------------------------------------------------


class TestEvaluateCoverage:
    def test_disjoint_warns_uncovered(self):
        warns = evaluate_coverage({0, 1}, {2, 3, 4, 5}, None, "0", "[3]")
        assert len(warns) == 1
        assert "coverage gap" in warns[0]
        assert "[2, 3, 4, 5]" in warns[0]  # uncovered SpWs surfaced

    def test_full_coverage_silent(self):
        assert evaluate_coverage({2, 3, 4, 5}, {2, 3, 4, 5}, None, "1", "[3]") == []

    def test_partial_coverage_warns(self):
        warns = evaluate_coverage({2, 3}, {2, 3, 4, 5}, None, "1", "[3]")
        assert len(warns) == 1
        assert "[4, 5]" in warns[0]

    def test_selection_drops_all_spws(self):
        warns = evaluate_coverage({0, 1}, {0, 1}, {5}, "0", "[3]")
        assert len(warns) == 1
        assert "no SpWs to solve" in warns[0]

    def test_explicit_subset_selection_is_silent_when_solve_covers_it(self):
        # Deliberate partial-SpW calibration (e.g. excluding spectral-line or setup
        # SpWs under do_split=False) must NOT trigger false-alarm widen warnings.
        assert evaluate_coverage({2, 3, 4, 5}, {2, 3, 4, 5}, {2, 3}, "1", "[3]") == []

    def test_explicit_selection_warns_only_for_in_selection_gap(self):
        # Solve carries {2, 3}, target carries {2, 3, 4, 5}, caller chose {2, 3, 4}:
        # gap is [4] only (SpW 5 was deliberately excluded) and printed set math matches.
        warns = evaluate_coverage({2, 3}, {2, 3, 4, 5}, {2, 3, 4}, "1", "[3]")
        assert len(warns) == 1
        assert "coverage gap" in warns[0]
        assert "need SpWs [2, 3, 4]" in warns[0]
        assert "SpWs [4] are uncovered" in warns[0]

    def test_explicit_selection_disjoint_from_target_warns(self):
        # Solve carries {0, 1}, target carries {2, 3}, selection {0, 1} has zero overlap.
        warns = evaluate_coverage({0, 1}, {2, 3}, {0, 1}, "0", "[3]")
        assert len(warns) == 1
        assert "no overlap with target/transfer" in warns[0]


# ---------------------------------------------------------------------------
# msmd wrapper — fake msmetadata
# ---------------------------------------------------------------------------


class FakeMsmd:
    """Minimal stand-in for casatools.msmetadata."""

    def __init__(self, fields):
        # fields: list of (name, intents, spws) indexed by field id
        self._fields = fields

    def nfields(self):
        return len(self._fields)

    def fieldnames(self):
        return [f[0] for f in self._fields]

    def fieldsforname(self, name):
        return [i for i, f in enumerate(self._fields) if f[0] == name]

    def intentsforfield(self, fid):
        return list(self._fields[fid][1])

    def spwsforfield(self, fid):
        return list(self._fields[fid][2])


def _patch_msmd(monkeypatch, fields):
    @contextmanager
    def fake_open(_ms_path):
        yield FakeMsmd(fields)

    monkeypatch.setattr(spw_coverage, "open_msmd", fake_open)


# 3C286 split across two field IDs with disjoint SpWs; phase cal + target in 2-9.
_AB1345_LIKE = [
    ("3C286", ["CALIBRATE_BANDPASS#ON_SOURCE"], [0, 1]),  # 0 — wrong solve field
    ("J1331+3030", ["CALIBRATE_BANDPASS#ON_SOURCE"], [2, 3, 4, 5]),  # 1 — correct ref
    ("J1925+2106", ["CALIBRATE_PHASE#ON_SOURCE"], [2, 3, 4, 5]),  # 2 — transfer
    ("G55.7+3.4", ["OBSERVE_TARGET#ON_SOURCE"], [2, 3, 4, 5]),  # 3 — science target
]


class TestCheckSpwCoverage:
    def test_disjoint_solve_field_warns(self, monkeypatch):
        _patch_msmd(monkeypatch, _AB1345_LIKE)
        warns = check_spw_coverage("/fake.ms", "3C286", "", "")
        assert any("coverage gap" in w for w in warns)
        assert any("[2, 3, 4, 5]" in w for w in warns)

    def test_correct_solve_field_silent(self, monkeypatch):
        _patch_msmd(monkeypatch, _AB1345_LIKE)
        # Solve on field 1 (J1331+3030, SpWs 2-9) — covers target/transfer fully.
        assert check_spw_coverage("/fake.ms", "J1331+3030", "", "") == []

    def test_uninferable_target_raises(self, monkeypatch):
        # No OBSERVE_TARGET / CALIBRATE_PHASE anywhere → STOP and ask.
        only_bp = [
            ("3C286", ["CALIBRATE_BANDPASS#ON_SOURCE"], [0, 1]),
            ("3C147", ["CALIBRATE_FLUX#ON_SOURCE"], [2, 3]),
        ]
        _patch_msmd(monkeypatch, only_bp)
        with pytest.raises(ComputationError, match="Cannot infer"):
            check_spw_coverage("/fake.ms", "3C286", "", "")

    def test_explicit_target_fields_bypasses_inference(self, monkeypatch):
        only_bp = [
            ("3C286", ["CALIBRATE_BANDPASS#ON_SOURCE"], [0, 1]),
            ("3C147", ["CALIBRATE_FLUX#ON_SOURCE"], [2, 3]),
        ]
        _patch_msmd(monkeypatch, only_bp)
        # Explicit target on disjoint SpWs → coverage gap, no raise.
        warns = check_spw_coverage("/fake.ms", "3C286", "", "3C147")
        assert any("coverage gap" in w for w in warns)

    def test_msmd_unavailable_degrades(self, monkeypatch):
        @contextmanager
        def boom(_ms_path):
            raise RuntimeError("no CASA")
            yield  # pragma: no cover

        monkeypatch.setattr(spw_coverage, "open_msmd", boom)
        assert check_spw_coverage("/fake.ms", "3C286", "", "") == []


class TestFullyFlaggedTargetSpws:
    def test_flag_probe_failure_keeps_the_warning(self, monkeypatch):
        _patch_msmd(monkeypatch, _AB1345_LIKE)

        def boom(*_a, **_k):
            raise RuntimeError("FLAG unreadable")

        monkeypatch.setattr(spw_coverage, "_fully_flagged_spws", boom)
        warns = check_spw_coverage("/fake.ms", "3C286", "", "")
        assert any("coverage gap" in w for w in warns)

    def test_spws_flagged_on_purpose_are_not_a_gap(self, monkeypatch):
        monkeypatch.setattr(spw_coverage, "_fully_flagged_spws", lambda *_a: {4, 5})
        # Solve field covers 2,3; 4,5 are fully flagged on the targets.
        fields = list(_AB1345_LIKE)
        fields[0] = ("3C286", ["CALIBRATE_BANDPASS#ON_SOURCE"], [2, 3])
        _patch_msmd(monkeypatch, fields)
        warns = check_spw_coverage("/fake.ms", "3C286", "", "")
        assert not any("coverage gap" in w for w in warns)
        assert any("[4, 5] are fully flagged" in w for w in warns)

    def test_real_ms_fully_flagged_spw_detected(self, real_ms_raw_copy):
        # Fixture: 3C147 (field 0) in SpWs 0 and 1; J1331+3030 (field 1) in SpW 0 only.
        from casatools import table

        before = check_spw_coverage(real_ms_raw_copy, "J1331+3030", "", "3C147")
        assert any("coverage gap" in w for w in before)

        tb = table()
        tb.open(real_ms_raw_copy, nomodify=False)
        sel = (tb.getcol("FIELD_ID") == 0) & (tb.getcol("DATA_DESC_ID") == 1)
        flag = tb.getcol("FLAG")
        flag[:, :, sel] = True
        tb.putcol("FLAG", flag)
        tb.close()
        assert sel.any()

        assert spw_coverage._fully_flagged_spws(real_ms_raw_copy, {0}, {0, 1}) == {1}
        after = check_spw_coverage(real_ms_raw_copy, "J1331+3030", "", "3C147")
        assert not any("coverage gap" in w for w in after)
        assert any("[1] are fully flagged" in w for w in after)


class TestSpwSelectionAndCrossHands:
    @pytest.mark.parametrize("bad_spw", ["!0", "!2", "1.4~1.6GHz", "5~2", "2:5~58;3:5~58", ":5~58"])
    def test_unparseable_spw_warns_early_instead_of_treating_as_all(self, monkeypatch, bad_spw):
        # Even when solve == target, unparseable spw must warn rather than silently returning [].
        _patch_msmd(monkeypatch, _AB1345_LIKE)
        warns = check_spw_coverage("/fake.ms", "J1331+3030", bad_spw, "")
        assert len(warns) == 1
        assert "Could not parse spw=" in warns[0]
        assert "[2, 3, 4, 5]" in warns[0]

    def test_resolve_field_ids_ranges_wildcards_and_numpy_names(self, monkeypatch):
        import numpy as np

        class _NpMsmd(FakeMsmd):
            def fieldnames(self):
                return np.array([f[0] for f in self._fields])

        @contextmanager
        def fake_open(_ms_path):
            yield _NpMsmd(_AB1345_LIKE)

        monkeypatch.setattr(spw_coverage, "open_msmd", fake_open)
        # Field range '0~1' includes J1331+3030 (SpWs 2..5) so target is covered.
        assert check_spw_coverage("/fake.ms", "0~1", "", "") == []
        # Wildcard 'J1331*' resolves J1331+3030 (SpWs 2..5).
        assert check_spw_coverage("/fake.ms", "J1331*", "", "") == []
        # Explicit subset selection on do_split=False (SpWs 2~3 of 2..5) is silent.
        assert check_spw_coverage("/fake.ms", "J1331+3030", "2~3", "") == []
        # Explicit subset with channel syntax strips cleanly and stays silent.
        assert check_spw_coverage("/fake.ms", "J1331+3030", "2:5~58,3:5~58", "") == []

    def test_flag_probe_scoped_to_in_selection_uncovered_only(self, monkeypatch):
        _patch_msmd(monkeypatch, _AB1345_LIKE)
        probed: list[set[int]] = []

        def fake_probe(_ms, _fids, spws):
            probed.append(set(spws))
            return set()

        monkeypatch.setattr(spw_coverage, "_fully_flagged_spws", fake_probe)
        # Solve J1331+3030 covers 2..5; explicit spw='2~3' leaves nothing uncovered.
        assert check_spw_coverage("/fake.ms", "J1331+3030", "2~3", "") == []
        assert probed == [set()]

    def test_require_cross_hands_mixed_2corr_4corr_ms(self, monkeypatch):
        # SPW 0 is 2-corr setup, SPWs 2,3 are 4-corr science.
        mixed_fields = [
            ("3C286", ["CALIBRATE_POL_ANGLE#ON_SOURCE"], [2, 3]),  # 4-corr only
            ("TARGET", ["OBSERVE_TARGET#ON_SOURCE"], [0, 2, 3]),  # 2-corr + 4-corr
        ]
        _patch_msmd(monkeypatch, mixed_fields)
        monkeypatch.setattr(spw_coverage, "_full_stokes_spws", lambda _ms: {2, 3})

        # Without require_cross_hands, SPW 0 looks uncovered.
        assert any("coverage gap" in w for w in check_spw_coverage("/fake.ms", "3C286", "", ""))
        # With require_cross_hands=True, 2-corr SPW 0 is excluded -> clean!
        assert check_spw_coverage("/fake.ms", "3C286", "", "", require_cross_hands=True) == []
        # Selecting 2-corr SPW 0 explicitly leaves no full-Stokes SpWs to solve -> warns!
        warns_2corr = check_spw_coverage("/fake.ms", "3C286", "0", "", require_cross_hands=True)
        assert any("no SpWs to solve" in w for w in warns_2corr)

        # Target carrying ONLY 2-corr SPW 0 warns explicitly about missing full-Stokes.
        only_2corr_target = [
            ("3C286", ["CALIBRATE_POL_ANGLE#ON_SOURCE"], [2, 3]),
            ("TARGET", ["OBSERVE_TARGET#ON_SOURCE"], [0]),
        ]
        _patch_msmd(monkeypatch, only_2corr_target)
        warns_t = check_spw_coverage("/fake.ms", "3C286", "", "", require_cross_hands=True)
        assert any("no full-Stokes" in w for w in warns_t)

    def test_require_cross_hands_2corr_only_ms_warns_and_keeps_coverage_gap(self, monkeypatch):
        # 2-corr-only MS (full_pol_spws == set()): emits no-full-Stokes warning AND
        # preserves the unfiltered coverage gap check (keeps 2-corr fixture tests green).
        _patch_msmd(monkeypatch, _AB1345_LIKE)
        monkeypatch.setattr(spw_coverage, "_full_stokes_spws", lambda _ms: set())

        warns_gap = check_spw_coverage("/fake.ms", "3C286", "", "", require_cross_hands=True)
        assert any("full-Stokes" in w for w in warns_gap)
        assert any("coverage gap" in w for w in warns_gap)

        # Unparseable spw early-return preserves the missing-cross-hands warning too.
        warns_bad = check_spw_coverage("/fake.ms", "J1331+3030", "!0", "", require_cross_hands=True)
        assert any("full-Stokes" in w for w in warns_bad)
        assert any("Could not parse spw=" in w for w in warns_bad)

    def test_require_cross_hands_on_real_2corr_ms(self, real_ms_raw):
        # real_ms_raw is 2-corr ('RR LL'): warns missing cross-hands AND surfaces SpW gap.
        warns = check_spw_coverage(real_ms_raw, "J1331+3030", "", "3C147", require_cross_hands=True)
        assert any("full-Stokes" in w for w in warns)
        assert any("coverage gap" in w for w in warns)

    def test_require_cross_hands_degrades_when_tables_unreadable(self, monkeypatch):
        _patch_msmd(monkeypatch, _AB1345_LIKE)
        monkeypatch.setattr(spw_coverage, "_full_stokes_spws", lambda _ms: None)
        assert check_spw_coverage("/fake.ms", "J1331+3030", "", "", require_cross_hands=True) == []

    def test_full_stokes_spws_helper_circular_linear_and_error(self, monkeypatch):
        class _FakeDdTb:
            def getcol(self, col):
                assert col == "SPECTRAL_WINDOW_ID"
                return [0, 1, 2, 3]

        @contextmanager
        def fake_open_table(_path):
            yield _FakeDdTb()

        monkeypatch.setattr(spw_coverage, "open_table", fake_open_table)
        monkeypatch.setattr(
            spw_coverage,
            "corr_codes_by_ddid",
            lambda _ms: [
                [5, 8],  # SPW 0: 2-corr RR, LL
                [5, 6, 7, 8],  # SPW 1: 4-corr circular
                [9, 10, 11, 12],  # SPW 2: 4-corr linear
                [9, 12],  # SPW 3: 2-corr XX, YY
            ],
        )
        assert spw_coverage._full_stokes_spws("/fake.ms") == {1, 2}

        @contextmanager
        def boom(_path):
            raise RuntimeError("no table")
            yield  # pragma: no cover

        monkeypatch.setattr(spw_coverage, "open_table", boom)
        assert spw_coverage._full_stokes_spws("/fake.ms") is None
