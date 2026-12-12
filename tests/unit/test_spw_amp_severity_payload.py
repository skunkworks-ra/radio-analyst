"""
Unit tests for the per-channel payload bound in tools/spw_amp_severity.py.

What these cover: _bound_per_chan_payload's decisions — when it truncates,
what it drops, what it leaves alone, what it records, and that it refuses a
malformed input instead of degrading. The dicts are hand-built, so they test
the bounding logic only.

What they do NOT cover: that the real run() builds per_spw in this shape, or
the measurement itself. Those need a real MS; ms_spw_amp_severity has no
integration coverage.
"""

from __future__ import annotations

import json

import pytest

from ms_inspect.tools.spw_amp_severity import _bound_per_chan_payload


def _data(n_spw: int, n_chan: int) -> dict:
    """A payload in the shape run() builds, with the fields that must survive."""
    return {
        "datacolumn": "CORRECTED_DATA",
        "n_spw": n_spw,
        "per_spw": [
            {
                "spw_id": s,
                "n_channels": n_chan,
                "band_floor": {"value": 0.5 + s, "flag": "COMPLETE"},
                "severity": 1.0 + s,
                "estimated_discardable_frac": {"value": 0.01, "flag": "COMPLETE"},
                "per_chan": [{"chan": c, "median": 0.5} for c in range(n_chan)],
            }
            for s in range(n_spw)
        ],
    }


class TestUnderTheBound:
    def test_nothing_dropped_and_no_sidecar_written(self, tmp_path):
        sidecar = tmp_path / "out.json"
        warnings: list[str] = []
        data = _bound_per_chan_payload(
            _data(2, 10), max_per_chan_records=100, sidecar_path=str(sidecar), warnings=warnings
        )

        assert data["per_chan_truncated"]["value"] is False
        assert data["n_per_chan_records"] == 20
        assert all(len(e["per_chan"]) == 10 for e in data["per_spw"])
        assert "detail_path" not in data
        assert warnings == []
        # A read-only tool must not write next to the caller's MS for nothing.
        assert not sidecar.exists()

    def test_zero_disables_the_bound(self, tmp_path):
        sidecar = tmp_path / "out.json"
        data = _bound_per_chan_payload(
            _data(4, 5000), max_per_chan_records=0, sidecar_path=str(sidecar), warnings=[]
        )

        assert data["per_chan_truncated"]["value"] is False
        assert all("per_chan" in e for e in data["per_spw"])
        assert not sidecar.exists()


class TestOverTheBound:
    def test_per_chan_dropped_from_every_spw(self, tmp_path):
        sidecar = tmp_path / "out.json"
        data = _bound_per_chan_payload(
            _data(3, 1000), max_per_chan_records=100, sidecar_path=str(sidecar), warnings=[]
        )

        assert all("per_chan" not in e for e in data["per_spw"])
        # All-or-nothing: no SpW keeps a partial spectrum.
        assert all(e["n_per_chan_omitted"] == 1000 for e in data["per_spw"])

    def test_top_elevated_chans_exposes_robust_sigma(self, tmp_path):
        sidecar = tmp_path / "out_rs.json"
        payload = {
            "datacolumn": "CORRECTED_DATA",
            "n_spw": 1,
            "per_spw": [
                {
                    "spw_id": 0,
                    "n_channels": 200,
                    "band_floor": {"value": 0.5, "flag": "COMPLETE"},
                    "elevation_threshold": 1.0,
                    "severity": 3.5,
                    "estimated_discardable_frac": {"value": 0.1, "flag": "COMPLETE"},
                    "per_chan": [
                        {
                            "chan": c,
                            "freq_mhz": 1500.0 + c,
                            "median": 4.2 if c == 7 else 0.5,
                            "robust_sigma": 0.85 if c == 7 else 0.05,
                            "discardable_frac": 0.25 if c == 7 else 0.0,
                        }
                        for c in range(200)
                    ],
                }
            ],
        }
        data = _bound_per_chan_payload(
            payload, max_per_chan_records=50, sidecar_path=str(sidecar), warnings=[]
        )
        top = data["per_spw"][0]["top_elevated_chans"]
        assert top[0] == {
            "chan": 7,
            "freq_ghz": 1.507,
            "median": 4.2,
            "robust_sigma": 0.85,
            "discardable_frac": 0.25,
        }

    def test_per_spw_aggregates_are_never_capped(self, tmp_path):
        """These are what 13-postcal-rfi-flagging.md consumes."""
        sidecar = tmp_path / "out.json"
        data = _bound_per_chan_payload(
            _data(3, 1000), max_per_chan_records=100, sidecar_path=str(sidecar), warnings=[]
        )

        assert len(data["per_spw"]) == 3
        for s, entry in enumerate(data["per_spw"]):
            assert entry["spw_id"] == s
            assert entry["band_floor"]["value"] == 0.5 + s
            assert entry["severity"] == 1.0 + s
            assert entry["estimated_discardable_frac"]["value"] == 0.01

    def test_truncation_is_visible(self, tmp_path):
        sidecar = tmp_path / "out.json"
        data = _bound_per_chan_payload(
            _data(3, 1000), max_per_chan_records=100, sidecar_path=str(sidecar), warnings=[]
        )

        trunc = data["per_chan_truncated"]
        assert trunc["value"] is True
        assert trunc["flag"] == "PARTIAL"
        assert "3000" in trunc["note"]  # the count dropped
        assert data["n_per_chan_records_dropped"] == 3000
        assert data["detail_path"]["value"] == str(sidecar)
        assert "detail_path" in data["detail_note"]
        assert "max_per_chan_records=0" not in data["detail_note"]

    def test_sidecar_holds_the_full_detail(self, tmp_path):
        sidecar = tmp_path / "out.json"
        _bound_per_chan_payload(
            _data(3, 1000), max_per_chan_records=100, sidecar_path=str(sidecar), warnings=[]
        )

        written = json.loads(sidecar.read_text())
        assert len(written["per_spw"]) == 3
        assert all(len(e["per_chan"]) == 1000 for e in written["per_spw"])

    def test_unwritable_sidecar_still_truncates_and_says_so(self, tmp_path):
        bad = tmp_path / "no-such-dir" / "out.json"
        warnings: list[str] = []
        data = _bound_per_chan_payload(
            _data(3, 1000), max_per_chan_records=100, sidecar_path=str(bad), warnings=warnings
        )

        assert data["per_chan_truncated"]["value"] is True
        assert data["detail_path"]["flag"] == "UNAVAILABLE"
        assert any("Could not write per-channel sidecar" in w for w in warnings)
        assert all("max_per_chan_records=0" not in w for w in warnings)
        assert "workdir" in data["detail_note"]
        assert "max_per_chan_records=0" not in data["detail_note"]


class TestMalformedInputRaises:
    """A missing key must not degrade to a count of zero."""

    def test_missing_per_spw(self, tmp_path):
        with pytest.raises(KeyError, match="per_spw"):
            _bound_per_chan_payload({"datacolumn": "DATA"}, 100, str(tmp_path / "o.json"), [])

    def test_entry_without_per_chan(self, tmp_path):
        data = _data(2, 10)
        del data["per_spw"][1]["per_chan"]

        with pytest.raises(KeyError, match="spw_id=1"):
            _bound_per_chan_payload(data, 100, str(tmp_path / "o.json"), [])

    def test_per_chan_wrong_type(self, tmp_path):
        data = _data(1, 10)
        data["per_spw"][0]["per_chan"] = {"chan": 0}

        with pytest.raises(KeyError, match="per_chan"):
            _bound_per_chan_payload(data, 100, str(tmp_path / "o.json"), [])


class TestDefaultOffload:
    """Default include_per_chan=False offloads small spectra while honoring 0 = unlimited."""

    def test_force_offload_drops_per_chan_under_max_records(self, tmp_path):
        sidecar = tmp_path / "spw_amp_severity.json"
        payload = _data(2, 10)
        for entry in payload["per_spw"]:
            entry["elevation_threshold"] = 1.5
        data = _bound_per_chan_payload(
            payload,
            max_per_chan_records=128,
            sidecar_path=str(sidecar),
            warnings=[],
            force_offload=True,
        )
        assert data["per_chan_truncated"]["value"] is True
        assert data["per_chan_truncated"]["flag"] == "PARTIAL"
        assert "include_per_chan=False" in data["per_chan_truncated"]["note"]
        assert all("per_chan" not in e for e in data["per_spw"])
        assert all(e["n_per_chan_omitted"] == 10 for e in data["per_spw"])
        assert all("top_elevated_chans" in e for e in data["per_spw"])
        assert sidecar.is_file()

    def test_zero_unlimited_overrides_force_offload(self, tmp_path):
        sidecar = tmp_path / "spw_amp_severity.json"
        data = _bound_per_chan_payload(
            _data(2, 10),
            max_per_chan_records=0,
            sidecar_path=str(sidecar),
            warnings=[],
            force_offload=True,
        )
        assert data["per_chan_truncated"]["value"] is False
        assert all(len(e["per_chan"]) == 10 for e in data["per_spw"])
        assert not sidecar.exists()
