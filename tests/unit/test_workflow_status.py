"""
Unit tests for tools/workflow_status.py.

What these cover: the branch between "this stage has not happened yet" and
"the probe for this stage failed", and the split between the stage log (what
COMPLETED, as history) and the MS probes (what is TRUE NOW). Fake MS directory
trees and a patched open_table. No CASA is involved.

The old version of this docstring said the tests did not cover "whether the
filesystem heuristics for priorcals, caltables and images match what the
ms_modify tools really write". They did not match — the tool held a hardcoded
list of caltable NAMES while those paths are arguments the caller chooses —
and that was the defect. The heuristics are gone; state comes from
stage_log.jsonl, which the tools write themselves.

What these still do NOT cover: whether open_table raises on a real locked or
corrupt CASA table. That needs a real MS.
"""

from __future__ import annotations

import pytest

from ms_inspect.tools import workflow_status


@pytest.fixture
def fake_ms(tmp_path):
    """A directory that passes validate_ms_path, with no STATE subtable."""
    ms = tmp_path / "fake.ms"
    ms.mkdir()
    (ms / "table.info").write_text("Type = Measurement Set\n")
    workdir = tmp_path / "work"
    workdir.mkdir()
    return ms, workdir


_REAL_PROBE = workflow_status._probe_target_fields


@pytest.fixture(autouse=True)
def _target_fields(monkeypatch):
    """Fake MSes have no FIELD table for msmd: one calibrator and one target, 'T'."""
    monkeypatch.setattr(
        workflow_status, "_probe_target_fields", lambda _ms: (["J1331+3030", "T"], {1}, None, None)
    )


def _run(ms, workdir, stokes="I"):
    return workflow_status.run(str(ms), str(workdir), stokes)


class _Raiser:
    """Stand-in for open_table that fails the way a locked table would."""

    def __init__(self, exc):
        self._exc = exc

    def __call__(self, *_args, **_kwargs):
        raise self._exc


def test_absent_state_subtable_is_not_populated_not_unavailable(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    # MAIN opens fine and has no CORRECTED_DATA.
    monkeypatch.setattr(workflow_status, "open_table", _fake_main_table(colnames=["DATA"]))

    result = _run(ms, workdir)
    intents = result["data"]["intents_populated"]

    assert intents["value"] is False
    assert intents["flag"] == "COMPLETE"
    assert result["data"]["next_recommended_step"] == "set_intents"


def test_unreadable_state_subtable_yields_unavailable_not_incomplete(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()  # exists, so absence is not the explanation
    monkeypatch.setattr(
        workflow_status, "open_table", _Raiser(RuntimeError("table is locked by another process"))
    )

    result = _run(ms, workdir)
    intents = result["data"]["intents_populated"]

    assert intents["flag"] == "UNAVAILABLE"
    assert intents["value"] is None
    assert "locked" in intents["note"]
    # The critical assertion: a failed probe must not be reported as
    # "intents not set", which would recommend re-running set_intents.
    assert result["data"]["next_recommended_step"] == "probe_failed_intents"
    assert any("STATE subtable exists but could not be read" in w for w in result["warnings"])


def test_unreadable_main_table_yields_unavailable_corrected(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    # Advance past every earlier stage via the stage log, so the derivation
    # actually reaches the CORRECTED_DATA branch instead of stopping before it.
    _log(workdir, "set_intents", "preflag", "priorcals", "initial_bandpass")
    cal_ms = workdir / "calibrators.ms"
    cal_ms.mkdir()
    (cal_ms / "table.info").write_text("Type = Measurement Set\n")

    def _open(path, *_args, **_kwargs):
        if path.endswith("/STATE"):
            return _table(nrows=3, colnames=[])
        raise RuntimeError("permission denied")

    monkeypatch.setattr(workflow_status, "open_table", _open)

    result = _run(ms, workdir)
    corrected = result["data"]["corrected_populated_calibrators"]

    assert corrected["flag"] == "UNAVAILABLE"
    assert corrected["value"] is None
    assert "permission denied" in corrected["note"]
    assert result["data"]["next_recommended_step"] == "probe_failed_corrected_calibrators"
    assert result["completeness_summary"] == "UNAVAILABLE"


def test_present_corrected_column_reads_true(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    monkeypatch.setattr(
        workflow_status,
        "open_table",
        _fake_main_table(colnames=["DATA", "CORRECTED_DATA"]),
    )

    result = _run(ms, workdir)
    corrected = result["data"]["corrected_populated_target"]

    assert corrected["value"] is True
    assert corrected["flag"] == "COMPLETE"


def _log(workdir, *stages, product="/w/thing", measurement=None):
    """Append a completed line per stage, the way a generated script does."""
    import json

    from ms_inspect.util.stage_log import STAGE_LOG_NAME

    with open(workdir / STAGE_LOG_NAME, "a") as fh:
        for stage in stages:
            entry = {
                "stage": stage,
                "product": product,
                "at": "2026-09-02T00:00:00Z",
                "exists": True,
            }
            if measurement is not None:
                entry["measurement"] = measurement
            fh.write(json.dumps(entry) + "\n")


# --- helpers -----------------------------------------------------------------


class _FakeTable:
    def __init__(self, nrows, colnames):
        self._nrows = nrows
        self._colnames = colnames

    def nrows(self):
        return self._nrows

    def colnames(self):
        return self._colnames

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _table(nrows=0, colnames=()):
    return _FakeTable(nrows, list(colnames))


def _fake_main_table(colnames):
    def _open(_path, *_args, **_kwargs):
        return _table(nrows=0, colnames=colnames)

    return _open


# ---------------------------------------------------------------------------
# Stage completion from the log, not from a fixed set of caltable names
# ---------------------------------------------------------------------------


def test_caller_chosen_caltable_names_are_recognised(fake_ms, monkeypatch):
    """Caltable paths are arguments with no default, so no fixed name list
    can be right — completion must come from the stage log, by stage name."""
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    monkeypatch.setattr(
        workflow_status, "open_table", _fake_main_table(colnames=["DATA", "CORRECTED_DATA"])
    )
    _log(workdir, "set_intents", "preflag", "priorcals", "initial_bandpass", "initial_rflag")
    for stage, product in (
        ("gaincal", "/w/delay.K"),
        ("gaincal", "/w/gain.g"),
        ("bandpass", "/w/bandpass.b"),
        ("fluxscale", "/w/flux.fluxscale"),
    ):
        _log(workdir, stage, product=product)

    result = _run(ms, workdir)
    assert result["data"]["final_solves_completed"] == ["gaincal", "bandpass", "fluxscale"]
    assert result["data"]["next_recommended_step"] != "delay_bandpass_gain"


def test_corrected_is_reported_for_both_measurement_sets(fake_ms, monkeypatch):
    """Calibration runs on calibrators.ms; the target applycal writes CORRECTED
    to the MS this tool is given. Both must be reported, never merged."""
    ms, workdir = fake_ms
    cal_ms = workdir / "calibrators.ms"
    cal_ms.mkdir()
    (cal_ms / "table.info").write_text("Type = Measurement Set\n")

    def _open(path, *_args, **_kwargs):
        if path.endswith("/STATE"):
            return _table(nrows=3, colnames=[])
        if "calibrators.ms" in path:
            return _table(colnames=["DATA", "CORRECTED_DATA"])
        return _table(colnames=["DATA"])

    (ms / "STATE").mkdir()
    monkeypatch.setattr(workflow_status, "open_table", _open)
    _log(workdir, "set_intents", "preflag", "priorcals", "initial_bandpass", "initial_rflag")

    result = _run(ms, workdir)
    assert result["data"]["corrected_populated_calibrators"]["value"] is True
    assert result["data"]["corrected_populated_target"]["value"] is False


def test_final_solves_advance_once_corrected_and_flagged(fake_ms, monkeypatch):
    """With CORRECTED on the calibrators and the initial rflag recorded, the
    tool must recommend the final solves, not repeat the prior stage."""
    ms, workdir = fake_ms
    cal_ms = workdir / "calibrators.ms"
    cal_ms.mkdir()
    (cal_ms / "table.info").write_text("Type = Measurement Set\n")
    (ms / "STATE").mkdir()

    def _open(path, *_args, **_kwargs):
        if path.endswith("/STATE"):
            return _table(nrows=3, colnames=[])
        if "calibrators.ms" in path:
            return _table(colnames=["DATA", "CORRECTED_DATA"])
        return _table(colnames=["DATA"])

    monkeypatch.setattr(workflow_status, "open_table", _open)
    _log(workdir, "set_intents", "preflag", "priorcals", "initial_bandpass", "initial_rflag")

    res = _run(ms, workdir)
    assert res["data"]["next_recommended_step"] == "delay_bandpass_gain"
    assert res["data"]["missing_precal_steps"] == []


def test_precal_missing_steps_track_setjy_initial_bandpass_and_initial_rflag(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    cal_ms = workdir / "calibrators.ms"
    cal_ms.mkdir()
    (cal_ms / "table.info").write_text("Type = Measurement Set\n")
    (ms / "STATE").mkdir()

    def _open(path, *_args, **_kwargs):
        if path.endswith("/STATE"):
            return _table(nrows=3, colnames=[])
        return _table(colnames=["DATA"])

    monkeypatch.setattr(workflow_status, "open_table", _open)
    _log(workdir, "set_intents", "preflag", "priorcals")
    r1 = _run(ms, workdir)["data"]
    assert r1["next_recommended_step"] == "setjy"
    assert r1["missing_precal_steps"] == ["setjy", "initial_bandpass", "initial_rflag"]

    _log(workdir, "setjy")
    r2 = _run(ms, workdir)["data"]
    assert r2["next_recommended_step"] == "initial_bandpass"
    assert r2["missing_precal_steps"] == ["initial_bandpass", "initial_rflag"]


# ---------------------------------------------------------------------------
# Log vs. live state
# ---------------------------------------------------------------------------


def test_no_stage_log_reads_as_nothing_done_and_says_so(fake_ms, monkeypatch):
    """Deliberate, and not backward compatible: a workdir written before the
    stage log existed cannot be resumed. The warning is what makes that
    visible rather than silently wrong."""
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    monkeypatch.setattr(workflow_status, "open_table", _fake_main_table(colnames=["DATA"]))

    result = _run(ms, workdir)
    assert result["data"]["stage_log_present"]["value"] is False
    assert result["data"]["stages_completed"] == []
    assert any("stage_log.jsonl" in w for w in result["warnings"])


def test_a_stage_recorded_only_as_failed_does_not_count(fake_ms, monkeypatch):
    """The failure line is the record OF the failure, not of the stage."""
    import json

    from ms_inspect.util.stage_log import STAGE_LOG_NAME

    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    monkeypatch.setattr(workflow_status, "open_table", _fake_main_table(colnames=["DATA"]))
    _log(workdir, "set_intents")
    (workdir / STAGE_LOG_NAME).open("a").write(
        json.dumps(
            {
                "stage": "preflag",
                "product": "/w/calibrators.ms",
                "exists": False,
                "error": "product not found",
            }
        )
        + "\n"
    )

    result = _run(ms, workdir)
    assert "preflag" not in result["data"]["stages_completed"]
    assert result["data"]["next_recommended_step"] == "apply_preflag"


def test_disagreement_between_log_and_ms_is_reported_not_resolved(fake_ms, monkeypatch):
    """A stage recorded complete whose product is gone from the MS is a real
    event. The tool says so instead of picking a winner."""
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    monkeypatch.setattr(workflow_status, "open_table", _fake_main_table(colnames=["DATA"]))
    _log(
        workdir,
        "set_intents",
        "preflag",
        "priorcals",
        "initial_bandpass",
        "initial_rflag",
        "gaincal",
        "bandpass",
        "fluxscale",
        "applycal",
    )

    result = _run(ms, workdir)
    assert any(
        "recorded complete in the stage log, but CORRECTED_DATA is not" in w
        for w in result["warnings"]
    )


def test_products_recorded_reports_the_paths_the_run_actually_used(fake_ms, monkeypatch):
    """The names are data now, so the tool can report them instead of assuming."""
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    monkeypatch.setattr(workflow_status, "open_table", _fake_main_table(colnames=["DATA"]))
    _log(workdir, "gaincal", product="/w/delay.K")
    _log(workdir, "gaincal", product="/w/gain.g")

    assert _run(ms, workdir)["data"]["products_recorded"]["gaincal"] == [
        "/w/delay.K",
        "/w/gain.g",
    ]


# ---------------------------------------------------------------------------
# stokes='IQUV': the same presence rule, two more steps
# ---------------------------------------------------------------------------


def _stokes_i_done(ms, workdir, monkeypatch):
    """A workdir where the Stokes I chain has reached first_image."""
    (ms / "STATE").mkdir()
    cal_ms = workdir / "calibrators.ms"
    cal_ms.mkdir()
    (cal_ms / "table.info").write_text("Type = Measurement Set\n")
    monkeypatch.setattr(
        workflow_status, "open_table", _fake_main_table(colnames=["DATA", "CORRECTED_DATA"])
    )
    _log(workdir, "set_intents", "preflag", "priorcals", "initial_bandpass", "initial_rflag")
    _log(workdir, "gaincal", product="/w/delay.K", measurement={"gaintype": "K"})
    _log(workdir, "bandpass", "fluxscale")
    # calibrate's Stokes I apply on the target: parang is True by default, and
    # no pol table is in the gaintable.
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={"field": "T", "corrected_data": True, "parang": True, "pol_types": []},
    )


def _kcross(workdir):
    _log(workdir, "gaincal", product="/w/kcross.K", measurement={"gaintype": "KCROSS"})


def _dterms(workdir, poltype="Df"):
    _log(workdir, "polcal", product="/w/dterms.D", measurement={"poltype": poltype})


def _xf(workdir):
    _log(workdir, "polcal", product="/w/polangle.X", measurement={"poltype": "Xf"})


def _pol_apply(workdir, ms, pol_types=("Kcross", "Df", "Xf")):
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": "T",
            "corrected_data": True,
            "parang": True,
            "pol_types": list(pol_types),
        },
    )


def test_stokes_i_chain_is_unchanged_and_says_which_stokes(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    data = _run(ms, workdir)["data"]
    assert data["next_recommended_step"] == "postcal_target_rfi"
    assert data["target_spectrum_checked"]["value"] is False
    assert data["stokes"] == "I"
    assert "polcal_solves_completed" not in data
    assert "pol_applied_target" not in data


def test_postcal_target_rfi_advances_to_first_image_only_after_applycal(fake_ms, monkeypatch):
    """Target spectrum check or rflag must happen on target MS AFTER applycal_target."""
    ms, workdir = fake_ms
    # Early rflag or DATA-only spw_amp_severity BEFORE applycal must not satisfy the gate.
    _log(workdir, "rflag", product=str(ms))
    _stokes_i_done(ms, workdir, monkeypatch)
    _log(workdir, "spw_amp_severity", product=str(ms), measurement={"datacolumn": "DATA"})
    _log(workdir, "postcal_flag", product=str(workdir / "calibrators.ms"))
    data = _run(ms, workdir)["data"]
    assert data["target_spectrum_checked"]["value"] is False
    assert data["next_recommended_step"] == "postcal_target_rfi"

    # CORRECTED_DATA spectrum check on target MS advances to first_image.
    _log(
        workdir,
        "spw_amp_severity",
        product=str(ms),
        measurement={"datacolumn": "CORRECTED_DATA", "field": "T"},
    )
    data2 = _run(ms, workdir)["data"]
    assert data2["target_spectrum_checked"]["value"] is True
    assert data2["next_recommended_step"] == "first_image"


def test_postcal_flag_or_rflag_on_target_also_advances_to_first_image(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    _log(workdir, "postcal_flag", product=str(ms), measurement={"field": "T"})
    data = _run(ms, workdir)["data"]
    assert data["target_spectrum_checked"]["value"] is True
    assert data["next_recommended_step"] == "first_image"


def test_stokes_i_apply_on_calibrators_ms_does_not_satisfy_target_even_with_scratch_col(
    fake_ms, monkeypatch
):
    """CASA applycal adds a scratch CORRECTED_DATA column before field selection;
    if selectvis then fails, calibrators.ms applycal + target scratch column must
    NOT report corrected_populated_target=True or advance to first_image."""
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    cal_ms = workdir / "calibrators.ms"
    cal_ms.mkdir()
    (cal_ms / "table.info").write_text("Type = Measurement Set\n")
    monkeypatch.setattr(
        workflow_status, "open_table", _fake_main_table(colnames=["DATA", "CORRECTED_DATA"])
    )
    _log(workdir, "set_intents", "preflag", "priorcals", "initial_bandpass", "initial_rflag")
    _log(workdir, "gaincal", product="/w/delay.K", measurement={"gaintype": "K"})
    _log(workdir, "bandpass", "fluxscale")
    _log(
        workdir,
        "applycal",
        product=str(cal_ms),
        measurement={
            "field": "J1331+3030",
            "corrected_data": True,
            "parang": True,
            "pol_types": [],
        },
    )
    res = _run(ms, workdir)
    data = res["data"]
    assert data["next_recommended_step"] == "applycal_target"
    assert data["corrected_populated_target"]["value"] is False
    assert data["corrected_populated_target"]["flag"] == "SUSPECT"
    assert any("no completed applycal entry" in w for w in res["warnings"])


def test_stokes_i_apply_matches_target_through_symlink(fake_ms, monkeypatch, tmp_path):
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    cal_ms = workdir / "calibrators.ms"
    cal_ms.mkdir()
    (cal_ms / "table.info").write_text("Type = Measurement Set\n")
    monkeypatch.setattr(
        workflow_status, "open_table", _fake_main_table(colnames=["DATA", "CORRECTED_DATA"])
    )
    _log(workdir, "set_intents", "preflag", "priorcals", "initial_bandpass", "initial_rflag")
    _log(workdir, "gaincal", product="/w/delay.K", measurement={"gaintype": "K"})
    _log(workdir, "bandpass", "fluxscale")
    link = tmp_path / "target_link.ms"
    link.symlink_to(ms)
    _log(
        workdir,
        "applycal",
        product=str(link),
        measurement={"field": "T", "corrected_data": True, "parang": True, "pol_types": []},
    )
    data = _run(ms, workdir)["data"]
    assert data["corrected_populated_target"]["value"] is True
    assert data["next_recommended_step"] == "postcal_target_rfi"


def test_iquv_with_no_pol_solve_asks_for_polcal(fake_ms, monkeypatch):
    """The Stokes I apply (parang True, no pol tables) must not satisfy it."""
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    data = _run(ms, workdir, "IQUV")["data"]
    assert data["next_recommended_step"] == "polcal"
    assert data["polcal_solves_completed"] == []
    assert data["pol_applied_target"]["value"] is False


def test_iquv_needs_kcross_dterms_and_xf(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    _kcross(workdir)
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "polcal"
    _dterms(workdir, "Df+QU")
    data = _run(ms, workdir, "IQUV")["data"]
    assert data["polcal_solves_completed"] == ["Kcross", "Df"]
    assert data["next_recommended_step"] == "polcal"


def test_iquv_with_solves_asks_for_the_pol_apply(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir, "Df+QU")
    _xf(workdir)
    data = _run(ms, workdir, "IQUV")["data"]
    assert data["polcal_solves_completed"] == ["Kcross", "Df", "Xf"]
    assert data["next_recommended_step"] == "applycal_pol_target"


def test_iquv_pol_apply_on_the_target_reaches_first_image(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir)
    _xf(workdir)
    _pol_apply(workdir, ms)
    data = _run(ms, workdir, "IQUV")["data"]
    assert data["pol_applied_target"]["value"] is True
    assert data["next_recommended_step"] == "postcal_target_rfi"
    _log(
        workdir,
        "spw_amp_severity",
        product=str(ms),
        measurement={"datacolumn": "CORRECTED_DATA", "field": "T"},
    )
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "first_image"


def test_iquv_pol_apply_on_calibrators_ms_does_not_count(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir)
    _xf(workdir)
    _pol_apply(workdir, workdir / "calibrators.ms")
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "applycal_pol_target"


def test_iquv_pol_apply_matches_the_target_through_a_symlink(fake_ms, monkeypatch, tmp_path):
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir)
    _xf(workdir)
    link = tmp_path / "link.ms"
    link.symlink_to(ms)
    _pol_apply(workdir, link)
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "postcal_target_rfi"


def test_iquv_apply_without_dterms_or_xf_table_does_not_count(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir)
    _xf(workdir)
    _pol_apply(workdir, ms, pol_types=("Kcross",))
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "applycal_pol_target"
    _pol_apply(workdir, ms, pol_types=("Kcross", "Df"))
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "applycal_pol_target"


def test_iquv_xf_is_required_in_solves_and_applycal(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir)
    _xf(workdir)
    _pol_apply(workdir, ms, pol_types=("Kcross", "Df", "Xf"))
    data = _run(ms, workdir, "IQUV")["data"]
    assert data["polcal_solves_completed"] == ["Kcross", "Df", "Xf"]
    assert data["next_recommended_step"] == "postcal_target_rfi"


def test_iquv_lines_without_the_solve_kind_do_not_count_and_warn(fake_ms, monkeypatch):
    """Lines written by an older tool carry no gaintype/poltype/pol_types."""
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    _log(workdir, "gaincal", product="/w/kcross.K")
    _log(workdir, "polcal", product="/w/dterms.D")
    result = _run(ms, workdir, "IQUV")
    assert result["data"]["polcal_solves_completed"] == []
    assert result["data"]["next_recommended_step"] == "polcal"
    assert any("do not record the solve kind" in w for w in result["warnings"])


def test_iquv_does_not_skip_an_earlier_missing_step(fake_ms, monkeypatch):
    """Pol steps sit after the target applycal; they never jump the chain."""
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    monkeypatch.setattr(workflow_status, "open_table", _fake_main_table(colnames=["DATA"]))
    _log(workdir, "set_intents")
    _kcross(workdir)
    _dterms(workdir)
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "apply_preflag"


def test_unknown_stokes_is_refused(fake_ms):
    from ms_inspect.exceptions import ComputationError

    ms, workdir = fake_ms
    with pytest.raises(ComputationError):
        _run(ms, workdir, "QU")


def test_iquv_plain_d_solve_is_not_a_dterm_solve(fake_ms, monkeypatch):
    """The apply side counts only Df VisCal types, so the solve side must too:
    otherwise a 'D' solve counts as done and its apply never does."""
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir, "D")
    data = _run(ms, workdir, "IQUV")["data"]
    assert data["polcal_solves_completed"] == ["Kcross"]
    assert data["next_recommended_step"] == "polcal"


def test_inplace_preflag_advances_through_precal_without_calibrators_ms_or_false_suspect(
    fake_ms, monkeypatch
):
    """When preflag ran with do_split=False, workflow_status does not demand calibrators.ms
    and does not flag in-place initial_bandpass CORRECTED_DATA as SUSPECT."""
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    colnames = ["DATA"]

    def _open(path, *_args, **_kwargs):
        if path.endswith("/STATE"):
            return _table(nrows=3, colnames=[])
        return _table(colnames=colnames)

    monkeypatch.setattr(workflow_status, "open_table", _open)
    _log(workdir, "set_intents")
    _log(
        workdir,
        "preflag",
        product=str(ms),
        measurement={"flagged_fraction": 0.1, "do_split": False},
    )

    r1 = _run(ms, workdir)
    assert r1["data"]["next_recommended_step"] == "generate_priorcals"
    assert "preflag" not in r1["data"]["missing_precal_steps"]
    assert not any("calibrators.ms is not present" in w for w in r1["warnings"])

    _log(workdir, "priorcals", product=str(workdir / "gain_curves.gc"))
    _log(workdir, "setjy", product=str(ms))
    _log(workdir, "initial_bandpass", product=str(ms))
    colnames.append("CORRECTED_DATA")

    r2 = _run(ms, workdir)
    assert r2["data"]["next_recommended_step"] == "apply_initial_rflag_then_applycal"
    assert r2["data"]["corrected_populated_target"]["value"] is False
    assert r2["data"]["corrected_populated_target"]["flag"] == "COMPLETE"
    assert r2["completeness_summary"] == "COMPLETE"

    _log(workdir, "initial_rflag", product=str(ms))
    r3 = _run(ms, workdir)
    assert r3["data"]["missing_precal_steps"] == []
    assert r3["data"]["next_recommended_step"] == "delay_bandpass_gain"
    assert r3["completeness_summary"] == "COMPLETE"


def test_inplace_preflag_reports_probe_failed_corrected_target_when_main_unreadable(
    fake_ms, monkeypatch
):
    """In-place precal must surface a failed target MAIN probe rather than falling through."""
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()

    def _open(path, *_args, **_kwargs):
        if path.endswith("/STATE"):
            return _table(nrows=3, colnames=[])
        raise RuntimeError("table lock held")

    monkeypatch.setattr(workflow_status, "open_table", _open)
    _log(workdir, "set_intents")
    _log(
        workdir,
        "preflag",
        product=str(ms),
        measurement={"flagged_fraction": 0.1, "do_split": False},
    )
    _log(workdir, "priorcals", product=str(workdir / "gain_curves.gc"))
    _log(workdir, "setjy", product=str(ms))
    _log(workdir, "initial_bandpass", product=str(ms))

    res = _run(ms, workdir)
    assert res["data"]["next_recommended_step"] == "probe_failed_corrected_target"
    assert res["data"]["corrected_populated_target"]["flag"] == "UNAVAILABLE"


# ---------------------------------------------------------------------------
# Target steps count by field (calibrator-only applies do not satisfy them)
# ---------------------------------------------------------------------------


def _solved(ms, workdir, monkeypatch):
    (ms / "STATE").mkdir()
    cal_ms = workdir / "calibrators.ms"
    cal_ms.mkdir()
    (cal_ms / "table.info").write_text("Type = Measurement Set\n")
    monkeypatch.setattr(
        workflow_status, "open_table", _fake_main_table(colnames=["DATA", "CORRECTED_DATA"])
    )
    _log(workdir, "set_intents", "preflag", "priorcals", "initial_bandpass", "initial_rflag")
    _log(workdir, "gaincal", product="/w/delay.K", measurement={"gaintype": "K"})
    _log(workdir, "bandpass", "fluxscale")


def _apply(workdir, ms, fld, pol_types=()):
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": fld,
            "corrected_data": True,
            "parang": True,
            "pol_types": list(pol_types),
        },
    )


def test_calibrator_only_applycal_on_full_ms_does_not_satisfy_target(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)
    _apply(workdir, ms, "J1331+3030")
    data = _run(ms, workdir)["data"]
    assert data["next_recommended_step"] == "applycal_target"
    assert data["target_applied_all_fields"]["value"] is False
    assert data["target_fields"]["value"] == ["T"]
    _apply(workdir, ms, "T")
    assert _run(ms, workdir)["data"]["next_recommended_step"] == "postcal_target_rfi"


def test_mosaic_target_needs_every_pointing_applied(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    monkeypatch.setattr(
        workflow_status,
        "_probe_target_fields",
        lambda _ms: (["CAL", "P1", "P2", "P3"], {1, 2, 3}, None, None),
    )
    _solved(ms, workdir, monkeypatch)
    _apply(workdir, ms, "P1,P2")
    assert _run(ms, workdir)["data"]["next_recommended_step"] == "applycal_target"
    _apply(workdir, ms, "3")
    assert _run(ms, workdir)["data"]["next_recommended_step"] == "postcal_target_rfi"


def test_empty_field_selection_covers_every_field(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)
    _apply(workdir, ms, "")
    assert _run(ms, workdir)["data"]["next_recommended_step"] == "postcal_target_rfi"


def test_unmatched_field_selection_does_not_count_and_warns(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)
    _apply(workdir, ms, "NOPE")
    res = _run(ms, workdir)
    assert res["data"]["next_recommended_step"] == "applycal_target"
    assert any("matches no field" in w for w in res["warnings"])


def test_target_field_probe_failure_stops_visibly(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    monkeypatch.setattr(
        workflow_status,
        "_probe_target_fields",
        lambda _ms: (None, None, "RuntimeError: locked", None),
    )
    _solved(ms, workdir, monkeypatch)
    _apply(workdir, ms, "T")
    res = _run(ms, workdir)
    assert res["data"]["next_recommended_step"] == "probe_failed_target_fields"
    assert res["data"]["target_fields"]["flag"] == "UNAVAILABLE"
    assert res["completeness_summary"] == "UNAVAILABLE"


def test_postcal_check_on_a_calibrator_field_does_not_satisfy_target(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)
    _apply(workdir, ms, "T")
    _log(
        workdir,
        "spw_amp_severity",
        product=str(ms),
        measurement={"datacolumn": "CORRECTED_DATA", "field": "J1331+3030"},
    )
    assert _run(ms, workdir)["data"]["next_recommended_step"] == "postcal_target_rfi"
    _log(workdir, "rflag", product=str(ms), measurement={"field": "T"})
    assert _run(ms, workdir)["data"]["next_recommended_step"] == "first_image"


def test_postcal_line_without_field_does_not_count_and_warns(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)
    _apply(workdir, ms, "T")
    _log(workdir, "rflag", product=str(ms), measurement={"flagged_fraction": 0.01})
    res = _run(ms, workdir)
    assert res["data"]["next_recommended_step"] == "postcal_target_rfi"
    assert any("do not record the field" in w for w in res["warnings"])


def test_iquv_pol_apply_on_calibrator_field_only_does_not_count(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)
    _apply(workdir, ms, "T")
    _kcross(workdir)
    _dterms(workdir)
    _xf(workdir)
    _apply(workdir, ms, "J1331+3030", pol_types=("Kcross", "Df", "Xf"))
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "applycal_pol_target"
    _apply(workdir, ms, "T", pol_types=("Kcross", "Df", "Xf"))
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "postcal_target_rfi"


def test_corrected_column_after_calibrator_only_apply_is_not_target_corrected(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)
    _apply(workdir, ms, "J1331+3030")
    corrected = _run(ms, workdir)["data"]["corrected_populated_target"]
    assert corrected["value"] is False
    assert corrected["flag"] == "PARTIAL"
    _apply(workdir, ms, "T")
    corrected = _run(ms, workdir)["data"]["corrected_populated_target"]
    assert corrected == {"value": True, "flag": "COMPLETE"} or (
        corrected["value"] is True and corrected["flag"] == "COMPLETE"
    )


def test_calibrator_reapply_after_postcal_does_not_reset_the_check(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)
    _apply(workdir, ms, "T")
    _log(workdir, "rflag", product=str(ms), measurement={"field": "T"})
    _apply(workdir, ms, "J1331+3030")
    assert _run(ms, workdir)["data"]["next_recommended_step"] == "first_image"
    # A new apply on the target does reset it.
    _apply(workdir, ms, "T")
    assert _run(ms, workdir)["data"]["next_recommended_step"] == "postcal_target_rfi"


def test_no_target_intent_fallback_is_tagged_inferred(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    monkeypatch.setattr(
        workflow_status,
        "_probe_target_fields",
        lambda _ms: (["A", "B"], {0, 1}, None, "no intent containing TARGET in the MS"),
    )
    _solved(ms, workdir, monkeypatch)
    data = _run(ms, workdir)["data"]
    assert data["target_fields"]["flag"] == "INFERRED"
    assert data["target_fields"]["value"] == ["A", "B"]


def test_probe_failure_marks_target_applied_unavailable(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    monkeypatch.setattr(
        workflow_status, "_probe_target_fields", lambda _ms: (None, None, "RuntimeError: x", None)
    )
    _solved(ms, workdir, monkeypatch)
    data = _run(ms, workdir)["data"]
    assert data["target_applied_all_fields"]["flag"] == "UNAVAILABLE"
    assert data["target_spectrum_checked"]["flag"] == "UNAVAILABLE"


def test_real_probe_reads_target_intent_from_a_casa_ms(real_ms_calibrated):
    """The fixture MS carries a TARGET intent on J1331+3030 only."""
    names, ids, err, note = _REAL_PROBE(real_ms_calibrated)
    assert err is None and note is None
    assert [names[i] for i in sorted(ids)] == ["J1331+3030"]


def test_initial_rflag_mode_reports_the_recorded_skip(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)
    assert _run(ms, workdir)["data"]["initial_rflag_mode"] == "flagged"
    _log(
        workdir,
        "initial_rflag",
        product=str(workdir / "calibrators.ms"),
        measurement={"mode": "skipped_no_model", "field": "J1331+3030"},
    )
    data = _run(ms, workdir)["data"]
    assert data["initial_rflag_mode"] == "skipped_no_model"
    assert "initial_rflag" not in data["missing_precal_steps"]


def test_single_calibrator_ms_advances_without_fluxscale_after_ap_gain(fake_ms, monkeypatch):
    """A single-calibrator MS has no transfer calibrator for fluxscale. It stays at
    delay_bandpass_gain through G0/K/B, then advances cleanly after gaincal(G, ap)."""
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    cal_ms = workdir / "calibrators.ms"
    cal_ms.mkdir()
    (cal_ms / "table.info").write_text("Type = Measurement Set\n")
    monkeypatch.setattr(
        workflow_status, "open_table", _fake_main_table(colnames=["DATA", "CORRECTED_DATA"])
    )
    _log(workdir, "set_intents", "preflag", "priorcals", "initial_bandpass", "initial_rflag")
    _log(
        workdir,
        "gaincal",
        product="/w/initial_phase.G0",
        measurement={"gaintype": "G", "calmode": "p"},
    )
    _log(workdir, "gaincal", product="/w/delay.K", measurement={"gaintype": "K", "calmode": "p"})
    _log(workdir, "bandpass", product="/w/bandpass.B")

    before_g = _run(ms, workdir)["data"]
    assert before_g["fluxscale_required"]["value"] is False
    assert before_g["next_recommended_step"] == "delay_bandpass_gain"

    _log(workdir, "gaincal", product="/w/gain.G", measurement={"gaintype": "G", "calmode": "ap"})
    after_g = _run(ms, workdir)["data"]
    assert after_g["fluxscale_required"]["value"] is False
    assert after_g["next_recommended_step"] == "applycal_target"

    _apply(workdir, ms, "T")
    assert _run(ms, workdir)["data"]["next_recommended_step"] == "postcal_target_rfi"
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "polcal"


def test_multi_calibrator_ms_still_requires_fluxscale(fake_ms, monkeypatch):
    """With 2+ calibrators, gaincal(G, ap) + bandpass without fluxscale stays at delay_bandpass_gain."""
    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    cal_ms = workdir / "calibrators.ms"
    cal_ms.mkdir()
    (cal_ms / "table.info").write_text("Type = Measurement Set\n")
    monkeypatch.setattr(
        workflow_status,
        "_probe_target_fields",
        lambda _ms: (["3C286", "J0319+4130", "3C391"], {2}, None, None),
    )
    monkeypatch.setattr(
        workflow_status, "open_table", _fake_main_table(colnames=["DATA", "CORRECTED_DATA"])
    )
    _log(workdir, "set_intents", "preflag", "priorcals", "initial_bandpass", "initial_rflag")
    _log(workdir, "gaincal", product="/w/gain.G", measurement={"gaintype": "G", "calmode": "ap"})
    _log(workdir, "bandpass", product="/w/bandpass.B")

    before_fs = _run(ms, workdir)["data"]
    assert before_fs["fluxscale_required"]["value"] is True
    assert before_fs["next_recommended_step"] == "delay_bandpass_gain"

    _log(workdir, "fluxscale", product="/w/gain.fluxscaled")
    after_fs = _run(ms, workdir)["data"]
    assert after_fs["next_recommended_step"] == "applycal_target"


def test_calonly_apply_and_flagmanager_restore_do_not_mark_target_complete(fake_ms, monkeypatch):
    """Interim applymode='calonly' must not advance past applycal_target, and
    flagmanager(mode='restore') must reset prior target applycal coverage."""
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)

    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": "T",
            "corrected_data": True,
            "parang": True,
            "applymode": "calonly",
            "pol_types": [],
        },
    )
    res_calonly = _run(ms, workdir)["data"]
    assert res_calonly["target_applied_all_fields"]["value"] is False
    assert res_calonly["next_recommended_step"] == "applycal_target"

    _apply(workdir, ms, "T")
    assert _run(ms, workdir)["data"]["next_recommended_step"] == "postcal_target_rfi"

    _log(
        workdir,
        "ms_casa_task:flagmanager",
        product=str(ms),
        measurement={
            "modifies_in_place": [str(ms)],
            "mode": "restore",
            "versionname": "applycal_1",
        },
    )
    res_restored = _run(ms, workdir)["data"]
    assert res_restored["target_applied_all_fields"]["value"] is False
    assert res_restored["next_recommended_step"] == "applycal_target"


def test_single_calibrator_duplicate_field_ids_and_failed_retry_invalidation(fake_ms, monkeypatch):
    """Duplicate FIELD_IDs sharing one calibrator name count as 1 calibrator, and
    a failed retry (exists=False) invalidates an earlier gain.G success."""
    import json

    from ms_inspect.util.stage_log import STAGE_LOG_NAME

    ms, workdir = fake_ms
    (ms / "STATE").mkdir()
    cal_ms = workdir / "calibrators.ms"
    cal_ms.mkdir()
    (cal_ms / "table.info").write_text("Type = Measurement Set\n")
    monkeypatch.setattr(
        workflow_status,
        "_probe_target_fields",
        lambda _ms: (["3C286", "3C286", "T"], {2}, None, None),
    )
    monkeypatch.setattr(
        workflow_status, "open_table", _fake_main_table(colnames=["DATA", "CORRECTED_DATA"])
    )
    _log(workdir, "set_intents", "preflag", "priorcals", "initial_bandpass", "initial_rflag")
    _log(workdir, "bandpass", product="/w/bandpass.B")
    _log(workdir, "gaincal", product="/w/gain.G", measurement={"gaintype": "G", "calmode": "ap"})

    r1 = _run(ms, workdir)["data"]
    assert r1["fluxscale_required"]["value"] is False
    assert r1["next_recommended_step"] == "applycal_target"

    # A later failed retry on /w/gain.G invalidates the earlier success.
    with open(workdir / STAGE_LOG_NAME, "a") as fh:
        fh.write(
            json.dumps(
                {
                    "stage": "gaincal",
                    "product": "/w/gain.G",
                    "exists": False,
                    "measurement": {"gaintype": "G", "calmode": "ap"},
                }
            )
            + "\n"
        )
    r2 = _run(ms, workdir)["data"]
    assert r2["next_recommended_step"] == "delay_bandpass_gain"


def test_reduction_log_drops_flagmanager_restore_and_rolled_back_applycal(tmp_path):
    """Replay must drop flagmanager(mode='restore') and the pre-restore applycal it rolled back."""
    import json

    from ms_create.reduction_log import load_effective_records
    from ms_inspect.util.stage_log import STAGE_LOG_NAME

    wd = tmp_path / "work"
    wd.mkdir()
    ms = tmp_path / "obs.ms"
    ms.mkdir()
    gt = wd / "gain.fluxscaled"
    gt.mkdir()

    entries = [
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "params": {"ms_path": str(ms), "field": "T", "gaintable": [str(gt)]},
            "measurement": {"field": "T", "applymode": "calflag"},
        },
        {
            "stage": "ms_casa_task:flagmanager",
            "product": str(ms),
            "exists": True,
            "params": {"vis": str(ms), "mode": "restore", "versionname": "applycal_1"},
            "measurement": {"modifies_in_place": [str(ms)], "mode": "restore"},
        },
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "params": {"ms_path": str(ms), "field": "T", "gaintable": [str(gt)]},
            "measurement": {"field": "T", "applymode": "calflag"},
        },
    ]
    (wd / STAGE_LOG_NAME).write_text("\n".join(json.dumps(e) for e in entries) + "\n")
    kept = load_effective_records(wd)
    assert [r["tool"] for r in kept] == ["ms_applycal"]


def test_reduction_log_wipes_attempt1_p4b_flag_data_on_preflag_retry(tmp_path):
    """A preflag retry restores before_preflag on {VIS}; Attempt 1's P4b flag_data({VIS})
    and flag_data({CAL_MS}) must both be wiped, while set_intents before Attempt 1 stays."""
    import json

    from ms_create.reduction_log import load_effective_records
    from ms_inspect.util.stage_log import STAGE_LOG_NAME

    wd = tmp_path / "work"
    wd.mkdir()
    ms = tmp_path / "obs.ms"
    ms.mkdir()
    cal = wd / "calibrators.ms"
    cal.mkdir()

    entries = [
        {
            "stage": "set_intents",
            "product": str(ms),
            "exists": True,
            "params": {"ms_path": str(ms)},
        },
        {
            "stage": "preflag",
            "product": str(ms),
            "exists": True,
            "params": {"ms_path": str(ms), "do_split": True},
        },
        {
            "stage": "preflag",
            "product": str(cal),
            "exists": True,
            "params": {"ms_path": str(ms), "do_split": True},
        },
        {
            "stage": "flag_data",
            "product": str(ms),
            "exists": True,
            "params": {"ms_path": str(ms), "antenna": "ea13"},
        },
        {
            "stage": "flag_data",
            "product": str(cal),
            "exists": True,
            "params": {"ms_path": str(cal), "antenna": "ea13"},
        },
        {
            "stage": "preflag",
            "product": str(ms),
            "exists": True,
            "params": {"ms_path": str(ms), "do_split": True},
        },
        {
            "stage": "preflag",
            "product": str(cal),
            "exists": True,
            "params": {"ms_path": str(ms), "do_split": True},
        },
        {
            "stage": "flag_data",
            "product": str(ms),
            "exists": True,
            "params": {"ms_path": str(ms), "antenna": "ea13"},
        },
        {
            "stage": "flag_data",
            "product": str(cal),
            "exists": True,
            "params": {"ms_path": str(cal), "antenna": "ea13"},
        },
    ]
    (wd / STAGE_LOG_NAME).write_text("\n".join(json.dumps(e) for e in entries) + "\n")
    kept = load_effective_records(wd)
    assert [r["tool"] for r in kept] == [
        "ms_set_intents",
        "ms_apply_preflag",
        "ms_flag_data",
        "ms_flag_data",
    ]


# ---------------------------------------------------------------------------
# Polarisation revocation, failed-retry invalidation, per-field postcal state,
# flagmanager versionname scoping, dual-intent calibrator count, 0-scan fallback
# ---------------------------------------------------------------------------


def _log_raw(workdir, entry: dict):
    import json

    from ms_inspect.util.stage_log import STAGE_LOG_NAME

    with open(workdir / STAGE_LOG_NAME, "a") as fh:
        fh.write(json.dumps(entry) + "\n")


def _restore_entry(ms, versionname=None, *, in_params=False, vis_only=False):
    entry: dict = {
        "stage": "ms_casa_task:flagmanager",
        "exists": True,
        "at": "2026-09-02T00:00:00Z",
    }
    if vis_only:
        entry["product"] = ""
        entry["params"] = {
            "task": "flagmanager",
            "params": {
                "vis": str(ms),
                "mode": "restore",
                **({"versionname": versionname} if versionname is not None else {}),
            },
        }
        entry["measurement"] = {"mode": "restore"}
    else:
        entry["product"] = str(ms)
        if in_params:
            entry["params"] = {
                "vis": str(ms),
                "mode": "restore",
                **({"versionname": versionname} if versionname is not None else {}),
            }
            entry["measurement"] = {"modifies_in_place": [str(ms)], "mode": "restore"}
        else:
            meas = {"modifies_in_place": [str(ms)], "mode": "restore"}
            if versionname is not None:
                meas["versionname"] = versionname
            entry["measurement"] = meas
    return entry


def test_pol_apply_revoked_by_non_pol_calonly_unkeyed_malformed_and_unreadable(
    fake_ms, monkeypatch
):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir)
    _xf(workdir)

    # Pol calonly alone must NOT grant pol_applied_target.
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": "T",
            "corrected_data": True,
            "applymode": "calonly",
            "pol_types": ["Kcross", "Df", "Xf"],
        },
    )
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is False

    # Full pol calflag grants coverage; calibrator-only non-pol apply must NOT revoke target.
    _pol_apply(workdir, ms)
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is True
    _apply(workdir, ms, "J1331+3030", pol_types=())
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is True

    # Failed applycal (corrected_data=False) neither grants nor revokes pol coverage.
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={"field": "T", "corrected_data": False, "pol_types": []},
    )
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is True

    # Subsequent non-pol calflag apply on target revokes pol_applied_target.
    _apply(workdir, ms, "T", pol_types=())
    d_revoked = _run(ms, workdir, "IQUV")["data"]
    assert d_revoked["pol_applied_target"]["value"] is False
    assert d_revoked["next_recommended_step"] == "applycal_pol_target"

    # Re-apply pol, then non-pol calonly overwrites CORRECTED_DATA -> revokes pol AND target.
    _pol_apply(workdir, ms)
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is True
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={"field": "T", "corrected_data": True, "applymode": "calonly", "pol_types": []},
    )
    d_calonly = _run(ms, workdir, "IQUV")["data"]
    assert d_calonly["pol_applied_target"]["value"] is False
    assert d_calonly["target_applied_all_fields"]["value"] is False
    assert d_calonly["next_recommended_step"] == "applycal_target"

    # Re-apply pol, then pol calonly also revokes prior pol calflag coverage.
    _pol_apply(workdir, ms)
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is True
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": "T",
            "corrected_data": True,
            "applymode": "calonly",
            "pol_types": ["Kcross", "Df", "Xf"],
        },
    )
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is False

    # Re-apply pol, then malformed string pol_types="Xf" must not iterate chars and revokes.
    _pol_apply(workdir, ms)
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={"field": "T", "corrected_data": True, "pol_types": "Xf"},
    )
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is False

    # Re-apply pol, then unkeyed applycal (missing pol_types) revokes and warns.
    _pol_apply(workdir, ms)
    _log(workdir, "applycal", product=str(ms), measurement={"field": "T", "corrected_data": True})
    res_unkeyed = _run(ms, workdir, "IQUV")
    assert res_unkeyed["data"]["pol_applied_target"]["value"] is False
    assert any("do not record the solve kind" in w for w in res_unkeyed["warnings"])

    # Re-apply pol, then non-pol applycal with unreadable field conservatively clears coverage.
    _pol_apply(workdir, ms)
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is True
    _apply(workdir, ms, "NOPE", pol_types=())
    res_unread = _run(ms, workdir, "IQUV")
    assert res_unread["data"]["pol_applied_target"]["value"] is False
    assert any("matches no field" in w for w in res_unread["warnings"])


def test_pol_apply_multi_target_partial_revocation_and_recovery(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    monkeypatch.setattr(
        workflow_status,
        "_probe_target_fields",
        lambda _ms: (["CAL", "T1", "T2"], {1, 2}, None, None),
    )
    _solved(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir)
    _xf(workdir)

    _apply(workdir, ms, "T1,T2", pol_types=("Kcross", "Df", "Xf"))
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is True

    # Non-pol applycal on T1 revokes T1 only; re-applying pol to T1 restores full coverage.
    _apply(workdir, ms, "T1", pol_types=())
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is False
    _apply(workdir, ms, "T1", pol_types=("Kcross", "Df", "Xf"))
    assert _run(ms, workdir, "IQUV")["data"]["pol_applied_target"]["value"] is True


def test_pol_solves_failed_retry_invalidates_only_failed_product_and_recovers(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _stokes_i_done(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir, "Df+QU")
    _xf(workdir)
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "applycal_pol_target"

    # Failed retry on dterms.D invalidates Df while keeping Kcross and Xf valid.
    _log_raw(
        workdir,
        {
            "stage": "polcal",
            "product": "/w/dterms.D",
            "exists": False,
            "measurement": {"poltype": "Df+QU"},
        },
    )
    d1 = _run(ms, workdir, "IQUV")["data"]
    assert d1["polcal_solves_completed"] == ["Kcross", "Xf"]
    assert d1["next_recommended_step"] == "polcal"

    # Failed retry on kcross.K invalidates Kcross as well.
    _log_raw(
        workdir,
        {
            "stage": "gaincal",
            "product": "/w/kcross.K",
            "exists": False,
            "measurement": {"gaintype": "KCROSS"},
        },
    )
    assert _run(ms, workdir, "IQUV")["data"]["polcal_solves_completed"] == ["Xf"]

    # Succeeding retries (including params fallback when measurement value is blank) restore solves.
    _log_raw(
        workdir,
        {
            "stage": "gaincal",
            "product": "/w/kcross.K",
            "exists": True,
            "params": {"gaintype": "KCROSS"},
            "measurement": {"gaintype": "   "},
        },
    )
    _dterms(workdir, "Df")
    d2 = _run(ms, workdir, "IQUV")["data"]
    assert d2["polcal_solves_completed"] == ["Kcross", "Df", "Xf"]
    assert d2["next_recommended_step"] == "applycal_pol_target"


def test_target_postcal_checked_per_field_interleaved_and_reapply_invalidation(
    fake_ms, monkeypatch
):
    from ms_inspect.util.workflow_state import target_postcal_checked

    ms, workdir = fake_ms
    names = ["CAL", "T1", "T2"]
    target_ids = {1, 2}
    monkeypatch.setattr(
        workflow_status,
        "_probe_target_fields",
        lambda _ms: (names, target_ids, None, None),
    )
    _solved(ms, workdir, monkeypatch)

    # Interleaved apply(T1) -> check(T1) -> apply(T2) -> check(T2) satisfies both fields.
    _apply(workdir, ms, "T1")
    _log(
        workdir,
        "spw_amp_severity",
        product=str(ms),
        measurement={"datacolumn": "CORRECTED_DATA", "field": "T1"},
    )
    _apply(workdir, ms, "T2")
    _log(
        workdir,
        "spw_amp_severity",
        product=str(ms),
        measurement={"datacolumn": "CORRECTED_DATA", "field": "T2"},
    )
    res_ok = _run(ms, workdir)["data"]
    assert res_ok["target_spectrum_checked"]["value"] is True
    assert res_ok["next_recommended_step"] == "first_image"

    # Re-applying T1 invalidates only T1 (T2 stays checked until T1 is re-checked).
    entries = [
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "measurement": {"field": "T1,T2"},
        },
        {
            "stage": "spw_amp_severity",
            "product": str(ms),
            "exists": True,
            "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T1"},
        },
        {"stage": "applycal", "product": str(ms), "exists": True, "measurement": {"field": "T1"}},
        {
            "stage": "spw_amp_severity",
            "product": str(ms),
            "exists": True,
            "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T2"},
        },
    ]
    assert target_postcal_checked(entries, ms.resolve(), names, target_ids) == (False, 0, True)
    entries.append(
        {
            "stage": "spw_amp_severity",
            "product": str(ms),
            "exists": True,
            "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T1"},
        }
    )
    assert target_postcal_checked(entries, ms.resolve(), names, target_ids) == (True, 0, True)


def test_target_postcal_checked_restore_calonly_failed_applycal_and_unkeyed_reset(
    fake_ms, monkeypatch
):
    from ms_inspect.util.workflow_state import target_postcal_checked

    ms, workdir = fake_ms
    ms_r = ms.resolve()
    names = ["CAL", "T1"]
    target_ids = {1}

    # applycal(T1) -> check(T1) -> applycal_1 restore -> (False, 0, False).
    entries_restore = [
        {"stage": "applycal", "product": str(ms), "exists": True, "measurement": {"field": "T1"}},
        {
            "stage": "spw_amp_severity",
            "product": str(ms),
            "exists": True,
            "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T1"},
        },
        _restore_entry(ms, "applycal_1"),
    ]
    assert target_postcal_checked(entries_restore, ms_r, names, target_ids) == (False, 0, False)

    # calonly alone (in measurement OR only in params) -> (False, 0, False).
    for calonly_entry in (
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "measurement": {"field": "T1", "applymode": "calonly"},
        },
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "params": {"applymode": "calonly"},
            "measurement": {"field": "T1"},
        },
    ):
        assert target_postcal_checked([calonly_entry], ms_r, names, target_ids) == (False, 0, False)

    # calflag(T1) -> check(T1) -> calonly(T1) -> (False, 0, True), and checking without a
    # fresh calflag still stays (False, 0, True).
    entries_calonly_after = [
        {"stage": "applycal", "product": str(ms), "exists": True, "measurement": {"field": "T1"}},
        {
            "stage": "spw_amp_severity",
            "product": str(ms),
            "exists": True,
            "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T1"},
        },
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "measurement": {"field": "T1", "applymode": "calonly"},
        },
    ]
    assert target_postcal_checked(entries_calonly_after, ms_r, names, target_ids) == (
        False,
        0,
        True,
    )
    entries_calonly_after.append(
        {
            "stage": "spw_amp_severity",
            "product": str(ms),
            "exists": True,
            "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T1"},
        }
    )
    assert target_postcal_checked(entries_calonly_after, ms_r, names, target_ids) == (
        False,
        0,
        True,
    )

    # calflag(T1) -> rflag(unkeyed) -> calonly(T1) -> calflag(T1) -> check(T1) resets unkeyed=0.
    entries_unkeyed_reset = [
        {"stage": "applycal", "product": str(ms), "exists": True, "measurement": {"field": "T1"}},
        {
            "stage": "rflag",
            "product": str(ms),
            "exists": True,
            "measurement": {"flagged_fraction": 0.1},
        },
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "measurement": {"field": "T1", "applymode": "calonly"},
        },
        {"stage": "applycal", "product": str(ms), "exists": True, "measurement": {"field": "T1"}},
        {
            "stage": "spw_amp_severity",
            "product": str(ms),
            "exists": True,
            "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T1"},
        },
    ]
    assert target_postcal_checked(entries_unkeyed_reset, ms_r, names, target_ids) == (
        True,
        0,
        True,
    )

    # applycal(T1, corrected_data=False) followed by applycal(CAL, corrected_data=True)
    # must NOT mark target_applied or any_apply=True.
    monkeypatch.setattr(
        workflow_status,
        "_probe_target_fields",
        lambda _ms: (names, target_ids, None, None),
    )
    _solved(ms, workdir, monkeypatch)
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={"field": "T1", "corrected_data": False, "pol_types": []},
    )
    _apply(workdir, ms, "CAL")
    res = _run(ms, workdir)["data"]
    assert res["target_applied_all_fields"]["value"] is False
    assert res["target_spectrum_checked"]["value"] is False
    assert res["next_recommended_step"] == "applycal_target"
    entries_failed = [
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "measurement": {"field": "T1", "corrected_data": False},
        },
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "measurement": {"field": "CAL", "corrected_data": True},
        },
    ]
    assert target_postcal_checked(entries_failed, ms_r, names, target_ids) == (False, 0, False)


def test_flagmanager_restore_versionname_scoping_and_boundaries(fake_ms, monkeypatch):
    from ms_inspect.util.workflow_state import (
        flagmanager_restore_kind,
        flagmanager_restore_version,
        is_postcal_flag_restore_version,
    )

    for v in (
        "before_rflag",
        "before_rflag_2",
        "BEFORE_RFLAG_3",
        "before_postcal_flag",
        "before_postcal_flag_2",
        "postcal_1",
        "postcal_rflag",
    ):
        assert is_postcal_flag_restore_version(v) is True, v

    for v in (
        "before_rflagging",
        "before_rflag_",
        "before_postcal_flag_",
        "postcal_",
        "before_initial_rflag",
        "before_initial_rflag_2",
        "applycal_1",
        "pre_selfcal",
        "before_preflag",
        "flagdata_1",
        "Original",
        "",
        "   ",
        None,
        123,
        "v1",
    ):
        assert is_postcal_flag_restore_version(v) is False, repr(v)

    ms, workdir = fake_ms
    ms_r = ms.resolve()
    # vis-only nested params entry matches target and handles non-string versionname safely.
    assert (
        flagmanager_restore_kind(_restore_entry(ms, "before_rflag_2", vis_only=True), ms_r)
        == "postcal"
    )
    assert flagmanager_restore_kind(_restore_entry(ms, 42, vis_only=True), ms_r) == "applycal"
    assert flagmanager_restore_version(_restore_entry(ms, 42, vis_only=True)) == ""

    # End-to-end: before_rflag restore preserves target_applied & pol_applied_target while
    # clearing target_spectrum_checked so workflow_status asks for postcal_target_rfi.
    _solved(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir)
    _xf(workdir)
    _pol_apply(workdir, ms)
    _log(workdir, "rflag", product=str(ms), measurement={"field": "T"})
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "first_image"

    _log_raw(workdir, _restore_entry(ms, "before_rflag_2", in_params=True))
    d_postcal_rb = _run(ms, workdir, "IQUV")["data"]
    assert d_postcal_rb["target_applied_all_fields"]["value"] is True
    assert d_postcal_rb["pol_applied_target"]["value"] is True
    assert d_postcal_rb["target_spectrum_checked"]["value"] is False
    assert d_postcal_rb["next_recommended_step"] == "postcal_target_rfi"

    # Re-verifying target spectrum advances cleanly back to first_image.
    _log(
        workdir,
        "spw_amp_severity",
        product=str(ms),
        measurement={"datacolumn": "CORRECTED_DATA", "field": "T"},
    )
    assert _run(ms, workdir, "IQUV")["data"]["next_recommended_step"] == "first_image"

    # Unknown / empty / pre-applycal restores invalidate target_applied and pol_applied_target.
    for bad_ver in ("before_initial_rflag", "", None, "applycal_1"):
        _pol_apply(workdir, ms)
        _log_raw(workdir, _restore_entry(ms, bad_ver))
        d_bad = _run(ms, workdir, "IQUV")["data"]
        assert d_bad["target_applied_all_fields"]["value"] is False
        assert d_bad["pol_applied_target"]["value"] is False
        assert d_bad["next_recommended_step"] == "applycal_target"


def test_probe_calibrator_count_dual_intent_and_unlabelled_with_mocked_msmd(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    (ms / "FIELD").mkdir()

    class _FakeMsmd:
        def __init__(self, fieldnames, scans_to_fields, field_intents):
            self._fieldnames = fieldnames
            self._scans = scans_to_fields
            self._intents = field_intents

        def fieldnames(self):
            return list(self._fieldnames)

        def scannumbers(self):
            return list(self._scans.keys())

        def fieldsforscan(self, scan):
            return list(self._scans[scan])

        def intentsforfield(self, fid):
            return list(self._intents.get(fid, []))

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    # 1. 2-cal do_split=False with dual-intent phase cal (CALIBRATE_PHASE + OBSERVE_TARGET).
    monkeypatch.setattr(
        workflow_status,
        "open_msmd",
        lambda _p: _FakeMsmd(
            ["3C286", "J1234", "SRC"],
            {1: [0], 2: [1], 3: [2]},
            {
                0: ["CALIBRATE_FLUX#ON_SOURCE"],
                1: ["CALIBRATE_PHASE#ON_SOURCE", "OBSERVE_TARGET#ON_SOURCE"],
                2: ["OBSERVE_TARGET#ON_SOURCE"],
            },
        ),
    )
    assert (
        workflow_status._probe_calibrator_count(
            ms,
            True,
            workdir / "calibrators.ms",
            False,
            True,
            ["3C286", "J1234", "SRC"],
            {1, 2},
            None,
        )
        == 2
    )

    # 2. 1-cal calibrator-as-target do_split=False (CALIBRATE_FLUX + OBSERVE_TARGET).
    monkeypatch.setattr(
        workflow_status,
        "open_msmd",
        lambda _p: _FakeMsmd(
            ["3C286"],
            {1: [0]},
            {0: ["CALIBRATE_FLUX#ON_SOURCE", "OBSERVE_TARGET#ON_SOURCE"]},
        ),
    )
    assert (
        workflow_status._probe_calibrator_count(
            ms, True, workdir / "calibrators.ms", False, True, ["3C286"], {0}, None
        )
        == 1
    )

    # 3. Unlabelled/UNSPECIFIED target + explicit cal under do_split=False excludes target,
    #    and technical-only dual-intent target (CALIBRATE_POINTING) + 0-scan setup field excluded.
    monkeypatch.setattr(
        workflow_status,
        "open_msmd",
        lambda _p: _FakeMsmd(
            ["3C286", "UNLABELED_T", "POINTING_T", "UNUSED_SETUP"],
            {1: [0], 2: [1], 3: [2]},
            {
                0: ["CALIBRATE_FLUX#ON_SOURCE"],
                1: ["UNSPECIFIED#UNSPECIFIED"],
                2: ["OBSERVE_TARGET#ON_SOURCE", "CALIBRATE_POINTING#ON_SOURCE"],
                3: ["CALIBRATE_PHASE#ON_SOURCE"],
            },
        ),
    )
    assert (
        workflow_status._probe_calibrator_count(
            ms,
            True,
            workdir / "calibrators.ms",
            False,
            True,
            ["3C286", "UNLABELED_T", "POINTING_T", "UNUSED_SETUP"],
            {1, 2},
            None,
        )
        == 1
    )

    # 4. All-UNSPECIFIED MS (target_fields_note set, no explicit cal intents) -> None.
    monkeypatch.setattr(
        workflow_status,
        "open_msmd",
        lambda _p: _FakeMsmd(
            ["A", "B"],
            {1: [0], 2: [1]},
            {0: ["UNSPECIFIED"], 1: ["UNSPECIFIED"]},
        ),
    )
    assert (
        workflow_status._probe_calibrator_count(
            ms,
            True,
            workdir / "calibrators.ms",
            False,
            True,
            ["A", "B"],
            {0, 1},
            "no intent containing TARGET in the MS",
        )
        is None
    )


def test_probe_target_fields_no_target_intent_uses_active_scans_and_falls_back_cleanly(
    monkeypatch,
):
    from ms_inspect.util import workflow_state

    class _FakeMsmd:
        def __init__(self, names, intents, fields_for_intent, scans, scan_fields, fail_scans=False):
            self._names = names
            self._intents = intents
            self._ffi = fields_for_intent
            self._scans = scans
            self._sf = scan_fields
            self._fail_scans = fail_scans

        def fieldnames(self):
            return list(self._names)

        def intents(self):
            return list(self._intents)

        def fieldsforintent(self, intent):
            return list(self._ffi.get(intent, []))

        def scannumbers(self):
            if self._fail_scans:
                raise RuntimeError("scannumbers unavailable")
            return list(self._scans)

        def fieldsforscan(self, scan):
            return list(self._sf.get(scan, []))

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    # 1. No TARGET intent + scans present -> restricts fallback to active scanned fields only.
    monkeypatch.setattr(
        workflow_state,
        "open_msmd",
        lambda _p: _FakeMsmd(
            ["CAL", "SRC", "SETUP_0SCAN_A", "SETUP_0SCAN_B"],
            ["UNSPECIFIED"],
            {},
            [1, 2],
            {1: [0], 2: [1]},
        ),
    )
    names, ids, err, note = workflow_state.probe_target_fields("/fake.ms")
    assert err is None
    assert names == ["CAL", "SRC", "SETUP_0SCAN_A", "SETUP_0SCAN_B"]
    assert ids == {0, 1}
    assert note and "active scanned" in note

    # 2. No TARGET intent + empty scans -> falls back to all fields.
    monkeypatch.setattr(
        workflow_state,
        "open_msmd",
        lambda _p: _FakeMsmd(["A", "B"], [], {}, [], {}),
    )
    names2, ids2, err2, note2 = workflow_state.probe_target_fields("/fake.ms")
    assert err2 is None and names2 == ["A", "B"] and ids2 == {0, 1} and note2 is not None

    # 3. No TARGET intent + scannumbers() raising -> degrades cleanly to all fields (no error).
    monkeypatch.setattr(
        workflow_state,
        "open_msmd",
        lambda _p: _FakeMsmd(["A", "B"], [], {}, [], {}, fail_scans=True),
    )
    names3, ids3, err3, note3 = workflow_state.probe_target_fields("/fake.ms")
    assert err3 is None and names3 == ["A", "B"] and ids3 == {0, 1} and note3 is not None

    # 4. Explicit TARGET intent bounds out-of-range field IDs cleanly.
    monkeypatch.setattr(
        workflow_state,
        "open_msmd",
        lambda _p: _FakeMsmd(
            ["CAL", "SRC"],
            ["OBSERVE_TARGET#ON_SOURCE"],
            {"OBSERVE_TARGET#ON_SOURCE": [1, 99]},
            [],
            {},
        ),
    )
    names4, ids4, err4, note4 = workflow_state.probe_target_fields("/fake.ms")
    assert err4 is None and note4 is None and names4 == ["CAL", "SRC"] and ids4 == {1}


# ---------------------------------------------------------------------------
# Partial-SPW state machine, observed-SPW probing, and per-(field, spw) checks
# ---------------------------------------------------------------------------


def test_spw_coverage_algebra_and_entry_spw_sel_malformed_handling():
    from ms_inspect.util.workflow_state import SpwCoverage, entry_spw_sel, parse_entry_spws

    empty = SpwCoverage.empty()
    full = SpwCoverage.all()
    assert empty.is_empty() and not empty.is_partial() and not empty.is_all_unrevoked()
    assert full.is_all_unrevoked() and not full.is_partial() and not full.is_empty()

    # Set union across disjoint SPW subsets.
    cov = empty.add({0, 1, 2}).add({3, 4})
    assert cov.is_partial()
    assert cov.uncovered({0, 1, 2, 3, 4}) == set()
    assert cov.uncovered({0, 1, 5}) == {5}

    # Co-finite revocation and recovery.
    rev = full.remove({0, 1})
    assert rev.is_partial() and not rev.is_all_unrevoked()
    assert rev.uncovered({0, 1, 2, 3}) == {0, 1}
    assert rev.add({0, 1}).is_all_unrevoked()
    assert rev.union_cov(SpwCoverage.of({0})).uncovered({0, 1, 2}) == {1}
    assert rev.intersect({0, 1, 2, 3}) == SpwCoverage.of({2, 3})

    # Legacy missing spw -> "", blank measurement falls back to params, non-str -> None.
    assert entry_spw_sel({"stage": "applycal", "measurement": {"field": "T"}}) == ""
    assert (
        entry_spw_sel(
            {
                "stage": "applycal",
                "measurement": {"field": "T", "spw": "   "},
                "params": {"spw": "2~9"},
            }
        )
        == "2~9"
    )
    assert (
        entry_spw_sel(
            {
                "stage": "applycal",
                "measurement": {"field": "T", "spw": "2~5"},
                "params": {"spw": "0~9"},
            }
        )
        == "2~5"
    )
    for bad in (42, True, {"spw": "0"}):
        assert entry_spw_sel({"stage": "applycal", "measurement": {"spw": bad}}) is None
        assert parse_entry_spws(None) == (False, None)
        assert parse_entry_spws(bad) == (False, None)

    # postcal_flag keep_spw / drop_spw handling.
    assert (
        entry_spw_sel({"stage": "postcal_flag", "params": {"keep_spw": "0~7", "drop_spw": "8~9"}})
        == "0~7,8~9"
    )
    assert (
        entry_spw_sel({"stage": "postcal_flag", "params": {"keep_spw": "", "drop_spw": "8~9"}})
        == ""
    )
    assert entry_spw_sel({"stage": "postcal_flag", "params": {"keep_spw": 7}}) is None

    # Channel syntax rejected for applycal, stripped for postcal stages.
    assert parse_entry_spws("0:5~58", allow_channels=False) == (False, None)
    assert parse_entry_spws("0:5~58", allow_channels=True) == (True, {0})
    assert parse_entry_spws("!0", allow_channels=True) == (False, None)


def test_probe_unflagged_field_spws_honors_flag_row_and_queries_per_ddid(monkeypatch):
    import numpy as np

    from ms_inspect.util import workflow_state

    queries: list[str] = []

    class _FakeSub:
        def __init__(self, flag, flag_row):
            self._flag = flag
            self._flag_row = flag_row

        def nrows(self):
            return self._flag.shape[-1] if self._flag.size else 0

        def getcol(self, col, startrow=0, nrow=-1):
            if col == "FLAG":
                return self._flag[:, :, startrow : startrow + nrow]
            if col == "FLAG_ROW":
                return self._flag_row[startrow : startrow + nrow]
            raise KeyError(col)

        def close(self):
            return True

    class _FakeMain:
        def colnames(self):
            return ["DATA", "FLAG", "FLAG_ROW"]

        def query(self, clause):
            queries.append(clause)
            # SPW 0 (dd 0): FLAG=False everywhere, but FLAG_ROW=True everywhere (fully flagged!)
            if "DATA_DESC_ID == 0" in clause:
                return _FakeSub(
                    np.zeros((2, 4, 3), dtype=bool),
                    np.ones(3, dtype=bool),
                )
            # SPW 1 (dd 1): 0 rows (reindex=False ghost)
            if "DATA_DESC_ID == 1" in clause:
                return _FakeSub(np.zeros((2, 4, 0), dtype=bool), np.zeros(0, dtype=bool))
            # SPW 2 has TWO DDIDs (dd 2 fully flagged with 2 corr, dd 3 live with 4 corr!)
            if "DATA_DESC_ID == 2" in clause:
                return _FakeSub(np.ones((2, 4, 2), dtype=bool), np.zeros(2, dtype=bool))
            if "DATA_DESC_ID == 3" in clause:
                fl = np.ones((4, 8, 2), dtype=bool)
                fl[0, 0, 1] = False
                return _FakeSub(fl, np.array([True, False], dtype=bool))
            return _FakeSub(np.zeros((2, 4, 0), dtype=bool), np.zeros(0, dtype=bool))

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _FakeDD:
        def getcol(self, col):
            assert col == "SPECTRAL_WINDOW_ID"
            return [0, 1, 2, 2]

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def _open(path, *_a, **_k):
        if path.endswith("/DATA_DESCRIPTION"):
            return _FakeDD()
        return _FakeMain()

    monkeypatch.setattr(workflow_state, "open_table", _open)
    live = workflow_state.probe_unflagged_field_spws("/fake.ms", {1: {0, 1, 2}})
    assert live == {1: {2}}
    # Verify per-DDID queries (never DATA_DESC_ID IN [...]) and !FLAG_ROW predicate.
    assert all("DATA_DESC_ID ==" in q and "!FLAG_ROW" in q for q in queries)
    assert all("DATA_DESC_ID IN" not in q for q in queries)

    # Graceful degradation when DATA_DESCRIPTION or MAIN raises.
    monkeypatch.setattr(
        workflow_state, "open_table", lambda *_a, **_k: (_ for _ in ()).throw(OSError("no casa"))
    )
    assert workflow_state.probe_unflagged_field_spws("/fake.ms", {1: {0, 1, 2}}) == {1: {0, 1, 2}}


def test_workflow_status_fast_path_skips_spw_probe_pre_applycal_and_full_spw(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    probe_calls = 0

    def _count_probe(*_a, **_k):
        nonlocal probe_calls
        probe_calls += 1
        return {1: set(range(16))}

    monkeypatch.setattr(workflow_status, "probe_field_observed_spws", _count_probe)
    _solved(ms, workdir, monkeypatch)

    # Pre-applycal: zero MAIN/SPW probes.
    assert _run(ms, workdir)["data"]["next_recommended_step"] == "applycal_target"
    assert probe_calls == 0

    # Full-SPW legacy applycal (no "spw" key): zero MAIN/SPW probes.
    _apply(workdir, ms, "T")
    res_full = _run(ms, workdir)["data"]
    assert res_full["target_applied_all_fields"]["value"] is True
    assert res_full["corrected_populated_target"]["value"] is True
    assert res_full["corrected_populated_target"]["flag"] == "COMPLETE"
    assert res_full["uncalibrated_target_spws"] == {}
    assert probe_calls == 0


def test_workflow_status_partial_spw_reindex_union_and_disjoint_revocation(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)

    # 1. Partial applycal(spw='2~9') against observed {0..15} MUST NOT report COMPLETE.
    monkeypatch.setattr(
        workflow_status, "probe_field_observed_spws", lambda _ms, _fids: {1: set(range(16))}
    )
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": "T",
            "spw": "2~9",
            "corrected_data": True,
            "parang": True,
            "pol_types": [],
        },
    )
    res_part = _run(ms, workdir)
    d_part = res_part["data"]
    assert d_part["target_applied_all_fields"]["value"] is False
    assert d_part["corrected_populated_target"]["value"] is False
    assert d_part["corrected_populated_target"]["flag"] == "PARTIAL"
    assert d_part["next_recommended_step"] == "applycal_target"
    assert d_part["uncalibrated_target_spws"] == {"T": [0, 1, 10, 11, 12, 13, 14, 15]}
    assert any(
        "Partial applycal SpW coverage" in w and "0~1,10~15" in w for w in res_part["warnings"]
    )

    # 2. On reindex=False / setup-SPW MS where target only has observed unflagged SPWs {2..9},
    #    the exact same applycal(spw='2~9') covers 100% of T's SPWs!
    monkeypatch.setattr(
        workflow_status, "probe_field_observed_spws", lambda _ms, _fids: {1: set(range(2, 10))}
    )
    res_reidx = _run(ms, workdir)
    d_reidx = res_reidx["data"]
    assert d_reidx["target_applied_all_fields"]["value"] is True
    assert d_reidx["corrected_populated_target"]["value"] is True
    assert d_reidx["corrected_populated_target"]["flag"] == "COMPLETE"
    assert d_reidx["uncalibrated_target_spws"] == {}
    assert d_reidx["next_recommended_step"] == "postcal_target_rfi"

    # 3. Back to observed {0..15}: union with applycal(spw='0~1,10~15') completes coverage!
    monkeypatch.setattr(
        workflow_status, "probe_field_observed_spws", lambda _ms, _fids: {1: set(range(16))}
    )
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": "T",
            "spw": "0~1,10~15",
            "corrected_data": True,
            "parang": True,
            "pol_types": [],
        },
    )
    d_union = _run(ms, workdir)["data"]
    assert d_union["target_applied_all_fields"]["value"] is True
    assert d_union["corrected_populated_target"]["value"] is True
    assert d_union["corrected_populated_target"]["flag"] == "COMPLETE"
    assert d_union["uncalibrated_target_spws"] == {}

    # 4. Disjoint-SPW calonly revokes ONLY 8~15, keeping 0~7 covered.
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": "T",
            "spw": "8~15",
            "corrected_data": True,
            "applymode": "calonly",
            "pol_types": [],
        },
    )
    d_calonly = _run(ms, workdir)["data"]
    assert d_calonly["target_applied_all_fields"]["value"] is False
    assert d_calonly["uncalibrated_target_spws"] == {"T": list(range(8, 16))}

    # Re-applying calflag on 8~15 restores full coverage.
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": "T",
            "spw": "8~15",
            "corrected_data": True,
            "applymode": "calflag",
            "pol_types": [],
        },
    )
    assert _run(ms, workdir)["data"]["target_applied_all_fields"]["value"] is True


def test_workflow_status_partial_pol_spw_and_disjoint_stokes_i_non_revocation(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    _solved(ms, workdir, monkeypatch)
    _kcross(workdir)
    _dterms(workdir)
    _xf(workdir)
    monkeypatch.setattr(
        workflow_status, "probe_field_observed_spws", lambda _ms, _fids: {1: set(range(16))}
    )

    # Stokes-I full applycal: zero pol SPWs applied -> pol_applied_target stays flag=COMPLETE.
    _apply(workdir, ms, "T", pol_types=())
    d0 = _run(ms, workdir, "IQUV")["data"]
    assert d0["pol_applied_target"]["value"] is False
    assert d0["pol_applied_target"]["flag"] == "COMPLETE"
    assert d0["uncalibrated_pol_target_spws"] == {}

    # Partial pol applycal(spw='2~9') -> PARTIAL flag, uncalibrated_pol_target_spws populated.
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": "T",
            "spw": "2~9",
            "corrected_data": True,
            "parang": True,
            "pol_types": ["Kcross", "Df", "Xf"],
        },
    )
    res1 = _run(ms, workdir, "IQUV")
    d1 = res1["data"]
    assert d1["pol_applied_target"]["value"] is False
    assert d1["pol_applied_target"]["flag"] == "PARTIAL"
    assert d1["next_recommended_step"] == "applycal_pol_target"
    assert d1["uncalibrated_pol_target_spws"] == {"T": [0, 1, 10, 11, 12, 13, 14, 15]}
    assert any("Partial polarization applycal SpW coverage" in w for w in res1["warnings"])

    # Disjoint-SPW Stokes-I applycal(spw='10~15', pol_types=[]) does NOT revoke 2~9 pol coverage.
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": "T",
            "spw": "10~15",
            "corrected_data": True,
            "parang": True,
            "pol_types": [],
        },
    )
    d2 = _run(ms, workdir, "IQUV")["data"]
    assert d2["uncalibrated_pol_target_spws"] == {"T": [0, 1, 10, 11, 12, 13, 14, 15]}

    # Completing pol applycal on remaining SPWs reaches postcal_target_rfi.
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={
            "field": "T",
            "spw": "0~1,10~15",
            "corrected_data": True,
            "parang": True,
            "pol_types": ["Kcross", "Df", "Xf"],
        },
    )
    d3 = _run(ms, workdir, "IQUV")["data"]
    assert d3["pol_applied_target"]["value"] is True
    assert d3["pol_applied_target"]["flag"] == "COMPLETE"
    assert d3["uncalibrated_pol_target_spws"] == {}
    assert d3["next_recommended_step"] == "postcal_target_rfi"


def test_workflow_status_mock_ms_unknown_spws_and_malformed_spw(fake_ms, monkeypatch):
    ms, workdir = fake_ms
    monkeypatch.setattr(
        workflow_status,
        "_probe_target_fields",
        lambda _ms: (["CAL", "T1", "T2"], {1, 2}, None, None),
    )
    monkeypatch.setattr(workflow_status, "probe_field_observed_spws", lambda _ms, _fids: None)
    _solved(ms, workdir, monkeypatch)

    # T1 has partial SPW '2~9', T2 has none applied -> never emits "only SpWs '' applied".
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={"field": "T1", "spw": "2~9", "corrected_data": True, "pol_types": []},
    )
    d = _run(ms, workdir)["data"]
    assert d["target_applied_all_fields"]["value"] is False
    assert d["uncalibrated_target_spws"]["T1"] == "unknown (only SpWs '2~9' applied)"
    assert d["uncalibrated_target_spws"]["T2"] == "all (none applied)"

    # Malformed non-string spw=42 never grants coverage and emits an unreadable-SpW warning.
    _log(
        workdir,
        "applycal",
        product=str(ms),
        measurement={"field": "T2", "spw": 42, "corrected_data": True, "pol_types": []},
    )
    res_bad = _run(ms, workdir)
    assert res_bad["data"]["target_applied_all_fields"]["value"] is False
    assert any("unreadable SpW selection" in w and "42" in w for w in res_bad["warnings"])


def test_target_postcal_checked_per_field_and_spw(fake_ms):
    from ms_inspect.util.workflow_state import target_postcal_checked

    ms, _workdir = fake_ms
    ms_r = ms.resolve()
    names = ["CAL", "T"]
    tids = {1}
    obs = {1: set(range(16))}

    # 1. Checking spw='2' alone after applycal(spw='0~15') does NOT mark all SPWs checked.
    entries = [
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "measurement": {"field": "T", "spw": "0~15"},
        },
        {
            "stage": "spw_amp_severity",
            "product": str(ms),
            "exists": True,
            "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T", "spw": "2"},
        },
    ]
    assert target_postcal_checked(entries, ms_r, names, tids, observed_spws_by_field=obs) == (
        False,
        0,
        True,
    )
    assert target_postcal_checked(entries, ms_r, names, tids) == (False, 0, True)

    # 2. Interleaved apply(0~7) -> check(0~7) -> apply(8~15) preserves 0~7 check!
    entries_inter = [
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "measurement": {"field": "T", "spw": "0~7"},
        },
        {
            "stage": "spw_amp_severity",
            "product": str(ms),
            "exists": True,
            "measurement": {"datacolumn": "CORRECTED_DATA", "field": "T", "spw": "0~7"},
        },
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "measurement": {"field": "T", "spw": "8~15"},
        },
    ]
    assert target_postcal_checked(entries_inter, ms_r, names, tids, observed_spws_by_field=obs) == (
        False,
        0,
        True,
    )
    # Checking ONLY 8~15 completes 0~15 because 0~7 stayed checked!
    entries_inter.append(
        {
            "stage": "rflag",
            "product": str(ms),
            "exists": True,
            "params": {"spw": "8~15:5~58"},
            "measurement": {"field": "T"},
        }
    )
    assert target_postcal_checked(entries_inter, ms_r, names, tids, observed_spws_by_field=obs) == (
        True,
        0,
        True,
    )

    # Re-applying 8~15 clears ONLY 8~15; postcal_flag(keep_spw='8~13', drop_spw='14~15') restores!
    entries_inter.append(
        {
            "stage": "applycal",
            "product": str(ms),
            "exists": True,
            "measurement": {"field": "T", "spw": "8~15"},
        }
    )
    assert target_postcal_checked(entries_inter, ms_r, names, tids, observed_spws_by_field=obs) == (
        False,
        0,
        True,
    )
    entries_inter.append(
        {
            "stage": "postcal_flag",
            "product": str(ms),
            "exists": True,
            "params": {"keep_spw": "8~13", "drop_spw": "14~15"},
            "measurement": {"field": "T"},
        }
    )
    assert target_postcal_checked(entries_inter, ms_r, names, tids, observed_spws_by_field=obs) == (
        True,
        0,
        True,
    )
