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
