"""Unit tests for ms_applycal script generation."""

from __future__ import annotations

from pathlib import Path


def _gen(real_ms_raw, tmp_path, **kwargs) -> str:
    from ms_modify.applycal import run

    ct = tmp_path / "g.G"
    ct.mkdir(exist_ok=True)
    (ct / "table.info").write_text("Type = Calibration\n")
    out = run(
        ms_path=real_ms_raw,
        gaintable=[str(ct)],
        workdir=str(tmp_path),
        **{"field": "3C147", **kwargs},
    )
    assert out["status"] == "ok", out
    path = out["data"]["script_path"]
    return Path(path["value"] if isinstance(path, dict) else path).read_text()


def test_default_applymode_is_calflag(real_ms_raw, tmp_path):
    assert "applymode='calflag'" in _gen(real_ms_raw, tmp_path)


def test_calonly_still_explicitly_available(real_ms_raw, tmp_path):
    assert "applymode='calonly'" in _gen(real_ms_raw, tmp_path, applymode="calonly")


def test_script_name_includes_ms_and_is_safe(tmp_path):
    from ms_modify.applycal import _script_path

    a = _script_path(tmp_path, "3C147", "/data/a.ms")
    b = _script_path(tmp_path, "3C147", "/data/b.ms")
    assert a != b
    assert a.name == "applycal_a_3C147.py"
    star = _script_path(tmp_path, "J*", "/data/a.ms")
    assert "*" not in star.name
    assert star != _script_path(tmp_path, "J?", "/data/a.ms")


def test_long_field_lists_with_shared_prefix_do_not_collide(tmp_path):
    from ms_modify.applycal import _script_path

    base = ",".join(f"PER_FIELD_{i}" for i in range(10))
    one = _script_path(tmp_path, base + ",X", "/data/a.ms")
    two = _script_path(tmp_path, base + ",Y", "/data/a.ms")
    assert one != two
    assert len(one.name) <= len("applycal_a_") + 40 + len(".py")


def test_applycal_rejects_unknown_literal_field_like_mosaic_group(tmp_path, monkeypatch):
    import contextlib

    import pytest

    from ms_inspect.exceptions import ComputationError
    from ms_modify import applycal

    ms = tmp_path / "mosaic.ms"
    ms.mkdir()
    (ms / "table.info").write_text("Type = Measurement Set\n")
    ct = tmp_path / "gain.fluxscaled"
    ct.mkdir()
    (ct / "table.info").write_text("Type = Calibration\n")
    wd = tmp_path / "work"
    wd.mkdir()

    class _FakeMsmd:
        def fieldnames(self):
            return ["J1331+3030", "J1822-0938", "3C391 C1", "3C391 C2"]

    @contextlib.contextmanager
    def _fake_open_msmd(_path):
        yield _FakeMsmd()

    monkeypatch.setattr(applycal, "open_msmd", _fake_open_msmd)

    with pytest.raises(ComputationError, match=r"mosaic_groups\[\]\.field_names"):
        applycal.run(ms_path=str(ms), field="3C391", gaintable=[str(ct)], workdir=str(wd))
    assert not list(wd.glob("applycal_*.py"))

    ok_names = applycal.run(
        ms_path=str(ms), field="3C391 C1,3C391 C2", gaintable=[str(ct)], workdir=str(wd)
    )
    assert ok_names["status"] == "ok"

    ok_glob = applycal.run(ms_path=str(ms), field="3C391*", gaintable=[str(ct)], workdir=str(wd))
    assert ok_glob["status"] == "ok"


def test_cross_calibrator_gainfield_guard_scoped_to_g_and_t_jones(
    real_ms_raw, real_caltable_copy, tmp_path
):
    import shutil

    import numpy as np

    from ms_inspect.util.casa_context import open_table
    from ms_modify import applycal

    wd = tmp_path / "work"
    wd.mkdir()

    # Build a real multi-field G Jones table containing solutions for BOTH field 0 (3C147)
    # and field 1 (J1331+3030).
    multi_g = tmp_path / "multi_gain.G"
    shutil.copytree(real_caltable_copy, multi_g)
    with open_table(str(multi_g), read_only=False) as tb:
        tb.putkeyword("VisCal", "G Jones")
        fids = np.asarray(tb.getcol("FIELD_ID"), dtype=int)
        assert len(fids) >= 2
        fids[: len(fids) // 2] = 0
        fids[len(fids) // 2 :] = 1
        tb.putcol("FIELD_ID", fids)

    # 1. Multi-field G Jones with empty gainfield='' -> warns on linear mixing.
    res_empty = applycal.run(
        ms_path=real_ms_raw,
        field="3C147",
        gaintable=[str(multi_g)],
        gainfield=[""],
        workdir=str(wd),
    )
    assert any("Cross-calibrator gainfield" in w and "G Jones" in w for w in res_empty["warnings"])
    assert not any("np.str_" in w for w in res_empty["warnings"])

    # 2. Multi-field G Jones naming a DIFFERENT calibrator -> warns on mismatch.
    res_other = applycal.run(
        ms_path=real_ms_raw,
        field="3C147",
        gaintable=[str(multi_g)],
        gainfield=["J1331+3030"],
        workdir=str(wd),
    )
    assert any(
        "Cross-calibrator gainfield" in w and "J1331+3030" in w for w in res_other["warnings"]
    )

    # 3. Multi-field G Jones naming the SAME calibrator -> no cross-calibrator warning.
    res_self = applycal.run(
        ms_path=real_ms_raw,
        field="3C147",
        gaintable=[str(multi_g)],
        gainfield=["3C147"],
        workdir=str(wd),
    )
    assert not any("Cross-calibrator gainfield" in w for w in res_self["warnings"])

    # 4. T Jones is also guarded.
    multi_t = tmp_path / "multi_gain.T"
    shutil.copytree(multi_g, multi_t)
    with open_table(str(multi_t), read_only=False) as tb:
        tb.putkeyword("VisCal", "T Jones")
    res_t = applycal.run(
        ms_path=real_ms_raw,
        field="3C147",
        gaintable=[str(multi_t)],
        gainfield=["J1331+3030"],
        workdir=str(wd),
    )
    assert any("Cross-calibrator gainfield" in w and "T Jones" in w for w in res_t["warnings"])

    # 5. Single-field G Jones (field 0 only): applying to field 1 (target) with gainfield='3C147'
    #    and applying to field 0 with gainfield='' (selfcal pattern) must NOT warn.
    single_g = tmp_path / "single_gain.G"
    shutil.copytree(real_caltable_copy, single_g)
    with open_table(str(single_g), read_only=False) as tb:
        tb.putkeyword("VisCal", "G Jones")
        tb.putcol("FIELD_ID", np.zeros(tb.nrows(), dtype=int))

    res_target = applycal.run(
        ms_path=real_ms_raw,
        field="J1331+3030",
        gaintable=[str(single_g)],
        gainfield=["3C147"],
        workdir=str(wd),
    )
    assert not any("Cross-calibrator gainfield" in w for w in res_target["warnings"])

    res_selfcal = applycal.run(
        ms_path=real_ms_raw,
        field="3C147",
        gaintable=[str(single_g)],
        gainfield=[""],
        workdir=str(wd),
    )
    assert not any("Cross-calibrator gainfield" in w for w in res_selfcal["warnings"])

    # 6. B Jones, K Jones, Df Jones, Xf Jones tables must NEVER warn.
    for viscal, suffix in (
        ("B Jones", "B"),
        ("K Jones", "K"),
        ("Df Jones", "D"),
        ("Xf Jones", "X"),
    ):
        non_gt = tmp_path / f"cal.{suffix}"
        shutil.copytree(multi_g, non_gt)
        with open_table(str(non_gt), read_only=False) as tb:
            tb.putkeyword("VisCal", viscal)
        for gf in ("", "J1331+3030"):
            res_non = applycal.run(
                ms_path=real_ms_raw,
                field="3C147",
                gaintable=[str(non_gt)],
                gainfield=[gf],
                workdir=str(wd),
            )
            assert not any("Cross-calibrator gainfield" in w for w in res_non["warnings"]), (
                f"Unexpected cross-cal warning for {viscal} with gainfield={gf!r}: {res_non['warnings']}"
            )


def test_applycal_rejects_empty_gaintable(real_ms_raw, tmp_path):
    import pytest
    from pydantic import ValidationError

    from ms_inspect.exceptions import ComputationError
    from ms_modify import applycal
    from ms_modify.server import ApplycalInput

    wd = tmp_path / "work"
    wd.mkdir()

    with pytest.raises(ComputationError, match=r"gaintable is empty.*datacolumn='data'"):
        applycal.run(
            ms_path=real_ms_raw,
            field="3C147",
            gaintable=[],
            workdir=str(wd),
            parang=True,
        )
    assert not list(wd.glob("applycal_*.py"))

    with pytest.raises(ValidationError, match=r"gaintable is empty.*datacolumn='data'"):
        ApplycalInput(
            ms_path=real_ms_raw,
            field="3C147",
            gaintable=[],
            workdir=str(wd),
        )


def test_build_script_compiles_with_adversarial_field():
    """Quotes, backslashes, braces, triple quotes, and newlines in field compile cleanly."""
    import warnings

    from ms_modify.applycal import _build_script

    adv_field = 'f\'a"b\\x1{x}"""\n'
    script = _build_script(
        ms_str="/tmp/x.ms",
        workdir="/tmp/work",
        field=adv_field,
        gaintable=["/tmp/work/g.G"],
        gainfield=[adv_field],
        interp=["nearest"],
        calwt=False,
        applymode="calflag",
        parang=True,
        flagbackup=True,
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        compile(script, "<applycal_test>", "exec")
    assert f'print("Done. CORRECTED_DATA populated for field:", {adv_field!r})' in script


def _make_stub_ms_and_ct(tmp_path: Path):
    ms = tmp_path / "stub.ms"
    ms.mkdir()
    (ms / "table.info").write_text("Type = Measurement Set\n")
    ct = tmp_path / "gain.G"
    ct.mkdir()
    (ct / "table.info").write_text("Type = Calibration\n")
    wd = tmp_path / "work"
    wd.mkdir()
    return ms, ct, wd


def test_applycal_spw_validation_and_chan_rejection_casa_free(tmp_path, monkeypatch):
    import contextlib

    import pytest

    from ms_inspect.exceptions import ComputationError
    from ms_modify import applycal

    ms, ct, wd = _make_stub_ms_and_ct(tmp_path)

    with pytest.raises(ComputationError, match=r"spw='2~9'"):
        applycal.run(
            ms_path=str(ms),
            field="3C147",
            gaintable=[str(ct)],
            workdir=str(wd),
            spw="2~9:5~58",
        )
    assert not list(wd.glob("applycal_*.py"))

    @contextlib.contextmanager
    def fake_open_table(path, **kw):
        if str(path).endswith("SPECTRAL_WINDOW"):

            class _T:
                def nrows(self):
                    return 8

            yield _T()
        else:
            raise OSError("unreadable")

    monkeypatch.setattr(applycal, "open_table", fake_open_table)
    for bad in ("8", "5~9", "99,*"):
        with pytest.raises(ComputationError, match="out of range"):
            applycal.run(
                ms_path=str(ms),
                field="3C147",
                gaintable=[str(ct)],
                workdir=str(wd),
                spw=bad,
            )


def test_applycal_partial_spw_warnings_and_reindex_false_no_false_alarm(tmp_path, monkeypatch):
    import contextlib

    from ms_modify import applycal

    ms, ct, wd = _make_stub_ms_and_ct(tmp_path)

    class _FakeMsmd:
        def __init__(self, spws_by_fid: dict[int, list[int]]):
            self._spws = spws_by_fid

        def fieldnames(self):
            return ["3C147", "TARGET"]

        def spwsforfield(self, fid):
            return self._spws[fid]

    @contextlib.contextmanager
    def fake_open_table(path, **kw):
        if str(path).endswith("SPECTRAL_WINDOW"):

            class _T:
                def nrows(self):
                    return 16

            yield _T()
        else:
            raise OSError("unreadable")

    monkeypatch.setattr(applycal, "open_table", fake_open_table)

    # Case 1: active SPWs 0..15, applying spw='2~9' -> warns naming unselected 0~1,10~15.
    @contextlib.contextmanager
    def msmd_all(_path):
        yield _FakeMsmd({0: list(range(16)), 1: list(range(16))})

    monkeypatch.setattr(applycal, "open_msmd", msmd_all)
    res_sub = applycal.run(
        ms_path=str(ms),
        field="TARGET",
        gaintable=[str(ct)],
        workdir=str(wd),
        spw="2~9",
    )
    assert res_sub["data"]["spw"] == "2~9"
    assert any(
        "0~1,10~15" in w and "CORRECTED_DATA" in w and "spw='2~9'" in w for w in res_sub["warnings"]
    )

    # Wildcard '*' / '0,*' -> NO partial-SpW warning.
    for wc in ("*", "0,*"):
        res_wc = applycal.run(
            ms_path=str(ms),
            field="TARGET",
            gaintable=[str(ct)],
            workdir=str(wd),
            spw=wc,
        )
        assert not any("Partial-SpW applycal" in w for w in res_wc["warnings"])

    # Case 2: reindex=False (SPECTRAL_WINDOW 0..15, active SPWs for TARGET are 2..9) -> NO warning.
    @contextlib.contextmanager
    def msmd_reindex(_path):
        yield _FakeMsmd({0: list(range(2, 10)), 1: list(range(2, 10))})

    monkeypatch.setattr(applycal, "open_msmd", msmd_reindex)
    res_full = applycal.run(
        ms_path=str(ms),
        field="TARGET",
        gaintable=[str(ct)],
        workdir=str(wd),
        spw="2~9",
    )
    assert not any("Partial-SpW applycal" in w or "selects none" in w for w in res_full["warnings"])

    # Case 3: zero overlap (spw='0~1' when TARGET only has 2..9) -> warns clearly.
    res_zero = applycal.run(
        ms_path=str(ms),
        field="TARGET",
        gaintable=[str(ct)],
        workdir=str(wd),
        spw="0~1",
    )
    assert any("selects none" in w and "2~9" in w for w in res_zero["warnings"])


def test_applycal_spwmap_preflight_checks_casa_free(tmp_path, monkeypatch):
    import contextlib

    import numpy as np
    import pytest

    from ms_inspect.exceptions import ComputationError
    from ms_modify import applycal

    ms, ct, wd = _make_stub_ms_and_ct(tmp_path)

    with pytest.raises(ComputationError, match=r"solved_spw.*n_spw_total") as exc:
        applycal.run(
            ms_path=str(ms),
            field="3C147",
            gaintable=[str(ct)],
            workdir=str(wd),
            spwmap=[],
        )
    assert "[0,0,0,0]" not in str(exc.value)

    with pytest.raises(ComputationError, match="non-negative integers"):
        applycal.run(
            ms_path=str(ms),
            field="3C147",
            gaintable=[str(ct)],
            workdir=str(wd),
            spwmap=[[-1]],
        )

    @contextlib.contextmanager
    def fake_open_table(path, **kw):
        p = str(path)
        if p.endswith("SPECTRAL_WINDOW"):

            class _SpwT:
                def nrows(self):
                    return 10

            yield _SpwT()
        elif p == str(ct):

            class _CalT:
                def colnames(self):
                    return ["SPECTRAL_WINDOW_ID"]

                def nrows(self):
                    return 1

                def getcol(self, col):
                    return [2]

            yield _CalT()
        else:
            raise OSError("unreadable")

    monkeypatch.setattr(applycal, "open_table", fake_open_table)

    res_bad = applycal.run(
        ms_path=str(ms),
        field="3C147",
        gaintable=[str(ct)],
        workdir=str(wd),
        spwmap=[[0, 0, 0, 0]],
        spw="2~9",
    )
    warns = [w for w in res_bad["warnings"] if "spwmap[0]" in w]
    assert len(warns) == 2
    assert any("4~9" in w and "[2] * 10" in w for w in warns)
    assert any("absent from gain.G" in w and "[2] * 10" in w for w in warns)

    res_ok = applycal.run(
        ms_path=str(ms),
        field="3C147",
        gaintable=[str(ct)],
        workdir=str(wd),
        spwmap=[[np.int64(2)] * 10],
        spw="2~9",
    )
    assert not any("spwmap[" in w for w in res_ok["warnings"])
    script = Path(res_ok["data"]["script_path"]["value"]).read_text()
    assert "np.int64" not in script
    assert f"spwmap={[([2] * 10)]!r}," in script


def test_applycal_execute_true_and_server_wiring_casa_free(tmp_path, monkeypatch):
    import asyncio
    import contextlib
    import json
    import sys
    import types
    import warnings

    from ms_inspect.util.stage_log import STAGE_LOG_NAME
    from ms_modify import applycal, server

    ms, ct, wd = _make_stub_ms_and_ct(tmp_path)
    calls: list[dict] = []

    def fake_applycal(**kw):
        calls.append(dict(kw))

    @contextlib.contextmanager
    def fake_open_table(path, **kw):
        if str(path) == str(ms):

            class _MainT:
                def colnames(self):
                    return ["DATA", "CORRECTED_DATA"]

            yield _MainT()
        else:
            raise OSError("unreadable")

    monkeypatch.setitem(sys.modules, "casatasks", types.SimpleNamespace(applycal=fake_applycal))
    monkeypatch.setattr(applycal, "open_table", fake_open_table)
    monkeypatch.setattr(applycal, "pol_types", lambda _gts: [])

    res = applycal.run(
        ms_path=str(ms),
        field="3C147",
        gaintable=[str(ct)],
        workdir=str(wd),
        spw=" 2~9 ",
        execute=True,
    )
    assert res["status"] == "ok"
    assert res["data"]["spw"] == "2~9"
    assert len(calls) == 1
    assert calls[0]["spw"] == "2~9"
    assert any("spw='2~9'" in c for c in res["provenance"]["casa_calls"])
    entries = [json.loads(ln) for ln in (wd / STAGE_LOG_NAME).read_text().splitlines() if ln]
    assert entries[-1]["measurement"]["spw"] == "2~9"

    # Adversarial spw in _build_script compiles cleanly with SyntaxWarning as error.
    adv_spw = '0:5~58"""\\x1\n'
    script = applycal._build_script(
        ms_str="/tmp/x.ms",
        workdir="/tmp/w",
        field="3C147",
        gaintable=["/tmp/w/g.G"],
        gainfield=[""],
        interp=["linear"],
        calwt=False,
        applymode="calflag",
        parang=True,
        flagbackup=True,
        spw=adv_spw,
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        compile(script, "<applycal_adv_spw>", "exec")

    # Server schema field order & forwarding.
    fields = list(server.ApplycalInput.model_fields)
    assert fields[fields.index("field") + 1] == "spw"
    assert fields[-2:] == ["debug", "debug_params"]

    captured: dict = {}

    async def fake_run_tool(fn, *args, **kwargs):
        captured["fn"] = fn
        captured["kwargs"] = kwargs
        return '{"status": "ok"}'

    monkeypatch.setattr(server, "_run_tool", fake_run_tool)
    params = server.ApplycalInput(
        ms_path=str(ms), field="3C147", spw="2~9", gaintable=[str(ct)], workdir=str(wd)
    )
    asyncio.run(server.ms_applycal(params))
    assert captured["fn"] is applycal.run
    assert captured["kwargs"]["spw"] == "2~9"
