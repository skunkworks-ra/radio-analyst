"""Unit tests for ms_record_stage_decision and audit_hook tool-call enrichment."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ms_create import audit_hook, server, stage_decision
from ms_inspect.exceptions import ComputationError

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestRecordStageDecisionTool:
    def test_writes_audit_hook_compatible_json(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()

        res = stage_decision.run(
            seq=2,
            stage="precal",
            attempt=1,
            workdir=str(wd),
            decision="next",
            deciding_metric="ms_workflow_status.next_recommended_step = delay_bandpass_gain",
            reason="All precal tables verified.",
            debug_directive=None,
            png_reviewed=None,
        )
        assert res["status"] == "ok"
        out_path = Path(res["data"]["record_path"]["value"])
        assert out_path == wd / "orchestrator" / "02_precal_try1.json"
        assert out_path.is_file()

        rec = json.loads(out_path.read_text())
        expected_keys = {
            "n",
            "stage",
            "attempt",
            "workdir",
            "prompt",
            "handoff",
            "checks",
            "decision",
            "deciding_metric",
            "reason",
            "debug_directive",
            "agent_id",
            "png_reviewed",
            "agent_usage",
        }
        assert set(rec.keys()) == expected_keys
        assert rec["n"] == 2
        assert rec["stage"] == "precal"
        assert rec["attempt"] == 1
        assert rec["workdir"] == str(wd.resolve())
        assert rec["decision"] == "next"
        assert rec["deciding_metric"] == (
            "ms_workflow_status.next_recommended_step = delay_bandpass_gain"
        )
        assert rec["reason"] == "All precal tables verified."
        assert rec["debug_directive"] is None
        assert rec["png_reviewed"] is None

    def test_pydantic_input_accepts_try_alias_and_attempt_name(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()

        by_try = server.RecordStageDecisionInput.model_validate(
            {
                "seq": 1,
                "stage": "inspect",
                "try": 1,
                "workdir": str(wd),
                "decision": "next",
                "deciding_metric": "ms_field_list.n_fields = 9",
                "reason": "Inspect handoff checked.",
            }
        )
        assert by_try.attempt == 1

        by_attempt = server.RecordStageDecisionInput.model_validate(
            {
                "seq": 1,
                "stage": "inspect",
                "attempt": 2,
                "workdir": str(wd),
                "decision": "retry",
                "deciding_metric": "ms_field_list.n_fields = 0",
                "reason": "Retry inspect.",
                "debug_directive": {"call": "ms_field_list", "params": {}},
                "png_reviewed": None,
            }
        )
        assert by_attempt.attempt == 2

    def test_mcp_schema_exposes_try_and_no_output_schema(self):
        tools = asyncio.run(server.mcp.list_tools())
        tool = next(t for t in tools if t.name == "ms_record_stage_decision")
        assert tool.outputSchema is None
        defs = tool.inputSchema.get("$defs") or {}
        rec_schema = defs.get("RecordStageDecisionInput", {})
        props = rec_schema.get("properties", {})
        assert "try" in props
        assert "seq" in props and "stage" in props and "decision" in props

    def test_validation_rejects_bad_stage_decision_and_missing_workdir(self, tmp_path):
        wd = tmp_path / "work"
        wd.mkdir()

        with pytest.raises(ComputationError, match="Unsupported stage"):
            stage_decision.run(1, "bogus", 1, str(wd), "next", "m=1", "ok")
        with pytest.raises(ComputationError, match="Unsupported decision"):
            stage_decision.run(1, "precal", 1, str(wd), "proceed", "m=1", "ok")
        with pytest.raises(ComputationError, match="workdir does not exist"):
            stage_decision.run(1, "precal", 1, str(tmp_path / "missing"), "next", "m=1", "ok")
        with pytest.raises(ComputationError, match="try/attempt"):
            stage_decision.run(1, "precal", 6, str(wd), "next", "m=1", "ok")

    def test_accepts_stage0_import_stage(self, tmp_path):
        wd = tmp_path / "work_import"
        wd.mkdir()
        res = stage_decision.run(
            seq=1,
            stage="import",
            attempt=1,
            workdir=str(wd),
            decision="next",
            deciding_metric="ms_workflow_status.ms_valid = True",
            reason="ASDM imported and continuum SPWs split.",
        )
        assert res["status"] == "ok"
        out_path = Path(res["data"]["record_path"]["value"])
        assert out_path == wd / "orchestrator" / "01_import_try1.json"
        assert audit_hook._stage_from_subagent_type("radio-analyst:import-stage") == "import"


class TestAuditHookToolCallEnrichment:
    def test_audit_hook_sh_enriches_tool_recorded_stage_decisions(self, tmp_path):
        """audit_hook.sh enriches ms_record_stage_decision calls with handoff + checks."""
        wd = tmp_path / "work_enrich"
        wd.mkdir()
        export_file = tmp_path / "session.json"

        # Simulate live run: tool already wrote minimal 01_precal_try1.json during the session.
        stage_decision.run(
            seq=1,
            stage="precal",
            attempt=1,
            workdir=str(wd),
            decision="next",
            deciding_metric="ms_workflow_status.next_recommended_step = delay_bandpass_gain",
            reason="Precal verified via tool call.",
        )

        doc = {
            "info": {"id": "ses_root"},
            "messages": [
                {
                    "info": {"id": "msg_1", "role": "assistant"},
                    "parts": [
                        {
                            "type": "tool",
                            "callID": "call_precal",
                            "tool": "task",
                            "state": {
                                "input": {
                                    "subagent_type": "precal-stage",
                                    "prompt": f"/data/obs.ms workdir={wd}",
                                },
                                "output": "STAGE HANDOFF: precal\nstatus: completed",
                                "metadata": {"sessionId": "ses_precal_1"},
                            },
                        }
                    ],
                },
                {
                    "info": {"id": "msg_2", "role": "assistant"},
                    "parts": [
                        {
                            "type": "tool",
                            "callID": "call_wf",
                            "tool": "ms-inspect_ms_workflow_status",
                            "state": {
                                "input": {"ms_path": "/data/obs.ms", "workdir": str(wd)},
                                "output": json.dumps(
                                    {"next_recommended_step": "delay_bandpass_gain"}
                                ),
                                "metadata": {},
                            },
                        }
                    ],
                },
                {
                    "info": {"id": "msg_3", "role": "assistant"},
                    "parts": [
                        {
                            "type": "tool",
                            "callID": "call_dec_1",
                            "tool": "ms-create_ms_record_stage_decision",
                            "state": {
                                "input": {
                                    "params": {
                                        "seq": 1,
                                        "stage": "precal",
                                        "try": 1,
                                        "workdir": str(wd),
                                        "decision": "next",
                                        "deciding_metric": (
                                            "ms_workflow_status.next_recommended_step = "
                                            "delay_bandpass_gain"
                                        ),
                                        "reason": "Precal verified via tool call.",
                                        "debug_directive": None,
                                        "png_reviewed": None,
                                    }
                                },
                                "output": json.dumps({"status": "ok"}),
                                "metadata": {},
                            },
                        }
                    ],
                },
                {
                    "info": {"id": "msg_4", "role": "assistant"},
                    "parts": [
                        {
                            "type": "tool",
                            "callID": "call_cal",
                            "tool": "task",
                            "state": {
                                "input": {
                                    "subagent_type": "calibrate-stage",
                                    "prompt": f"/data/obs.ms workdir={wd}",
                                },
                                "output": "STAGE HANDOFF: calibrate\nstatus: completed",
                                "metadata": {"sessionId": "ses_cal_1"},
                            },
                        }
                    ],
                },
                {
                    # Backwards-compatibility: legacy XML decision later in same transcript still works.
                    "info": {"id": "msg_5", "role": "assistant"},
                    "parts": [
                        {
                            "type": "text",
                            "text": (
                                '<stage_decision>{"seq": 2, "stage": "calibrate", "try": 1, '
                                f'"workdir": "{wd}", "decision": "next", '
                                '"deciding_metric": "phase_rms_deg = 3.2", '
                                '"reason": "Legacy XML fallback still parsed."}</stage_decision>'
                            ),
                        }
                    ],
                },
            ],
        }
        export_file.write_text(json.dumps(doc, indent=2))

        hook_script = REPO_ROOT / "scripts" / "plugin" / "audit_hook.sh"
        plugin_data = tmp_path / "plugin_data"
        plugin_data.mkdir()
        (plugin_data / "env.prefix").write_text(str(Path(sys.executable).resolve().parent.parent))

        env = os.environ.copy()
        env["CLAUDE_PLUGIN_DATA"] = str(plugin_data)
        proc = subprocess.run(
            ["bash", str(hook_script)],
            input=json.dumps({"transcript_path": str(export_file), "cwd": str(wd)}),
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

        # Also check idempotency via direct python call.
        written = audit_hook.build_audit_records_from_transcript(export_file)
        assert [p.name for p in written] == ["01_precal_try1.json", "02_calibrate_try1.json"]

        r1 = json.loads((wd / "orchestrator" / "01_precal_try1.json").read_text())
        assert r1["stage"] == "precal"
        assert r1["decision"] == "next"
        assert r1["handoff"] == "STAGE HANDOFF: precal\nstatus: completed"
        assert r1["agent_id"] == "ses_precal_1"
        assert [c["tool"] for c in r1["checks"]] == ["ms_workflow_status"]

        r2 = json.loads((wd / "orchestrator" / "02_calibrate_try1.json").read_text())
        assert r2["stage"] == "calibrate"
        assert r2["handoff"] == "STAGE HANDOFF: calibrate\nstatus: completed"
        assert r2["agent_id"] == "ses_cal_1"

    def test_accepts_image_cal_check_stage_and_correlates_without_bleed(self, tmp_path):
        """image_cal_check records cleanly and audit_hook maps each image-stage window 1:1."""
        wd = tmp_path / "work_cal_check"
        wd.mkdir()

        # Pydantic input + stage_decision.run both accept stage="image_cal_check".
        validated = server.RecordStageDecisionInput.model_validate(
            {
                "seq": 2,
                "stage": "image_cal_check",
                "try": 1,
                "workdir": str(wd),
                "decision": "next",
                "deciding_metric": "residual_rms_jy = 0.03 vs max(0.0002, 10.0/100)",
                "reason": "Check A calibrator snapshot DR-limited pass.",
            }
        )
        assert validated.stage == "image_cal_check"
        assert (
            "image_cal_check" in server.RecordStageDecisionInput.model_fields["stage"].description
        )

        res = stage_decision.run(
            seq=2,
            stage="image_cal_check",
            attempt=1,
            workdir=str(wd),
            decision="next",
            deciding_metric="residual_rms_jy = 0.03 vs max(0.0002, 10.0/100)",
            reason="Check A calibrator snapshot DR-limited pass.",
        )
        assert res["status"] == "ok"
        assert (
            Path(res["data"]["record_path"]["value"])
            == wd / "orchestrator" / "02_image_cal_check_try1.json"
        )

        def _msg(mid: str, parts: list[dict]) -> dict:
            return {"info": {"id": mid, "role": "assistant"}, "parts": parts}

        def _task_part(call_id: str, prompt: str, output: str, ses_id: str) -> dict:
            return {
                "type": "tool",
                "callID": call_id,
                "tool": "task",
                "state": {
                    "input": {"subagent_type": "image-stage", "prompt": prompt},
                    "output": output,
                    "metadata": {"sessionId": ses_id},
                },
            }

        def _check_part(call_id: str, image_path: str) -> dict:
            return {
                "type": "tool",
                "callID": call_id,
                "tool": "ms-inspect_ms_image_stats",
                "state": {
                    "input": {"image_path": image_path},
                    "output": json.dumps({"residual_rms_jy": 0.001}),
                    "metadata": {},
                },
            }

        def _dec_part(call_id: str, seq: int, stage: str, attempt: int, reason: str) -> dict:
            return {
                "type": "tool",
                "callID": call_id,
                "tool": "ms-create_ms_record_stage_decision",
                "state": {
                    "input": {
                        "params": {
                            "seq": seq,
                            "stage": stage,
                            "try": attempt,
                            "workdir": str(wd),
                            "decision": "next",
                            "deciding_metric": f"metric_{seq}",
                            "reason": reason,
                            "debug_directive": None,
                            "png_reviewed": None,
                        }
                    },
                    "output": json.dumps({"status": "ok"}),
                    "metadata": {},
                },
            }

        doc = {
            "info": {"id": "ses_root"},
            "messages": [
                _msg(
                    "m1",
                    [
                        _task_part(
                            "c1",
                            f"/data/obs.ms workdir={wd} stokes: I",
                            "HANDOFF img1",
                            "ses_img_1",
                        )
                    ],
                ),
                _msg("m2", [_check_part("ck1", f"{wd}/target_ms.image.pbcor")]),
                _msg("m3", [_dec_part("d1", 1, "image", 1, "Advance to Check A.")]),
                _msg(
                    "m4",
                    [
                        _task_part(
                            "c2",
                            f"/data/obs.ms workdir={wd} field: J1234 passes: 1",
                            "HANDOFF cal_noise",
                            "ses_cal_check",
                        )
                    ],
                ),
                _msg("m5", [_check_part("ck2", f"{wd}/cal_noise.image.pbcor")]),
                _msg(
                    "m6",
                    [_dec_part("d2", 2, "image_cal_check", 1, "Check A passed; route to Check D.")],
                ),
                _msg(
                    "m7",
                    [
                        _task_part(
                            "c3",
                            f"/data/obs.ms workdir={wd} imagename: target_rflag",
                            "HANDOFF rflag",
                            "ses_img_2",
                        )
                    ],
                ),
                _msg("m8", [_check_part("ck3", f"{wd}/target_rflag.image.pbcor")]),
                _msg("m9", [_dec_part("d3", 3, "image", 2, "Check D target_rflag clean.")]),
                _msg(
                    "m10",
                    [
                        _task_part(
                            "c4",
                            f"/data/obs.ms workdir={wd} stokes: IQUV",
                            "HANDOFF iquv",
                            "ses_img_iquv",
                        )
                    ],
                ),
                _msg("m11", [_check_part("ck4", f"{wd}/target_rflag_iquv.image.pbcor")]),
                _msg("m12", [_dec_part("d4", 4, "image_iquv", 1, "Stage 6 IQUV verified.")]),
            ],
        }
        export_file = tmp_path / "cal_check_session.json"
        export_file.write_text(json.dumps(doc, indent=2))

        written = audit_hook.build_audit_records_from_transcript(export_file)
        assert [p.name for p in written] == [
            "01_image_try1.json",
            "02_image_cal_check_try1.json",
            "03_image_try2.json",
            "04_image_iquv_try1.json",
        ]

        expected = [
            (
                "01_image_try1.json",
                "image",
                1,
                "ses_img_1",
                "HANDOFF img1",
                f"{wd}/target_ms.image.pbcor",
            ),
            (
                "02_image_cal_check_try1.json",
                "image_cal_check",
                1,
                "ses_cal_check",
                "HANDOFF cal_noise",
                f"{wd}/cal_noise.image.pbcor",
            ),
            (
                "03_image_try2.json",
                "image",
                2,
                "ses_img_2",
                "HANDOFF rflag",
                f"{wd}/target_rflag.image.pbcor",
            ),
            (
                "04_image_iquv_try1.json",
                "image_iquv",
                1,
                "ses_img_iquv",
                "HANDOFF iquv",
                f"{wd}/target_rflag_iquv.image.pbcor",
            ),
        ]
        for fname, stage_name, attempt, ses_id, handoff, img_path in expected:
            rec = json.loads((wd / "orchestrator" / fname).read_text())
            assert rec["stage"] == stage_name
            assert rec["attempt"] == attempt
            assert rec["agent_id"] == ses_id
            assert rec["handoff"] == handoff
            assert "aux_runs" not in rec
            assert len(rec["checks"]) == 1
            assert rec["checks"][0]["tool_args"]["image_path"] == img_path
