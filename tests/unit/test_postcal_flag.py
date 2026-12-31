"""Unit tests for ms_postcal_flag flag-call construction (no CASA required)."""

from __future__ import annotations

import pytest

from ms_modify.postcal_flag import (
    _build_flag_calls,
    _parse_spw_ids,
    check_clip_policy,
    match_field_names,
    model_is_default,
)


def test_call_order_and_membership():
    calls = _build_flag_calls(
        field="J1454,SN1006",
        keep_spw="0,1,2",
        drop_spw="3,8,9",
        datacolumn="corrected",
        clipmax=100.0,
        clip_thresholds=None,
        uvrange="",
        timedevscale=5.0,
        freqdevscale=5.0,
        timecutoff=4.0,
        freqcutoff=4.0,
    )
    # clip must come first (before the autoflaggers see the data)
    assert calls[0]["mode"] == "clip"
    assert calls[0]["clipminmax"] == [0.0, 100.0]
    assert calls[1]["mode"] == "tfcrop"
    assert calls[2]["mode"] == "rflag"
    # the drop-tier manual flag comes last
    assert calls[-1]["mode"] == "manual"
    assert calls[-1]["spw"] == "3,8,9"
    # keep_spw scopes the autoflaggers, not the manual drop
    assert calls[1]["spw"] == "0,1,2" and calls[2]["spw"] == "0,1,2"


def test_per_field_spw_corr_residual_clip_calls():
    calls = _build_flag_calls(
        field="3C147,3C138",
        keep_spw="0,4",
        drop_spw="",
        datacolumn="residual",
        clipmax=None,
        clip_thresholds={"3C147|4|RR": 2.5, "3C147|0|LL": 1.2, "3C138|0|RR": 1.6},
        uvrange="",
        timedevscale=5.0,
        freqdevscale=5.0,
        timecutoff=4.0,
        freqcutoff=4.0,
    )
    clips = [c for c in calls if c["mode"] == "clip"]
    # one clip per field|spw|corr key, each scoped to its own field and correlation
    assert len(clips) == 3
    by = {(c["field"], c["spw"], c["correlation"]): c["clipminmax"][1] for c in clips}
    assert by == {("3C147", "4", "RR"): 2.5, ("3C147", "0", "LL"): 1.2, ("3C138", "0", "RR"): 1.6}
    assert all(c["datacolumn"] == "residual" for c in clips)
    # clips precede the autoflaggers
    assert [c["mode"] for c in calls][:3] == ["clip"] * 3


NAMES = ["J0336+3218", "PER_FIELD_55", "PER_FIELD_56", "0542+498=3C147", "0521+166=3C138"]


def test_match_field_names_exact_wildcard_id_range():
    assert match_field_names(NAMES, "0542+498=3C147") == [3]
    assert match_field_names(NAMES, "PER_FIELD_*") == [1, 2]
    assert match_field_names(NAMES, "0,4") == [0, 4]
    assert match_field_names(NAMES, "1~2,J0336+3218") == [0, 1, 2]


def test_match_field_names_unmatched_token_raises():
    # the old code fell through to EVERY field when a wildcard matched nothing
    with pytest.raises(ValueError, match="matches no field"):
        match_field_names(NAMES, "3C147")
    with pytest.raises(ValueError, match="matches no field"):
        match_field_names(NAMES, "PER_FIELD_55,NOPE_*")
    with pytest.raises(ValueError):
        match_field_names(NAMES, "")


def test_clip_policy_requires_residual():
    check_clip_policy("corrected", None, None)  # no clip requested: fine
    check_clip_policy("residual", 7.0, None)
    check_clip_policy("RESIDUAL_DATA", None, 2.0)
    with pytest.raises(ValueError, match="residual"):
        check_clip_policy("corrected", 5.0, None)
    with pytest.raises(ValueError, match="residual"):
        check_clip_policy("data", None, 10.0)


def test_model_is_default():
    # Exact CASA float32 1+0j default (2-arg compat and explicit amp_std=0.0)
    assert model_is_default(1.0, 0.0)
    assert model_is_default(1.0, 0.0, 0.0)
    assert model_is_default(1.0 + 1e-6, 0.0, 0.0)
    # Genuine ~1 Jy calibrators must NOT be rejected as default:
    assert not model_is_default(1.03, 0.5)
    assert not model_is_default(0.96, 0.0, 0.0)  # 3C138 Ka-band single-channel
    assert not model_is_default(1.0, 0.0, 1.2e-3)  # 3C48 ~1.00 Jy with spectral slope
    assert not model_is_default(1.003, 0.0, 0.0)  # single-channel 1.003 Jy calibrator
    assert not model_is_default(1.0005, 0.0, 0.0)  # single-channel 1.0005 Jy calibrator
    assert not model_is_default(18.7, 0.0, 0.0)  # 3C147 setjy model
    assert not model_is_default(1.0, 25.0, 0.0)  # ~1 Jy with structured phase
    # Non-finite, negative, and bool inputs are rejected safely
    assert not model_is_default(float("nan"), 0.0, 0.0)
    assert not model_is_default(1.0, float("inf"), 0.0)
    assert not model_is_default(1.0, 0.0, float("nan"))
    assert not model_is_default(1.0, -0.01, 0.0)
    assert not model_is_default(1.0, 0.0, -1e-6)
    assert not model_is_default(True, 0.0)
    assert not model_is_default(1.0, False)
    assert not model_is_default(1.0, 0.0, False)


def test_parse_spw_ids():
    assert _parse_spw_ids("0,1,2,4,10") == [0, 1, 2, 4, 10]
    assert _parse_spw_ids("0:5~10,1") == [1]  # channel syntax skipped
    assert _parse_spw_ids("0:5~10") == []
    # inclusive ranges are expanded, mixable with plain ids, sorted + de-duped
    assert _parse_spw_ids("0~7") == [0, 1, 2, 3, 4, 5, 6, 7]
    assert _parse_spw_ids("0~7,9~15") == [0, 1, 2, 3, 4, 5, 6, 7, 9, 10, 11, 12, 13, 14, 15]
    assert _parse_spw_ids("16,20~28") == [16, 20, 21, 22, 23, 24, 25, 26, 27, 28]
    assert _parse_spw_ids("9~15,8") == [8, 9, 10, 11, 12, 13, 14, 15]
    assert _parse_spw_ids("0;1;2") == [0, 1, 2]
    assert _parse_spw_ids(" 0 , 1 ") == [0, 1]
    assert _parse_spw_ids("") == []
    assert _parse_spw_ids("*") == []
    assert _parse_spw_ids("7~5") == []
    assert _parse_spw_ids("!0") == []


def test_no_clip_no_drop_omits_those_calls():
    calls = _build_flag_calls(
        field="SN1006",
        keep_spw="",
        drop_spw="",
        datacolumn="corrected",
        clipmax=None,
        clip_thresholds=None,
        uvrange="",
        timedevscale=5.0,
        freqdevscale=5.0,
        timecutoff=4.0,
        freqcutoff=4.0,
    )
    modes = [c["mode"] for c in calls]
    assert "clip" not in modes
    assert "manual" not in modes
    # no spw clause when keep_spw is empty
    assert all("spw" not in c for c in calls)
    assert modes == ["tfcrop", "rflag"]


def test_generated_script_never_uses_list_mode():
    from ms_modify.postcal_flag import _build_script

    calls = _build_flag_calls(
        field="SN1006",
        keep_spw="0,1",
        drop_spw="3",
        datacolumn="corrected",
        clipmax=100.0,
        clip_thresholds=None,
        uvrange="",
        timedevscale=5.0,
        freqdevscale=5.0,
        timecutoff=4.0,
        freqcutoff=4.0,
    )
    script = _build_script("/data/x.ms", calls)
    # inpfile is the only list-mode marker; its absence proves the switch.
    assert "inpfile" not in script
    assert "flagmanager" in script and "before_postcal_flag" in script
    assert "action='apply'" in script
    assert "flagbackup=False" in script and "flagbackup=True" not in script


def test_clip_policy_rejects_non_finite_non_positive_and_bool():
    for bad in (0.0, -2.0, float("nan"), float("inf"), float("-inf"), True):
        with pytest.raises(ValueError, match="clip_sigma"):
            check_clip_policy("residual", bad, None)
        with pytest.raises(ValueError, match="clipmax"):
            check_clip_policy("residual", None, bad)


def test_build_flag_calls_tuple_keys_pipe_in_field_and_validation():
    calls = _build_flag_calls(
        field="SRC|A,SRC|B",
        keep_spw="2,4",
        drop_spw="",
        datacolumn="residual",
        clipmax=None,
        clip_thresholds={
            ("SRC|A", 4, "RR"): 2.5,
            ("SRC|A", 2, "LL"): 1.2,
            "SRC|B|3|RR": 1.8,
        },
        uvrange="",
        timedevscale=5.0,
        freqdevscale=5.0,
        timecutoff=4.0,
        freqcutoff=4.0,
    )
    clips = [c for c in calls if c["mode"] == "clip"]
    assert [(c["field"], c["spw"], c["correlation"], c["clipminmax"][1]) for c in clips] == [
        ("SRC|A", "2", "LL", 1.2),
        ("SRC|A", "4", "RR", 2.5),
        ("SRC|B", "3", "RR", 1.8),
    ]
    assert all(isinstance(c["spw"], str) for c in clips)

    # Empty clip_thresholds dict from clip_sigma must NOT fall through to clipmax
    empty_calls = _build_flag_calls(
        field="3C48",
        keep_spw="2",
        drop_spw="",
        datacolumn="residual",
        clipmax=10.0,
        clip_thresholds={},
        uvrange="",
        timedevscale=5.0,
        freqdevscale=5.0,
        timecutoff=4.0,
        freqcutoff=4.0,
    )
    assert [c["mode"] for c in empty_calls] == ["tfcrop", "rflag"]

    for bad in (0.0, -1.0, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="clip threshold"):
            _build_flag_calls(
                field="3C48",
                keep_spw="2",
                drop_spw="",
                datacolumn="residual",
                clipmax=None,
                clip_thresholds={("3C48", 2, "RR"): bad},
                uvrange="",
                timedevscale=5.0,
                freqdevscale=5.0,
                timecutoff=4.0,
                freqcutoff=4.0,
            )
        with pytest.raises(ValueError, match="clipmax"):
            _build_flag_calls(
                field="3C48",
                keep_spw="2",
                drop_spw="",
                datacolumn="residual",
                clipmax=bad,
                clip_thresholds=None,
                uvrange="",
                timedevscale=5.0,
                freqdevscale=5.0,
                timecutoff=4.0,
                freqcutoff=4.0,
            )


def _patch_mock_ms(
    tmp_path,
    monkeypatch,
    *,
    field_names: list[str],
    dd_to_spw: list[int],
    corr_by_dd: list[list[tuple[int, str]]],
    data_by_dd_fid: dict[tuple[int, int], tuple],
):
    """CASA-free mock of FIELD, DATA_DESCRIPTION, MAIN, and parallel_corr_by_ddid."""
    import contextlib

    import ms_inspect.util.casa_context as cc
    import ms_modify.postcal_flag as pf

    ms_dir = tmp_path / "mock.ms"
    ms_dir.mkdir(parents=True, exist_ok=True)
    (ms_dir / "table.info").write_text("Type = Measurement Set\n")
    wd = tmp_path / "work"
    wd.mkdir(parents=True, exist_ok=True)

    class _Sub:
        def __init__(self, payload):
            self._payload = payload

        def nrows(self):
            return 0 if self._payload is None else int(self._payload[0].shape[-1])

        def getcol(self, col, **_kw):
            c, m, f = self._payload
            if col == "CORRECTED_DATA":
                return c
            if col == "MODEL_DATA":
                return m
            if col == "FLAG":
                return f
            raise KeyError(col)

        def close(self):
            pass

    class _Table:
        def __init__(self, path: str):
            self._path = path

        def colnames(self):
            return ["DATA", "CORRECTED_DATA", "MODEL_DATA", "FLAG"]

        def getcol(self, col):
            if self._path.endswith("/FIELD") and col == "NAME":
                return list(field_names)
            if self._path.endswith("/DATA_DESCRIPTION") and col == "SPECTRAL_WINDOW_ID":
                return list(dd_to_spw)
            raise KeyError((self._path, col))

        def query(self, expr: str):
            ddid = int(expr.split("DATA_DESC_ID ==")[1].split("&&")[0].strip())
            fid = int(expr.split("FIELD_ID ==")[1].split("&&")[0].strip())
            return _Sub(data_by_dd_fid.get((ddid, fid)))

    @contextlib.contextmanager
    def _fake_open_table(path: str, **_kw):
        yield _Table(str(path))

    monkeypatch.setattr(cc, "open_table", _fake_open_table)
    monkeypatch.setattr(pf, "parallel_corr_by_ddid", lambda _ms: corr_by_dd)
    return ms_dir, wd


def test_clipmax_empty_keep_spw_checks_reindex_false_spws_without_spw0(tmp_path, monkeypatch):
    """keep_spw='' with clipmax resolves all SpWs from DATA_DESCRIPTION rather than
    falling back to [0] (which silently bypassed model_is_default on reindex=False MSs)."""
    import numpy as np

    from ms_inspect.exceptions import ComputationError
    from ms_modify.postcal_flag import run

    rng = np.random.default_rng(7)
    n_chan, n_row = 16, 20
    noise = rng.normal(0.0, 0.05, size=(2, n_chan, n_row)) + 1j * rng.normal(
        0.0, 0.05, size=(2, n_chan, n_row)
    )
    flag_clear = np.zeros((2, n_chan, n_row), dtype=bool)

    # Case A: DATA_DESCRIPTION only has SpWs [2, 3, 4] (no SpW 0), unwritten 1+0j MODEL_DATA
    default_mod = np.ones((2, n_chan, n_row), dtype=np.complex64)
    # Include flagged 0+0j and NaN edge channels to prove they cannot mask an unwritten default
    flagged_edges = flag_clear.copy()
    flagged_edges[:, 0, :] = True
    flagged_edges[:, 1, :] = True
    default_mod_dirty = default_mod.copy()
    default_mod_dirty[:, 0, :] = 0.0 + 0.0j
    default_mod_dirty[:, 1, :] = np.nan + 1j * np.nan
    ms, wd = _patch_mock_ms(
        tmp_path / "case_a",
        monkeypatch,
        field_names=["J0336"],
        dd_to_spw=[2, 3, 4],
        corr_by_dd=[[(0, "RR"), (1, "LL")]] * 3,
        data_by_dd_fid={
            (dd, 0): (default_mod + noise, default_mod_dirty, flagged_edges) for dd in range(3)
        },
    )
    with pytest.raises(ComputationError, match="1 Jy default"):
        run(str(ms), str(wd), field="J0336", keep_spw="", datacolumn="residual", clipmax=10.0)

    # Case B: DATA_DESCRIPTION has [0, 1, 2, 3, 4] with 0 rows on SpWs 0, 1 and default on 2, 3, 4
    ms_b, wd_b = _patch_mock_ms(
        tmp_path / "case_b",
        monkeypatch,
        field_names=["J0336"],
        dd_to_spw=[0, 1, 2, 3, 4],
        corr_by_dd=[[(0, "RR"), (1, "LL")]] * 5,
        data_by_dd_fid={
            (dd, 0): (default_mod + noise, default_mod, flag_clear) for dd in (2, 3, 4)
        },
    )
    with pytest.raises(ComputationError, match="1 Jy default"):
        run(str(ms_b), str(wd_b), field="J0336", keep_spw="", datacolumn="residual", clipmax=10.0)

    # Case C: Genuine 3C48 (~1.00 Jy median, zero phase, spectral slope across channels/SpWs)
    slope = np.linspace(1.004, 0.996, n_chan, dtype=np.float32)[None, :, None]
    mod_3c48 = np.broadcast_to(slope, (2, n_chan, n_row)).astype(np.complex64)
    ms_c, wd_c = _patch_mock_ms(
        tmp_path / "case_c",
        monkeypatch,
        field_names=["3C48"],
        dd_to_spw=[2, 3, 4],
        corr_by_dd=[[(0, "RR"), (1, "LL")]] * 3,
        data_by_dd_fid={(dd, 0): (mod_3c48 + noise, mod_3c48, flag_clear) for dd in range(3)},
    )
    res_c = run(
        str(ms_c), str(wd_c), field="3C48", keep_spw="", datacolumn="residual", clipmax=10.0
    )
    assert res_c["status"] == "ok"

    # Case D: Genuine single-channel 3C138 (0.96 Jy, zero phase, zero amp_std)
    mod_3c138 = np.full((2, 1, n_row), 0.96 + 0.0j, dtype=np.complex64)
    noise_1ch = noise[:, :1, :]
    flag_1ch = np.zeros((2, 1, n_row), dtype=bool)
    ms_d, wd_d = _patch_mock_ms(
        tmp_path / "case_d",
        monkeypatch,
        field_names=["3C138"],
        dd_to_spw=[2, 3, 4],
        corr_by_dd=[[(0, "RR"), (1, "LL")]] * 3,
        data_by_dd_fid={(dd, 0): (mod_3c138 + noise_1ch, mod_3c138, flag_1ch) for dd in range(3)},
    )
    res_d = run(
        str(ms_d), str(wd_d), field="3C138", keep_spw="", datacolumn="residual", clipmax=10.0
    )
    assert res_d["status"] == "ok"

    # Case E: Constant nonzero phase (1.0 * exp(i*pi/4)) is NOT unwritten 1+0j default
    mod_rot = np.full((2, n_chan, n_row), np.exp(1j * np.pi / 4), dtype=np.complex64)
    ms_e, wd_e = _patch_mock_ms(
        tmp_path / "case_e",
        monkeypatch,
        field_names=["ROT"],
        dd_to_spw=[2],
        corr_by_dd=[[(0, "RR"), (1, "LL")]],
        data_by_dd_fid={(0, 0): (mod_rot + noise, mod_rot, flag_clear)},
    )
    res_e = run(str(ms_e), str(wd_e), field="ROT", keep_spw="", datacolumn="residual", clipmax=10.0)
    assert res_e["status"] == "ok"


def test_robust_clip_guards_nan_inf_complex_imag_and_zero_mad(tmp_path, monkeypatch):
    """NaN/Inf (including in the imaginary part) and MAD==0 never emit clipminmax=[0.0, nan]
    or clipminmax=[0.0, 0.0], and tiny positive sigmas do not underflow to 0.0."""
    from pathlib import Path

    import numpy as np

    from ms_modify.postcal_flag import _robust_clip_thresholds, run

    rng = np.random.default_rng(11)
    n_chan, n_row = 16, 20  # 320 samples per corr
    flag_clear = np.zeros((2, n_chan, n_row), dtype=bool)
    mod = np.full((2, n_chan, n_row), 5.0 + 0.0j, dtype=np.complex64)

    # SpW 2: finite noisy residual with a few complex-imag NaN/Inf corrupted visibilities
    c_spw2 = mod.astype(np.complex128) + (
        rng.normal(0.0, 0.1, size=(2, n_chan, n_row))
        + 1j * rng.normal(0.0, 0.1, size=(2, n_chan, n_row))
    )
    c_spw2[:, 0, 0] = 5.1 + 1j * np.nan
    c_spw2[:, 0, 1] = 5.1 + 1j * np.inf
    c_spw2[:, 0, 2] = np.nan + 0j

    # SpW 3: 100% imaginary-part NaN residuals (real part is finite 0.1!)
    c_spw3 = mod.astype(np.complex128) + (0.1 + 1j * np.nan)

    # SpW 4: noiseless (CORRECTED == MODEL -> MAD == 0.0)
    c_spw4 = mod.copy()

    # SpW 5: constant residual offset (MAD == 0.0)
    c_spw5 = mod.astype(np.complex128) + 0.25

    # SpW 6: tiny positive noise (1e-8 Jy -> round(..., 6) would underflow to 0.0!)
    c_spw6 = mod.astype(np.complex128) + rng.normal(0.0, 1e-8, size=(2, n_chan, n_row))

    ms, wd = _patch_mock_ms(
        tmp_path,
        monkeypatch,
        field_names=["3C286"],
        dd_to_spw=[2, 3, 4, 5, 6],
        corr_by_dd=[[(0, "RR"), (1, "LL")]] * 5,
        data_by_dd_fid={
            (0, 0): (c_spw2, mod, flag_clear),
            (1, 0): (c_spw3, mod, flag_clear),
            (2, 0): (c_spw4, mod, flag_clear),
            (3, 0): (c_spw5, mod, flag_clear),
            (4, 0): (c_spw6, mod, flag_clear),
        },
    )

    thresholds, sigmas, warns = _robust_clip_thresholds(str(ms), "3C286", [2, 3, 4, 5, 6], 5.0)
    # SpW 2 and SpW 6 produce positive finite thresholds; SpW 3 (imag NaN), 4 & 5 (MAD==0) skipped
    assert ("3C286", 2, "RR") in thresholds and thresholds[("3C286", 2, "RR")] > 0.0
    assert ("3C286", 6, "RR") in thresholds and thresholds[("3C286", 6, "RR")] > 0.0
    assert sigmas[("3C286", 6, "RR")] > 0.0
    for skipped_spw in (3, 4, 5):
        assert ("3C286", skipped_spw, "RR") not in thresholds
        assert ("3C286", skipped_spw, "LL") not in thresholds
    assert any("SpW 3" in w and "no unflagged finite residual" in w for w in warns)
    assert any("SpW 4" in w and "residual MAD is zero" in w for w in warns)
    assert any("SpW 5" in w and "residual MAD is zero" in w for w in warns)

    # Zero-MAD floor_spw is ignored and falls back to per-SpW positive sigma
    th_zero_floor, _, w_zero_floor = _robust_clip_thresholds(
        str(ms), "3C286", [2], 5.0, floor_spw_ids=[4, 5]
    )
    assert ("3C286", 2, "RR") in th_zero_floor and th_zero_floor[("3C286", 2, "RR")] > 0.0
    assert any("no floor_spw data" in w for w in w_zero_floor)

    # Positive floor_spw supplies a threshold for an all-NaN SpW while preserving own=None in sigmas
    th_pos_floor, sig_pos_floor, _ = _robust_clip_thresholds(
        str(ms), "3C286", [3], 5.0, floor_spw_ids=[2]
    )
    assert ("3C286", 3, "RR") in th_pos_floor and th_pos_floor[("3C286", 3, "RR")] > 0.0
    assert sig_pos_floor[("3C286", 3, "RR")] is None

    # All-skipped run (only MAD==0 & imag-NaN SpWs) keeps clip_thresholds=={}, emits no clip calls,
    # never falls back to clipmax, and compiles cleanly with no 'nan' or '[0.0, 0.0]'
    res_skip = run(
        str(ms),
        str(wd),
        field="3C286",
        keep_spw="3,4,5",
        datacolumn="residual",
        clip_sigma=5.0,
        clipmax=99.0,
    )
    assert res_skip["data"]["clip_thresholds"] == {}
    script = Path(res_skip["data"]["script_path"]["value"]).read_text()
    tree = compile(script, "<postcal_skip>", "exec")
    assert "nan" not in tree.co_names and "inf" not in tree.co_names
    assert "mode='clip'" not in script
    assert "clipminmax=" not in script
    assert "[0.0, 0.0]" not in script


def test_pipe_in_field_name_end_to_end_json_and_compile(tmp_path, monkeypatch):
    """A field name containing '|' works end-to-end through _robust_clip_thresholds,
    _build_flag_calls, JSON envelope serialization, and generated script compilation."""
    import json
    from pathlib import Path

    import numpy as np

    from ms_modify.postcal_flag import run

    rng = np.random.default_rng(23)
    n_chan, n_row = 16, 20
    mod = np.full((2, n_chan, n_row), 4.0 + 0.0j, dtype=np.complex64)
    cor = mod + rng.normal(0.0, 0.08, size=(2, n_chan, n_row))
    flag_clear = np.zeros((2, n_chan, n_row), dtype=bool)
    ms, wd = _patch_mock_ms(
        tmp_path,
        monkeypatch,
        field_names=["SRC|A|1"],
        dd_to_spw=[2],
        corr_by_dd=[[(0, "RR"), (1, "LL")]],
        data_by_dd_fid={(0, 0): (cor, mod, flag_clear)},
    )
    res = run(
        str(ms),
        str(wd),
        field="SRC|A|1",
        keep_spw="2",
        datacolumn="residual",
        clip_sigma=5.0,
    )
    assert res["status"] == "ok"
    json.dumps(res)  # must be strictly JSON-serializable
    assert "SRC|A|1|2|RR" in res["data"]["clip_thresholds"]
    script = Path(res["data"]["script_path"]["value"]).read_text()
    compile(script, "<postcal_pipe>", "exec")
    assert "field='SRC|A|1'" in script
    assert "spw='2'" in script
