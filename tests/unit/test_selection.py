"""
Unit tests for CASA-free SPW selection helpers in ms_inspect.util.selection
(and thin compatibility shim in ms_inspect.tools.radiometer_estimate).

No CASA dependency.
"""

from __future__ import annotations

import numpy as np
import pytest

from ms_inspect.tools.radiometer_estimate import parse_spw_selection as radiometer_parse_spw
from ms_inspect.util.selection import (
    format_spw_ranges,
    parse_spw_channel_masks,
    parse_spw_ids_unbounded,
    parse_spw_selection,
    spw_sel_covers,
    spw_sels_may_overlap,
    strip_spw_channel_specs,
)

# ---------------------------------------------------------------------------
# format_spw_ranges
# ---------------------------------------------------------------------------


class TestFormatSpwRanges:
    def test_empty_and_single(self):
        assert format_spw_ranges([]) == ""
        assert format_spw_ranges([0]) == "0"
        assert format_spw_ranges([7]) == "7"

    def test_contiguous_and_mixed_runs(self):
        assert format_spw_ranges([0, 1]) == "0~1"
        assert format_spw_ranges([2, 3]) == "2~3"
        assert format_spw_ranges([2, 3, 4, 5, 7]) == "2~5,7"
        assert format_spw_ranges([7, 5, 2, 3, 4, 2, 7]) == "2~5,7"
        assert format_spw_ranges([0, 2, 4, 6]) == "0,2,4,6"

    def test_accepts_numpy_integrals(self):
        ids = [np.int32(2), np.int64(3), np.int64(4), np.int32(7)]
        assert format_spw_ranges(ids) == "2~4,7"

    @pytest.mark.parametrize("bad", [[-1], [True], [False], [1.5], ["2"]])
    def test_rejects_invalid_ids(self, bad):
        with pytest.raises(ValueError):
            format_spw_ranges(bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# strip_spw_channel_specs
# ---------------------------------------------------------------------------


class TestStripSpwChannelSpecs:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("", ""),
            ("   ", ""),
            ("*", ""),
            ("*:5~58", ""),
            ("0:5~58,*", ""),
            ("0:5~58", "0"),
            ("0:5~58,1:10~20", "0~1"),
            ("2~5:5~58", "2~5"),
            ("0:5~20,0:30~40", "0"),
            ("2:5~10;20~30, 4:0~10", "2,4"),
            ("['0:5~58', '2:10~20', '3']", "0,2~3"),
            ("0;1;2", "0~2"),
            (" 2 ~ 4 : 5 ~ 58 ", "2~4"),
        ],
    )
    def test_valid_stripping(self, raw, expected):
        assert strip_spw_channel_specs(raw) == expected

    @pytest.mark.parametrize(
        "bad",
        [
            "0:5~58;1:5~58",
            "0;1:5~58",
            ":5~58",
            "0:",
            "5~2:1~5",
            "!0",
            "!0:5~58",
            "1.4~1.6GHz",
            "0,,1",
            "0,1,",
            "-1:5~10",
            "0~100000:5~58",
        ],
    )
    def test_rejects_malformed(self, bad):
        with pytest.raises(ValueError):
            strip_spw_channel_specs(bad)


# ---------------------------------------------------------------------------
# parse_spw_ids_unbounded
# ---------------------------------------------------------------------------


class TestParseSpwIdsUnbounded:
    @pytest.mark.parametrize("raw", ["", "   ", "*", " * ", "0,*", "0~3,*", "*:5~58"])
    def test_all_spws_returns_none(self, raw):
        assert parse_spw_ids_unbounded(raw, channels="strip") is None

    def test_explicit_ids_and_ranges(self):
        assert parse_spw_ids_unbounded("0") == {0}
        assert parse_spw_ids_unbounded("2~2") == {2}
        assert parse_spw_ids_unbounded("0,2~4") == {0, 2, 3, 4}
        assert parse_spw_ids_unbounded(" 0 , 2 ~ 4 ") == {0, 2, 3, 4}
        assert parse_spw_ids_unbounded("0;1;2") == {0, 1, 2}
        assert parse_spw_ids_unbounded("[0, 2]") == {0, 2}
        assert parse_spw_ids_unbounded("2:5~58,3:10~20", channels="strip") == {2, 3}
        assert parse_spw_ids_unbounded("2~4:5~10;20~30", channels="strip") == {2, 3, 4}

    def test_channels_skip_distinguishes_empty_set_from_all_none(self):
        assert parse_spw_ids_unbounded("0:5~10", channels="skip") == set()
        assert parse_spw_ids_unbounded("*:5~10", channels="skip") == set()
        assert parse_spw_ids_unbounded("0:5~10,1", channels="skip") == {1}
        assert parse_spw_ids_unbounded("0:5~10,*", channels="skip") is None
        assert parse_spw_ids_unbounded("", channels="skip") is None

    def test_channels_reject_actionable_messages(self):
        with pytest.raises(ValueError, match=r"spw='0~1'"):
            parse_spw_ids_unbounded("0:5~58,1:5~58", channels="reject")
        with pytest.raises(ValueError, match=r"pass spw='' for all SpWs") as exc_info:
            parse_spw_ids_unbounded("*:5~58", channels="reject")
        assert "e.g. spw=''" not in str(exc_info.value)
        # Multi-token with a malformed sibling must not crash or emit a bogus suggestion.
        with pytest.raises(ValueError, match="Channel selection"):
            parse_spw_ids_unbounded("0:5~58, 5~2", channels="reject")
        # Reversed prefix reports reversed range, not channel suggestion.
        with pytest.raises(ValueError, match=r"pass '2~5'"):
            parse_spw_ids_unbounded("5~2:5~10", channels="reject")

    def test_validates_all_tokens_before_wildcard(self):
        for bad in ("foo,*", "5~2,*", "!0,*", "0~999999999,*"):
            with pytest.raises(ValueError):
                parse_spw_ids_unbounded(bad, channels="strip")
        with pytest.raises(ValueError, match="Channel selection"):
            parse_spw_ids_unbounded("0:5~58,*", channels="reject")

    def test_allow_wildcard_false(self):
        for raw in ("*", "0,*", "*:5~58"):
            with pytest.raises(ValueError, match="Wildcard"):
                parse_spw_ids_unbounded(raw, channels="strip", allow_wildcard=False)
        with pytest.raises(ValueError, match="Wildcard"):
            parse_spw_ids_unbounded("*:5~58", channels="reject", allow_wildcard=False)

    @pytest.mark.parametrize(
        "bad,pattern",
        [
            (":5~58", "Missing SpW before ':'"),
            (":", "Missing SpW before ':'"),
            ("0:", "Empty channel specification"),
            ("0:5~58;1:5~58", "multiple ':'"),
            ("0::5", "multiple ':'"),
            ("0;1:5~58", "use ',' to separate SpWs"),
            ("5~2", "pass '2~5'"),
            ("-1", "Negative"),
            ("0~-1", "Negative"),
            ("!0", "Negation"),
            ("<3", "Comparison"),
            (">2", "Comparison"),
            ("1.4~1.6GHz", "Frequency"),
            ("1420MHz", "Frequency"),
            ("0,,1", "Empty token"),
            (",0", "Empty token"),
            ("0,", "Empty token"),
            (",", "Empty token"),
            (" ; ", "Empty token"),
            ("0~2~4", "Malformed SpW range"),
            ("²", "Unsupported"),
            ("١", "Unsupported"),
            ("0~100000", "exceeds|spans"),
        ],
    )
    def test_rejects_invalid_syntax(self, bad, pattern):
        with pytest.raises(ValueError, match=pattern):
            parse_spw_ids_unbounded(bad, channels="strip")


# ---------------------------------------------------------------------------
# parse_spw_selection (+ radiometer_estimate shim)
# ---------------------------------------------------------------------------


class TestParseSpwSelection:
    def test_bounded_valid_and_numpy_n_spw(self):
        assert parse_spw_selection("", 4) == [0, 1, 2, 3]
        assert parse_spw_selection("   ", 4) == [0, 1, 2, 3]
        assert parse_spw_selection("*", 4) == [0, 1, 2, 3]
        assert parse_spw_selection("0,*", 4) == [0, 1, 2, 3]
        assert parse_spw_selection("0,2~4", np.int64(6)) == [0, 2, 3, 4]
        assert parse_spw_selection("0:5~58,2", 4, channels="strip") == [0, 2]
        assert parse_spw_selection("0:5~58,2", 4, channels="skip") == [2]
        assert parse_spw_selection("0:5~58", 4, channels="skip") == []

    def test_n_spw_zero_handling(self):
        assert parse_spw_selection("", 0) == []
        assert parse_spw_selection("*", 0) == []
        for bad in ("0", "0~2", "0,*"):
            with pytest.raises(ValueError, match="n_spw=0") as exc_info:
                parse_spw_selection(bad, 0)
            assert "0~-1" not in str(exc_info.value)

    def test_strict_vs_clamped_bounds_and_oom_guard(self):
        # Partial out-of-range fails under strict_bounds=True (default).
        with pytest.raises(ValueError, match="out of range"):
            parse_spw_selection("2~5", 4)
        with pytest.raises(ValueError, match="out of range"):
            parse_spw_selection("99,*", 4)
        with pytest.raises(ValueError, match="out of range"):
            parse_spw_selection("0~999999999", 4)

        # Clamped mode stays O(n_spw) even on billion-wide ranges.
        assert parse_spw_selection("2~5", 4, strict_bounds=False) == [2, 3]
        assert parse_spw_selection("0~999999999", 4, strict_bounds=False) == [0, 1, 2, 3]
        assert parse_spw_selection("99,*", 4, strict_bounds=False) == [0, 1, 2, 3]
        with pytest.raises(ValueError, match="matched no spectral windows"):
            parse_spw_selection("10~999999999", 4, strict_bounds=False)
        with pytest.raises(ValueError, match="matched no spectral windows"):
            parse_spw_selection("0~999999999", 0, strict_bounds=False)

    def test_unbounded_n_spw_none(self):
        assert parse_spw_selection("0,2~4", None) == [0, 2, 3, 4]
        assert parse_spw_selection("0:5~10", None, channels="skip") == []
        with pytest.raises(ValueError, match="without n_spw"):
            parse_spw_selection("", None)
        with pytest.raises(ValueError, match="without n_spw"):
            parse_spw_selection("*", None)
        with pytest.raises(ValueError, match="Wildcard"):
            parse_spw_selection("*", None, allow_wildcard=False)

    @pytest.mark.parametrize("bad_n", [-1, True, False, 3.5, "4"])
    def test_invalid_n_spw_rejected(self, bad_n):
        with pytest.raises(ValueError, match="n_spw"):
            parse_spw_selection("0", bad_n)  # type: ignore[arg-type]

    def test_default_channels_rejects_colon(self):
        with pytest.raises(ValueError, match="Channel selection"):
            parse_spw_selection("0:5~58", 4)

    def test_radiometer_shim_strips_channels_and_enforces_strict_bounds(self):
        assert radiometer_parse_spw("", 4) == [0, 1, 2, 3]
        assert radiometer_parse_spw("*", 4) == [0, 1, 2, 3]
        assert radiometer_parse_spw("0,*", 4) == [0, 1, 2, 3]
        assert radiometer_parse_spw("0:5~58,2~3", 4) == [0, 2, 3]
        with pytest.raises(ValueError, match="pass '2~5'"):
            radiometer_parse_spw("5~2", 6)
        with pytest.raises(ValueError, match="out of range"):
            radiometer_parse_spw("2~5", 4)


# ---------------------------------------------------------------------------
# parse_spw_channel_masks
# ---------------------------------------------------------------------------


class TestParseSpwChannelMasks:
    def test_whole_spw_and_wildcards(self):
        nchan = {2: 64, 3: 32, 4: 16}
        for sel in ("", "   ", "*"):
            masks = parse_spw_channel_masks(sel, nchan)
            assert list(masks.keys()) == [2, 3, 4]
            assert all(m.dtype == bool and m.all() for m in masks.values())
            assert [m.shape for m in masks.values()] == [(64,), (32,), (16,)]

        masks_sub = parse_spw_channel_masks("2~3", nchan)
        assert list(masks_sub.keys()) == [2, 3]
        assert masks_sub[2].all() and masks_sub[3].all()

    def test_empty_n_chan_by_spw(self):
        assert parse_spw_channel_masks("", {}) == {}
        assert parse_spw_channel_masks("*", {}) == {}
        assert parse_spw_channel_masks("*:5~58", {}) == {}
        # Syntax errors must still fail even when n_chan_by_spw is empty.
        for bad in ("*:5~58^2", "*:58~5", "0", "0~2", ":5~58"):
            with pytest.raises(ValueError):
                parse_spw_channel_masks(bad, {})

    def test_inclusive_slices_single_channel_and_multi_segment(self):
        nchan = {np.int32(2): np.int64(64), np.int32(3): np.int64(32)}
        masks = parse_spw_channel_masks("2:5~58,3:3~28", nchan)
        assert list(masks.keys()) == [2, 3]
        assert int(masks[2].sum()) == 54
        assert masks[2][5] and masks[2][58] and not masks[2][4] and not masks[2][59]
        assert int(masks[3].sum()) == 26
        assert masks[3][3] and masks[3][28] and not masks[3][2] and not masks[3][29]

        # Single channel 0 and bare single channel
        m0 = parse_spw_channel_masks("2:0~0", nchan)
        assert int(m0[2].sum()) == 1 and bool(m0[2][0]) is True

        m32 = parse_spw_channel_masks("2:32", nchan)
        assert int(m32[2].sum()) == 1 and bool(m32[2][32]) is True

        # Multi-segment with whitespace around delimiters
        mseg = parse_spw_channel_masks(" 2 : 5 ~ 10 ; 15 ; 20 ~ 30 ", nchan)
        assert int(mseg[2].sum()) == 6 + 1 + 11
        assert mseg[2][5] and mseg[2][10] and not mseg[2][11]
        assert mseg[2][15] and not mseg[2][14] and not mseg[2][16]
        assert mseg[2][20] and mseg[2][30] and not mseg[2][31]

        # SPW range + wildcard with channel slice
        mrng = parse_spw_channel_masks("2~3:5~10", nchan)
        assert int(mrng[2].sum()) == 6 and int(mrng[3].sum()) == 6
        mwild = parse_spw_channel_masks("*:5~10", nchan)
        assert int(mwild[2].sum()) == 6 and int(mwild[3].sum()) == 6

    def test_or_merges_overlapping_tokens_without_double_counting(self):
        nchan = {2: 64, 3: 64}
        m_ov = parse_spw_channel_masks("2:5~20,2:10~30", nchan)
        assert list(m_ov.keys()) == [2]
        assert int(m_ov[2].sum()) == 26
        assert m_ov[2][5:31].all() and not m_ov[2][:5].any() and not m_ov[2][31:].any()

        # Slice + whole SPW in either order yields all True
        assert parse_spw_channel_masks("2:5~20,2", nchan)[2].all()
        assert parse_spw_channel_masks("2,2:5~20", nchan)[2].all()

        # Wildcard slice + specific slice OR-merges cleanly
        m_mix = parse_spw_channel_masks("2:5~20,*:10~30", nchan)
        assert int(m_mix[2].sum()) == 26  # 5..30
        assert int(m_mix[3].sum()) == 21  # 10..30

    def test_zero_channel_spw_and_sparse_oom_guard(self):
        m_zero = parse_spw_channel_masks("2", {2: 0})
        assert m_zero[2].shape == (0,) and m_zero[2].dtype == bool
        with pytest.raises(ValueError, match="n_chan=0") as exc_info:
            parse_spw_channel_masks("2:0~0", {2: 0})
        assert "0~-1" not in str(exc_info.value)

        # Sparse available SpWs + billion-wide range must fail fast in O(len(n_chan_by_spw)).
        with pytest.raises(ValueError, match="available SpWs: 2~3,5"):
            parse_spw_channel_masks("2~4", {2: 64, 3: 64, 5: 64})
        with pytest.raises(ValueError, match="out of range"):
            parse_spw_channel_masks("0~999999999:5~58", {2: 64, 3: 64})
        with pytest.raises(ValueError, match="unavailable SpW 1"):
            parse_spw_channel_masks("0~1000000000", {0: 64, 1_000_000_000: 64})

    def test_strict_oob_channel_errors_never_clamp(self):
        with pytest.raises(ValueError, match=r"valid inclusive 0~63"):
            parse_spw_channel_masks("2:5~64", {2: 64})
        with pytest.raises(ValueError, match=r"valid inclusive 0~63"):
            parse_spw_channel_masks("2:64", {2: 64})
        # Mixed-nchan wildcard fails explicitly naming the narrower SpW
        with pytest.raises(ValueError, match=r"SpW 0.*n_chan=16"):
            parse_spw_channel_masks("*:5~58", {0: 16, 1: 64})

    @pytest.mark.parametrize(
        "bad,pattern",
        [
            ("2:5~58^2", "step"),
            ("2:5~58;3:5~58", "multiple ':'"),
            ("2;3:5~58", "use ',' to separate SpWs"),
            (":5~58", "Missing SpW before ':'"),
            ("2:", "Empty channel specification"),
            ("2:5~10;", "Empty channel segment"),
            ("2:5~10; ", "Empty channel segment"),
            ("2:;5~10", "Empty channel segment"),
            ("2:5~10;;20~30", "Empty channel segment"),
            ("2:~10", "Invalid channel range"),
            ("2:5~", "Invalid channel range"),
            ("2:58~5", "pass '5~58'"),
            ("5~2:5~10", "pass '2~5'"),
            ("2:-1~10", "Negative"),
            ("-1:5~10", "Negative"),
            ("!2", "Negation"),
            ("2:!5", "Negation"),
            ("2:<10", "Comparison"),
            ("2:1.4~1.5GHz", "Frequency"),
            ("1.4~1.6GHz", "Frequency"),
            ("2:0~1~2", "Malformed channel range"),
            ("2,,3", "Empty token"),
            ("99:5~10", "not found"),
        ],
    )
    def test_rejects_malformed_expressions(self, bad, pattern):
        with pytest.raises(ValueError, match=pattern):
            parse_spw_channel_masks(bad, {2: 64, 3: 64})

    @pytest.mark.parametrize("bad_map", [{-1: 64}, {True: 64}, {2: -1}, {2: True}])
    def test_rejects_invalid_n_chan_by_spw(self, bad_map):
        with pytest.raises(ValueError):
            parse_spw_channel_masks("", bad_map)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# spw_sels_may_overlap & spw_sel_covers
# ---------------------------------------------------------------------------


class TestSpwSetAlgebra:
    @pytest.mark.parametrize(
        "a,b,expected",
        [
            (None, "0", True),
            ("0", None, True),
            ("", "0", True),
            ("   ", "0", True),
            ("*", "2~5", True),
            ("0,*", "9", True),
            ("0~3", "4~7", False),
            ("0~3", "3~7", True),
            ("0;1", "2;3", False),
            ("[0, 1]", "1~3", True),
            ("0:5~58", "1:5~58", False),
            ("0:5~10", "0:20~30", True),
            ("*:5~58", "0", True),
            # Unparseable syntax fails safe -> True
            ("!0", "0", True),
            ("1.4~1.6GHz", "0", True),
            ("5~2", "9", True),
            ("0:5~58;1:5~58", "9", True),
            (":5~58", "9", True),
        ],
    )
    def test_spw_sels_may_overlap(self, a, b, expected):
        assert spw_sels_may_overlap(a, b) is expected

    @pytest.mark.parametrize(
        "covering,covered,expected",
        [
            # All-SpW covering covers everything (including unparseable / channel-scoped)
            (None, "0~3", True),
            ("", "0~3", True),
            ("   ", None, True),
            ("*", "0~3", True),
            ("0,*", "2~9", True),
            ("", "!0", True),
            ("", "0:5~58", True),
            # Whole-SpW finite covering
            ("0~3", "1,2", True),
            ("0~3", "0,1,2,3", True),
            ("0,1,2,3", "0~3", True),
            (" 0 ; 1 ; 2 ", "[0, 1]", True),
            ("0~3", "0:5~58,2:10~20", True),
            ("0~3", "2~5", False),
            ("0~3", "", False),
            ("0~3", None, False),
            ("0~3", "*", False),
            ("0~3", "!0", False),
            ("0~3", "0:5~58;1:5~58", False),
            # Channel-restricted covering never claims to cover whole SpWs or different slices
            ("0:5~58", "0", False),
            ("*:5~58", "0", False),
            ("*:5~58", "", False),
            ("0:5~58,*", "0", False),
            ("0:5~58", "0:10~20", False),
            ("0:5~58", " 0:5~58 ", True),
            ("['0:5~58', '1:5~58']", "0:5~58, 1:5~58", True),
            # Unparseable covering fails safe -> False unless exact canonical equality
            ("!0", "1", False),
            ("!0", "!0", True),
            (" 1.4~1.6GHz ", "1.4~1.6GHz", True),
            ("1.4~1.6GHz", "0", False),
            ("0:5~58;1:5~58", "0", False),
            (":5~58", "0", False),
        ],
    )
    def test_spw_sel_covers(self, covering, covered, expected):
        assert spw_sel_covers(covering, covered) is expected
