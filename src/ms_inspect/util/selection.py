"""
util/selection.py — field, spectral-window, and correlation selection shared by tools.

Field and SpW selection helpers are CASA-free. parallel_corr_by_ddid and
corr_codes_by_ddid open two subtables.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable
from numbers import Integral
from typing import TYPE_CHECKING, Literal

from ms_inspect.util.formatting import normalize_spw_sel

if TYPE_CHECKING:
    import numpy as np

# CASA Stokes codes for the parallel hands.
PARALLEL_CORR = {5: "RR", 8: "LL", 9: "XX", 12: "YY"}

_ASCII_UINT_RE = re.compile(r"^[0-9]+$")
_FREQ_UNIT_RE = re.compile(r"(?:[tmgk]?hz\b|km/s\b|m/s\b)", re.IGNORECASE)
_MAX_UNBOUNDED_SPW_SPAN = 10_000
_VALID_CHANNEL_MODES = ("reject", "strip", "skip")


def _require_non_neg_int(val: object, name: str) -> int:
    """Validate and coerce an integral (incl. NumPy ints, excl. bool) >= 0."""
    if isinstance(val, bool) or not isinstance(val, Integral):
        raise ValueError(f"{name} must be a non-negative integer, got {val!r}")
    ival = int(val)
    if ival < 0:
        raise ValueError(f"{name} must be >= 0, got {ival}")
    return ival


def format_spw_ranges(spw_ids: Iterable[int]) -> str:
    """Format integer SpW IDs into compact sorted CASA syntax (e.g. [2,3,4,5,7] -> '2~5,7').

    Contiguous runs of length >= 2 use inclusive '~' notation ('0~1', '2~5').
    Empty input returns ''. CASA-free.
    """
    ordered = sorted({_require_non_neg_int(x, "SpW ID") for x in spw_ids})
    if not ordered:
        return ""
    parts: list[str] = []
    start = end = ordered[0]
    for sid in ordered[1:]:
        if sid == end + 1:
            end = sid
        else:
            parts.append(f"{start}~{end}" if end > start else str(start))
            start = end = sid
    parts.append(f"{start}~{end}" if end > start else str(start))
    return ",".join(parts)


def _parse_spw_part_interval(
    spw_part: str,
    raw_token: str,
    *,
    allow_wildcard: bool,
) -> tuple[int, int] | None:
    """Parse one whole-SpW expression ('*', '2', '2~5') into None (wildcard) or (lo, hi)."""
    part = spw_part.strip()
    if not part:
        raise ValueError(f"Empty SpW specifier in token {raw_token!r}.")
    if part == "*":
        if not allow_wildcard:
            raise ValueError(
                f"Wildcard '*' is not allowed in SpW token {raw_token!r}; "
                "pass explicit integer SpW IDs or ranges."
            )
        return None
    if ";" in part:
        raise ValueError(
            f"Malformed SpW token {raw_token!r}: use ',' to separate SpWs "
            "(';' only separates channel ranges after ':')."
        )
    if "!" in part:
        raise ValueError(
            f"Negation ('!') is not supported in SpW token {raw_token!r}; "
            "pass explicit positive SpW IDs or ranges."
        )
    if "<" in part or ">" in part:
        raise ValueError(
            f"Comparison operators ('<'/'>') are not supported in SpW token {raw_token!r}; "
            "pass explicit integer SpW IDs or ranges."
        )
    if _FREQ_UNIT_RE.search(part):
        raise ValueError(
            f"Frequency/velocity units are not supported in SpW token {raw_token!r}; "
            "pass integer SpW IDs or ranges (e.g. '0~3,5')."
        )
    if "-" in part:
        raise ValueError(
            f"Negative SpW IDs are not supported in SpW token {raw_token!r}; "
            "SpW IDs must be non-negative integers."
        )
    if _ASCII_UINT_RE.match(part):
        val = int(part)
        return (val, val)
    if "~" in part:
        bounds = part.split("~")
        if len(bounds) != 2:
            raise ValueError(f"Malformed SpW range {raw_token!r}; expected 'lo~hi'.")
        lo_s, hi_s = bounds[0].strip(), bounds[1].strip()
        if not (_ASCII_UINT_RE.match(lo_s) and _ASCII_UINT_RE.match(hi_s)):
            raise ValueError(
                f"Invalid SpW range {raw_token!r}; both endpoints must be non-negative integers."
            )
        lo, hi = int(lo_s), int(hi_s)
        if hi < lo:
            raise ValueError(f"Reversed SpW range {part!r} ({lo} > {hi}); pass '{hi}~{lo}'.")
        return (lo, hi)
    raise ValueError(
        f"Unsupported SpW token {raw_token!r}; pass integer SpW IDs or ranges (e.g. '0~3,5')."
    )


def _strip_spw_channel_specs_inner(sel: str, *, allow_wildcard: bool) -> str:
    """Internal helper to produce a whole-SpW string from an already-normalized selection."""
    ids = parse_spw_ids_unbounded(sel, channels="strip", allow_wildcard=allow_wildcard)
    if ids is None:
        return ""
    return format_spw_ranges(ids)


def _parse_spw_intervals(
    spw_sel: str,
    *,
    channels: Literal["reject", "strip", "skip"],
    allow_wildcard: bool,
) -> tuple[bool, list[tuple[int, int]], bool]:
    """Parse a SpW selection into (saw_wildcard, [(lo, hi), ...], skipped_any_channel).

    Validates every token before returning without expanding ranges, so callers
    can enforce n_spw bounds or unbounded span limits in O(1).
    """
    if channels not in _VALID_CHANNEL_MODES:
        raise ValueError(f"channels must be one of {_VALID_CHANNEL_MODES}, got {channels!r}")

    sel = normalize_spw_sel(spw_sel)
    if not sel:
        return True, [], False

    saw_wildcard = False
    intervals: list[tuple[int, int]] = []
    skipped_any = False

    for raw_tok in sel.split(","):
        tok = raw_tok.strip()
        if not tok:
            raise ValueError(f"Empty token in SpW selection {spw_sel!r}.")

        if ":" in tok:
            if channels == "skip":
                skipped_any = True
                continue
            spw_part, _, chan_part = tok.partition(":")
            spw_part = spw_part.strip()
            chan_part = chan_part.strip()
            if not spw_part:
                hint = (
                    f"pass '*:{chan_part}' for all SpWs or '<spw>:{chan_part}'."
                    if chan_part
                    else "pass explicit integer SpW IDs or ranges."
                )
                raise ValueError(f"Missing SpW before ':' in {tok!r}; {hint}")
            if ":" in chan_part:
                raise ValueError(
                    f"Malformed SpW token {tok!r}: multiple ':' found — use ',' to "
                    "separate SpWs (';' only separates channel ranges within one SpW)."
                )
            if not chan_part:
                raise ValueError(f"Empty channel specification after ':' in {tok!r}.")

            # Validate the SpW prefix first so reversed ranges, negation, or disallowed
            # wildcards surface their specific error before channel-policy handling.
            parsed = _parse_spw_part_interval(spw_part, tok, allow_wildcard=allow_wildcard)

            if channels == "reject":
                suggestion: str | None = None
                try:
                    suggestion = _strip_spw_channel_specs_inner(sel, allow_wildcard=allow_wildcard)
                except ValueError:
                    suggestion = None
                if suggestion is None:
                    raise ValueError(
                        f"Channel selection (':') is not supported in spw={spw_sel!r}; "
                        "pass whole-SpW IDs or ranges only (e.g. '0~3,5')."
                    )
                if suggestion == "":
                    raise ValueError(
                        f"Channel selection (':') is not supported in spw={spw_sel!r}; "
                        "pass spw='' for all SpWs."
                    )
                raise ValueError(
                    f"Channel selection (':') is not supported in spw={spw_sel!r}; "
                    f"pass whole-SpW selection (e.g. spw={suggestion!r})."
                )
        else:
            parsed = _parse_spw_part_interval(tok, tok, allow_wildcard=allow_wildcard)

        if parsed is None:
            saw_wildcard = True
        else:
            intervals.append(parsed)

    return saw_wildcard, intervals, skipped_any


def strip_spw_channel_specs(spw_sel: str) -> str:
    """Return a clean whole-SpW CASA string with channel suffixes removed.

    Examples:
        '0:5~58,1:10~20'     -> '0~1'
        '2~5:5~58'           -> '2~5'
        '0:5~20,0:30~40'     -> '0'
        '*:5~58'             -> ''
        ''                   -> ''

    Raises ValueError on malformed or unsupported SpW syntax (such as
    '0:5~58;1:5~58', ':5~58', '5~2:1~5', '!0', or '1.4~1.6GHz') rather than
    returning a corrupted suggestion. CASA-free.
    """
    sel = normalize_spw_sel(spw_sel)
    if not sel:
        return ""
    return _strip_spw_channel_specs_inner(sel, allow_wildcard=True)


def parse_spw_ids_unbounded(
    spw_sel: str,
    *,
    channels: Literal["reject", "strip", "skip"] = "strip",
    allow_wildcard: bool = True,
) -> set[int] | None:
    """Parse a CASA SpW selection without knowing n_spw.

    Returns:
        None when the selection covers all SpWs ('', '*', '0,*', or '*:5~58'
        with channels='strip').
        set[int] of explicit SpW IDs otherwise (empty set when channels='skip'
        skips every token, distinct from None = all SpWs).

    Raises:
        ValueError on unparseable or disallowed syntax (negation, frequency
        units, reversed ranges, empty tokens, malformed multi-colon tokens,
        bare leading ':', or ranges wider than _MAX_UNBOUNDED_SPW_SPAN).
    CASA-free.
    """
    saw_wildcard, intervals, _skipped = _parse_spw_intervals(
        spw_sel, channels=channels, allow_wildcard=allow_wildcard
    )
    for lo, hi in intervals:
        if hi - lo > _MAX_UNBOUNDED_SPW_SPAN:
            raise ValueError(
                f"SpW range '{lo}~{hi}' spans {hi - lo + 1} SpWs without an n_spw bound "
                f"(limit: {_MAX_UNBOUNDED_SPW_SPAN}); pass n_spw or smaller integer SpW IDs."
            )
    if saw_wildcard:
        return None
    ids: set[int] = set()
    for lo, hi in intervals:
        ids.update(range(lo, hi + 1))
    return ids


def parse_spw_selection(
    spw_sel: str,
    n_spw: int | None = None,
    *,
    channels: Literal["reject", "strip", "skip"] = "reject",
    allow_wildcard: bool = True,
    strict_bounds: bool = True,
) -> list[int]:
    """Resolve a CASA SpW selection string to sorted integer SpW IDs.

    Args:
        spw_sel:        CASA SpW selection ('', '*', '0~7', '0,2,4~6', etc.).
        n_spw:          Total number of SpWs in the MS, or None for unbounded
                        explicit-ID parsing. Required to expand '' or '*'.
        channels:       Policy for ':chan' tokens: 'reject' (default, raises
                        ValueError with a whole-SpW suggestion), 'strip' (use
                        the SpW prefix), or 'skip' (omit channel-scoped tokens).
        allow_wildcard: Allow '*' tokens (default True).
        strict_bounds:  When n_spw is set and True (default), reject any SpW ID
                        or range endpoint >= n_spw instead of clamping.

    Returns:
        Sorted list of unique SpW IDs. CASA-free.
    """
    n_spw_int = _require_non_neg_int(n_spw, "n_spw") if n_spw is not None else None
    sel = normalize_spw_sel(spw_sel)
    if not sel:
        if n_spw_int is None:
            raise ValueError(
                "Cannot expand empty SpW selection without n_spw; "
                "pass n_spw or use parse_spw_ids_unbounded()."
            )
        return list(range(n_spw_int))

    saw_wildcard, intervals, skipped_any = _parse_spw_intervals(
        sel, channels=channels, allow_wildcard=allow_wildcard
    )

    ids: set[int] = set()
    if n_spw_int is not None:
        valid_msg = f"valid: 0~{n_spw_int - 1}, n_spw={n_spw_int}" if n_spw_int > 0 else "n_spw=0"
        for lo, hi in intervals:
            if strict_bounds:
                if lo >= n_spw_int or hi >= n_spw_int:
                    if hi > lo:
                        raise ValueError(f"SpW range {lo}~{hi} out of range ({valid_msg}).")
                    raise ValueError(f"SpW {lo} out of range ({valid_msg}).")
                ids.update(range(lo, hi + 1))
            else:
                if lo < n_spw_int:
                    ids.update(range(lo, min(hi + 1, n_spw_int)))
        if saw_wildcard:
            return list(range(n_spw_int))
        if not ids:
            if channels == "skip" and skipped_any and not intervals:
                return []
            raise ValueError(
                f"SpW selection {spw_sel!r} matched no spectral windows (n_spw={n_spw_int})."
            )
        return sorted(ids)

    # n_spw is None: validate span guard before wildcard/expansion.
    for lo, hi in intervals:
        if hi - lo > _MAX_UNBOUNDED_SPW_SPAN:
            raise ValueError(
                f"SpW range '{lo}~{hi}' spans {hi - lo + 1} SpWs without an n_spw bound "
                f"(limit: {_MAX_UNBOUNDED_SPW_SPAN}); pass n_spw or smaller integer SpW IDs."
            )
    if saw_wildcard:
        raise ValueError(
            f"Cannot expand wildcard '*' in {spw_sel!r} without n_spw; "
            "pass n_spw or use parse_spw_ids_unbounded()."
        )
    for lo, hi in intervals:
        ids.update(range(lo, hi + 1))
    return sorted(ids)


def _parse_channel_segments(chan_part: str, raw_token: str) -> list[tuple[int, int]]:
    """Parse CASA channel specs ('5~58', '32', '5~10;20~30') into inclusive (c0, c1) pairs."""
    if not chan_part:
        raise ValueError(f"Empty channel specification after ':' in {raw_token!r}.")
    if ":" in chan_part:
        raise ValueError(
            f"Malformed SpW token {raw_token!r}: multiple ':' found — use ',' to "
            "separate SpWs (';' only separates channel ranges within one SpW)."
        )
    segments: list[tuple[int, int]] = []
    for raw_seg in chan_part.split(";"):
        seg = raw_seg.strip()
        if not seg:
            raise ValueError(f"Empty channel segment in SpW token {raw_token!r}.")
        if "^" in seg:
            raise ValueError(
                f"Channel step syntax ('^') is not supported in SpW token {raw_token!r}; "
                "pass contiguous inclusive channel ranges (e.g. '0:5~58')."
            )
        if "!" in seg:
            raise ValueError(f"Negation ('!') is not supported in channel spec {raw_token!r}.")
        if "<" in seg or ">" in seg:
            raise ValueError(
                f"Comparison operators ('<'/'>') are not supported in channel spec {raw_token!r}."
            )
        if _FREQ_UNIT_RE.search(seg):
            raise ValueError(
                f"Frequency/velocity units are not supported in channel spec {raw_token!r}; "
                "pass 0-based inclusive channel indices (e.g. '0:5~58')."
            )
        if "-" in seg:
            raise ValueError(
                f"Negative channel indices are not supported in SpW token {raw_token!r}."
            )
        if _ASCII_UINT_RE.match(seg):
            c = int(seg)
            segments.append((c, c))
        elif "~" in seg:
            bounds = seg.split("~")
            if len(bounds) != 2:
                raise ValueError(
                    f"Malformed channel range {seg!r} in {raw_token!r}; expected 'c0~c1'."
                )
            c0_s, c1_s = bounds[0].strip(), bounds[1].strip()
            if not (_ASCII_UINT_RE.match(c0_s) and _ASCII_UINT_RE.match(c1_s)):
                raise ValueError(
                    f"Invalid channel range {seg!r} in {raw_token!r}; "
                    "both start and end must be non-negative integers."
                )
            c0, c1 = int(c0_s), int(c1_s)
            if c1 < c0:
                raise ValueError(
                    f"Reversed channel range {seg!r} ({c0} > {c1}) in {raw_token!r}; "
                    f"pass '{c1}~{c0}'."
                )
            segments.append((c0, c1))
        else:
            raise ValueError(
                f"Unsupported channel specifier {seg!r} in {raw_token!r}; "
                "pass 0-based inclusive channel indices or ranges (e.g. '0:5~58')."
            )
    return segments


def parse_spw_channel_masks(
    spw_sel: str,
    n_chan_by_spw: dict[int, int],
) -> dict[int, np.ndarray]:
    """Resolve a CASA SpW/channel selection into per-SpW boolean channel masks.

    Supports whole-SpW selections ('', '*', '2~9'), inclusive 0-based channel
    slices ('2:5~58,3:3~28', '2~9:5~58', '*:5~58'), single channels ('2:32',
    '2:0~0'), and semicolon-separated multi-ranges ('2:5~10;20~30'). Overlapping
    slices on the same SpW are OR-merged into a single 1D bool array of shape
    (n_chan,) so visibilities are never double-counted.

    Raises ValueError on unsupported syntax ('^' step, frequency/velocity units,
    '!', '<'/'>', bare leading ':', reversed ranges, negative indices, malformed
    '0:5~58;1:5~58'), unknown SpWs, or out-of-bounds channel indices (strict
    error, never silently clamped). CASA-free.
    """
    import numpy as np

    clean_nchan: dict[int, int] = {}
    for k, v in n_chan_by_spw.items():
        sid = _require_non_neg_int(k, "SpW ID")
        nc = _require_non_neg_int(v, f"n_chan for SpW {sid}")
        clean_nchan[sid] = nc

    sorted_avail = sorted(clean_nchan)
    avail_label = format_spw_ranges(sorted_avail) if sorted_avail else "none"

    sel = normalize_spw_sel(spw_sel)
    if not sel:
        return {sid: np.ones(clean_nchan[sid], dtype=bool) for sid in sorted_avail}

    masks: dict[int, np.ndarray] = {}
    min_avail = sorted_avail[0] if sorted_avail else None
    max_avail = sorted_avail[-1] if sorted_avail else None

    for raw_tok in sel.split(","):
        tok = raw_tok.strip()
        if not tok:
            raise ValueError(f"Empty token in SpW selection {spw_sel!r}.")

        chan_ranges: list[tuple[int, int]] | None = None
        if ":" in tok:
            spw_part, _, chan_part = tok.partition(":")
            spw_part = spw_part.strip()
            chan_part = chan_part.strip()
            if not spw_part:
                hint = (
                    f"pass '*:{chan_part}' for all SpWs or '<spw>:{chan_part}'."
                    if chan_part
                    else "pass explicit integer SpW IDs or ranges."
                )
                raise ValueError(f"Missing SpW before ':' in {tok!r}; {hint}")
            # Validate channel segments before resolving target SPWs so syntax errors
            # still fail on empty n_chan_by_spw.
            chan_ranges = _parse_channel_segments(chan_part, tok)
        else:
            spw_part = tok

        interval = _parse_spw_part_interval(spw_part, tok, allow_wildcard=True)
        if interval is None:
            target_spws = sorted_avail
        else:
            lo, hi = interval
            if not sorted_avail:
                raise ValueError(
                    f"SpW range {lo}~{hi} out of range (available SpWs: none)."
                    if hi > lo
                    else f"SpW {lo} out of range (available SpWs: none)."
                )
            # Bounds and pigeonhole checks prevent large-span range allocation.
            if lo < min_avail or hi > max_avail:  # type: ignore[operator]
                raise ValueError(
                    f"SpW range {lo}~{hi} out of range (available SpWs: {avail_label})."
                    if hi > lo
                    else f"SpW {lo} not found (available SpWs: {avail_label})."
                )
            if hi - lo + 1 > len(clean_nchan):
                first_missing = next(s for s in range(lo, hi + 1) if s not in clean_nchan)
                raise ValueError(
                    f"SpW range {lo}~{hi} includes unavailable SpW {first_missing} "
                    f"(available SpWs: {avail_label})."
                )
            missing = [s for s in range(lo, hi + 1) if s not in clean_nchan]
            if missing:
                raise ValueError(
                    f"SpW range {lo}~{hi} includes unavailable SpW(s) "
                    f"{format_spw_ranges(missing)} (available SpWs: {avail_label})."
                )
            target_spws = list(range(lo, hi + 1))

        for sid in target_spws:
            n_chan = clean_nchan[sid]
            mask = masks.setdefault(sid, np.zeros(n_chan, dtype=bool))
            if chan_ranges is None:
                mask[:] = True
            else:
                for c0, c1 in chan_ranges:
                    rng_str = f"{c0}~{c1}" if c1 > c0 else str(c0)
                    if n_chan == 0:
                        raise ValueError(
                            f"Channel {rng_str} out of range for SpW {sid} (n_chan=0)."
                        )
                    if c0 >= n_chan or c1 >= n_chan:
                        raise ValueError(
                            f"Channel {rng_str} out of range for SpW {sid} "
                            f"(n_chan={n_chan}, valid inclusive 0~{n_chan - 1}; "
                            "CASA channel ranges are inclusive)."
                        )
                    mask[c0 : c1 + 1] = True

    return {sid: masks[sid] for sid in sorted(masks)}


def spw_sels_may_overlap(a: str | None, b: str | None) -> bool:
    """Fail-safe SpW overlap check: False only when both resolve to disjoint SpW ID sets.

    None, '', and '*' all represent an unspecified/all-SpW CASA selection
    (matching CASA's default and legacy stage_log.jsonl entries without 'spw')
    and therefore overlap with every selection. Unparseable syntax (e.g. '!0',
    '1.4~1.6GHz', malformed tokens) fails safe by returning True. Channel-scoped
    tokens are compared at SpW granularity ('0:5~58' vs '1:5~58' -> False;
    '0:5~10' vs '0:20~30' -> conservative True). CASA-free.
    """
    if a is None or b is None:
        return True
    try:
        sa = parse_spw_ids_unbounded(a, channels="strip")
        sb = parse_spw_ids_unbounded(b, channels="strip")
    except ValueError:
        return True
    if sa is None or sb is None:
        return True
    return not sa.isdisjoint(sb)


def spw_sel_covers(covering: str | None, covered: str | None) -> bool:
    """Fail-safe SpW coverage check: True only when `covering` is guaranteed to cover `covered`.

    None, '', and '*' all represent an unspecified/all-SpW CASA selection
    (matching CASA's default and legacy stage_log.jsonl entries without 'spw',
    unlike reduction_log._field_sel_covers where None marks an unknown field).
    Whole-SpW all-SpW selections cover everything. Channel-restricted or
    unparseable `covering` selections return True only on exact canonical string
    equality after normalize_spw_sel(), and False otherwise. Whole-SpW finite
    `covering` sets cover any finite `covered` whose SpW IDs (stripping ':chan')
    are a subset ('0~3' covers '1,2', '0,1,2,3', and '1:5~58', but not '', '*',
    or '!0'). CASA-free.
    """
    cov_norm = "" if covering is None else normalize_spw_sel(covering)
    tgt_norm = "" if covered is None else normalize_spw_sel(covered)

    cov_ids: set[int] | None = None
    cov_whole_valid = False
    try:
        cov_ids = parse_spw_ids_unbounded(cov_norm, channels="reject")
        cov_whole_valid = True
    except ValueError:
        cov_whole_valid = False

    if cov_whole_valid and cov_ids is None:
        return True

    if cov_norm == tgt_norm:
        return True

    if not cov_whole_valid or cov_ids is None:
        return False

    try:
        tgt_ids = parse_spw_ids_unbounded(tgt_norm, channels="strip")
    except ValueError:
        return False

    if tgt_ids is None:
        return False
    return tgt_ids <= cov_ids


def match_field_names(names: list[str], field_sel: str) -> list[int]:
    """Resolve a CASA-style field selection against FIELD names. CASA-free.

    Tokens (comma-separated): exact name, shell wildcard ('SRC_*'),
    integer id ('3') or inclusive id range ('3~7'). Every token must match at
    least one field — an unmatched token raises ValueError rather than silently
    widening the selection to every field.
    """
    ids: set[int] = set()
    for raw in field_sel.split(","):
        tok = raw.strip()
        if not tok:
            continue
        hit: set[int] = set()
        if tok.isdigit():
            if int(tok) < len(names):
                hit.add(int(tok))
        elif "~" in tok and all(p.strip().isdigit() for p in tok.split("~", 1)):
            lo, hi = (int(p) for p in tok.split("~", 1))
            hit.update(i for i in range(lo, hi + 1) if i < len(names))
        elif any(c in tok for c in "*?["):
            hit.update(i for i, nm in enumerate(names) if fnmatch.fnmatchcase(nm, tok))
        else:
            hit.update(i for i, nm in enumerate(names) if nm == tok)
        if not hit:
            raise ValueError(f"field token {tok!r} matches no field in the MS")
        ids |= hit
    if not ids:
        raise ValueError(f"field selection {field_sel!r} is empty")
    return sorted(ids)


def parallel_corr_from_codes(
    corr_by_pol: list[list[int]], pol_ids: list[int]
) -> list[list[tuple[int, str]]]:
    """Per DATA_DESC_ID, the (index, name) of its parallel-hand correlations,
    taken from the POLARIZATION row that DATA_DESC_ID points to. CASA-free."""
    return [
        [(i, PARALLEL_CORR[c]) for i, c in enumerate(corr_by_pol[pid]) if c in PARALLEL_CORR]
        for pid in pol_ids
    ]


def _corr_tables(ms_str: str) -> tuple[list[list[int]], list[int]]:
    """CORR_TYPE per POLARIZATION row, and POLARIZATION_ID per DATA_DESC_ID."""
    from ms_inspect.util.casa_context import open_table

    with open_table(ms_str + "/POLARIZATION") as tb:
        corr = [[int(c) for c in tb.getcell("CORR_TYPE", r)] for r in range(tb.nrows())]
    with open_table(ms_str + "/DATA_DESCRIPTION") as tb:
        pol_ids = [int(x) for x in tb.getcol("POLARIZATION_ID")]
    return corr, pol_ids


def corr_codes_by_ddid(ms_str: str) -> list[list[int]]:
    """For each DATA_DESC_ID, the CORR_TYPE codes of the POLARIZATION row it
    points to (not row 0)."""
    corr, pol_ids = _corr_tables(ms_str)
    return [corr[pid] for pid in pol_ids]


def parallel_corr_by_ddid(ms_str: str) -> list[list[tuple[int, str]]]:
    """For each DATA_DESC_ID, the (index, name) of its parallel-hand correlations,
    read from the POLARIZATION row that DATA_DESCRIPTION actually points to."""
    return parallel_corr_from_codes(*_corr_tables(ms_str))
