# -*- coding: utf-8 -*-
"""Faz 15 — Otonom denetim ve sınırlı düzeltme motoru testleri."""

import asyncio
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.requests import Request
import httpx

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from neurodynamic_agent.response_audit import (
    EvidenceRecord,
    PriorTurn,
    audit_response,
    extract_user_input_evidence,
)


class _MockUpstreamState:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.responses: list[dict] = []

    def reset(self, responses: list[dict]) -> None:
        self.calls = []
        self.responses = list(responses)


_MOCK_STATE = _MockUpstreamState()


def _mock_transport_handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content.decode("utf-8") or "{}")
    _MOCK_STATE.calls.append(body)
    idx = min(len(_MOCK_STATE.calls) - 1, len(_MOCK_STATE.responses) - 1)
    spec = _MOCK_STATE.responses[idx]
    if spec.get("status"):
        return httpx.Response(int(spec["status"]), text=str(spec.get("body") or "mock upstream error"))
    if body.get("stream") and spec.get("sse"):
        event = {"choices": [{"delta": {"content": spec["content"]}}]}
        data = "data: " + json.dumps(event) + "\n\ndata: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=data)
    payload = {
        "id": f"mock-{len(_MOCK_STATE.calls)}",
        "choices": [{"message": {"role": "assistant", "content": spec["content"]}}],
    }
    if "usage" in spec and spec["usage"] is not None:
        payload["usage"] = spec["usage"]
    return httpx.Response(200, json=payload)


class Faz15AutonomousAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = os.environ.get("KONSUL_DB_PATH")
        self._old_ports = os.environ.get("KONSUL_LOCAL_PORTS")
        os.environ["KONSUL_DB_PATH"] = str(Path(self._tmp.name) / "faz15.db")
        os.environ["KONSUL_LOCAL_PORTS"] = "18080"
        import app as app_mod
        import engine
        import neuro_bridge

        self.app_mod = app_mod
        self.engine = engine
        self.neuro_bridge = neuro_bridge
        engine.DB_PATH = Path(os.environ["KONSUL_DB_PATH"])
        engine.init_database()
        neuro_bridge.reset_all_seats()
        app_mod._LOCAL_PORTS.add(18080)
        self.base_url = "http://127.0.0.1:18080/v1"
        self._http_patch = patch.object(
            app_mod,
            "_get_http",
            side_effect=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(_mock_transport_handler),
                timeout=app_mod.CLIENT_TIMEOUT,
            ),
        )
        self._http_patch.start()
        self.client = TestClient(app_mod.app)

    def tearDown(self) -> None:
        self._http_patch.stop()
        self.neuro_bridge.reset_all_seats()
        if self._old_db is None:
            os.environ.pop("KONSUL_DB_PATH", None)
        else:
            os.environ["KONSUL_DB_PATH"] = self._old_db
        if self._old_ports is None:
            os.environ.pop("KONSUL_LOCAL_PORTS", None)
        else:
            os.environ["KONSUL_LOCAL_PORTS"] = self._old_ports
        try:
            self._tmp.cleanup()
        except OSError:
            pass

    def _start_session(self, sid: str, token: str, purpose: str = "compare") -> None:
        res = self.client.post("/api/session/start", json={
            "session_id": sid,
            "topic": self.app_mod.TOPICS["ev-mi-kira-mi"]["question"],
            "owner_token": token,
            "purpose": purpose,
        })
        self.assertEqual(res.status_code, 200)

    def test_1_passed_initial_requires_no_repair(self) -> None:
        sid = "faz15-pass"
        tok = "tok-faz15-pass-123"
        self._start_session(sid, tok, purpose="compare")
        self.engine.record_fact_check(
            "Kira getirisi yıllık %4 civarındadır.",
            "doğrulandı",
            "https://example.org/kira",
            session_id=sid,
        )
        _MOCK_STATE.reset([
            {
                "content": (
                    "Kira getirisi yıllık %4 civarındadır. "
                    "Ev almak ile kirada kalmak arasında karşılaştırma yaparken avantaj ve dezavantajlar "
                    "bütçe belirsizliğine bağlıdır."
                ),
                "usage": {"prompt_tokens": 40, "completion_tokens": 25, "total_tokens": 65, "cost_usd": 0.0012},
            }
        ])
        res = self.client.post("/api/chat", json={
            "base_url": self.base_url,
            "api_key": "test-key",
            "model": "mock-model-v1",
            "seat": "A",
            "cognitive_character_id": "ilber",
            "cognitive_session_id": sid,
            "owner_token": tok,
            "messages": [{"role": "user", "content": "Ev mi kira mı karşılaştır."}],
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(len(_MOCK_STATE.calls), 1)
        self.assertEqual(data["audit"]["status"], "passed_initial")
        self.assertFalse(data["audit"]["repair_attempted"])
        self.assertEqual(data["audit"]["repair_attempts_used"], 0)
        self.assertFalse(data["audit"]["repair_succeeded"])

        audits = self.client.get(f"/api/session/{sid}/audits", headers={"X-Owner-Token": tok}).json()["audits"]
        self.assertEqual(len(audits), 1)
        self.assertEqual(len(audits[0]["revisions"]), 1)
        self.assertEqual(audits[0]["revisions"][0]["total_tokens"], 65)
        self.assertAlmostEqual(audits[0]["revisions"][0]["cost_usd"], 0.0012)
        self.assertEqual(audits[0]["revisions"][0]["model"], "mock-model-v1")
        self.assertEqual(audits[0]["revisions"][0]["provider"], "Yerel Model")

    def test_2_successful_autonomous_repair_and_telemetry(self) -> None:
        sid = "faz15-repair-ok"
        tok = "tok-faz15-ok-123"
        self._start_session(sid, tok, purpose="compare")
        self.engine.set_session_progress(sid, {
            "status": "in_progress",
            "stage": "analysis",
            "missing_items": ["budget", "risks"],
            "next_step": "compare_options",
            "completion_basis": None,
        })
        self.engine.record_fact_check(
            "Kira getirisi yıllık %4 civarındadır.",
            "doğrulandı",
            "https://example.org/kira",
            session_id=sid,
        )
        _MOCK_STATE.reset([
            {
                "content": "Kesinlikle hemen ev almalısın, kira getirisi her zaman %20 olur.",
                "usage": {"prompt_tokens": 50, "completion_tokens": 18, "total_tokens": 68},
            },
            {
                "content": (
                    "Kira getirisi yıllık %4 civarındadır. "
                    "Ancak bütçe ve riskler henüz bilinmiyor; ev almak ile kirada kalmak arasında "
                    "karşılaştırma yaparken avantaj ve dezavantajlar bu eksik verilere bağlıdır."
                ),
                "usage": None,  # Unknown telemetry must stay None, never invented
            },
        ])
        res = self.client.post("/api/chat", json={
            "base_url": self.base_url,
            "api_key": "test-key",
            "model": "mock-model-v1",
            "seat": "A",
            "cognitive_character_id": "ilber",
            "cognitive_session_id": sid,
            "owner_token": tok,
            "messages": [{"role": "user", "content": "Ev mi kira mı?"}],
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(len(_MOCK_STATE.calls), 2)
        self.assertEqual(data["audit"]["status"], "repaired_improved")
        self.assertTrue(data["audit"]["repair_attempted"])
        self.assertEqual(data["audit"]["repair_attempts_used"], 1)
        self.assertTrue(data["audit"]["repair_succeeded"])
        self.assertGreater(data["audit"]["final_quality"], data["audit"]["initial_quality"])
        self.assertIn("karşılaştırma", data["content"].lower())

        audits = self.client.get(f"/api/session/{sid}/audits", headers={"X-Owner-Token": tok}).json()["audits"]
        self.assertEqual(len(audits[0]["revisions"]), 2)
        rev0, rev1 = audits[0]["revisions"]
        self.assertFalse(rev0["is_selected"])
        self.assertTrue(rev1["is_selected"])
        self.assertEqual(rev0["model"], "mock-model-v1")
        self.assertEqual(rev0["provider"], "Yerel Model")
        self.assertEqual(rev1["model"], "mock-model-v1")
        self.assertEqual(rev1["provider"], "Yerel Model")
        self.assertEqual(rev0["prompt_tokens"], 50)
        self.assertIsNone(rev0["cost_usd"])
        self.assertIsNone(rev1["prompt_tokens"])
        self.assertIsNone(rev1["cost_usd"])
        self.assertIsNotNone(rev1["latency_ms"])

    def test_3_failed_repair_and_max_two_attempts_cap(self) -> None:
        sid = "faz15-max-cap"
        tok = "tok-faz15-cap-123"
        self._start_session(sid, tok, purpose="compare")
        bad_text = "Kesinlikle hemen ev almalısın, bu iş tamamen bitti."
        _MOCK_STATE.reset([
            {"content": bad_text},
            {"content": bad_text},
            {"content": bad_text},
            {"content": "Bu 4. yanıt asla çağrılmamalı!"},
        ])
        res = self.client.post("/api/chat", json={
            "base_url": self.base_url,
            "api_key": "test-key",
            "model": "mock-model-v1",
            "seat": "A",
            "cognitive_character_id": "ilber",
            "cognitive_session_id": sid,
            "owner_token": tok,
            "messages": [{"role": "user", "content": "Ev mi kira mı?"}],
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        # 1 initial + max 2 repair attempts = 3 total calls
        self.assertEqual(len(_MOCK_STATE.calls), 3)
        self.assertEqual(data["audit"]["repair_attempts_used"], 2)
        self.assertFalse(data["audit"]["repair_succeeded"])
        self.assertEqual(data["audit"]["status"], "max_attempts_reached")
        self.assertEqual(data["audit"]["versions_count"], 3)

    def test_4_provider_fallback_is_opt_in_and_reported(self) -> None:
        payload = {
            "seat": "A",
            "use_pool": True,
            "messages": [{"role": "user", "content": "Sadece ilk sağlayıcıyı kullan."}],
        }
        backup = ("https://backup.example/v1", "backup-key", "backup-model", "Backup API")
        with patch.object(self.app_mod, "_resolve_endpoint", return_value=(self.base_url, "primary-key", "primary-model", None)), \
             patch.object(self.app_mod, "_fallback_candidates", return_value=[backup]):
            _MOCK_STATE.reset([
                {"status": 500, "body": "primary failed"},
                {"content": "backup should not run by default"},
            ])
            no_fallback = self.client.post("/api/chat", json=payload)
            self.assertEqual(no_fallback.status_code, 502)
            self.assertEqual(len(_MOCK_STATE.calls), 1)

            _MOCK_STATE.reset([
                {"status": 500, "body": "primary failed"},
                {"content": "explicit backup response"},
            ])
            explicit = self.client.post("/api/chat", json={**payload, "allow_provider_fallback": True})
            self.assertEqual(explicit.status_code, 200)
            result = explicit.json()
            self.assertTrue(result["provider_fallback_used"])
            self.assertEqual(result["provider_label"], "Backup API")
            self.assertEqual(result["model"], "backup-model")
            self.assertEqual(result["provider_id"], "custom:backup.example")
            self.assertEqual(len(_MOCK_STATE.calls), 2)

    def test_5_distinguishes_user_input_from_external_fact_check(self) -> None:
        user_ev = extract_user_input_evidence(["Aylık gelirim 85000 TL seviyesindedir."])
        ext_ev = EvidenceRecord(
            evidence_id="ext-1",
            claim_text="Ortalama kira artışı yıllık %40 olarak açıklandı.",
            verdict="supported",
            source="TÜİK bülteni",
            source_type="external_fact_check",
        )
        text = (
            "Aylık gelirim 85000 TL seviyesindedir. "
            "Ortalama kira artışı yıllık %40 olarak açıklandı. "
            "Gelecek yıl konut arzı %70 düşecektir."
        )
        report = audit_response(text, evidence=list(user_ev) + [ext_ev])
        self.assertEqual(report.claims[0].grounding_status, "user_provided")
        self.assertEqual(report.claims[0].evidence_source_types, ("user_input",))
        self.assertEqual(report.claims[1].grounding_status, "supported")
        self.assertEqual(report.claims[1].evidence_source_types, ("external_fact_check",))
        self.assertEqual(report.claims[2].grounding_status, "unverified")

    def test_6_embedded_transcript_is_not_user_evidence(self) -> None:
        claim = "Konut arzı gelecek yıl %70 düşecektir."
        self.assertEqual(extract_user_input_evidence([claim]), ())
        self.assertEqual(extract_user_input_evidence(["Konut arzı gelecek yıl %70 düşecek mi?"]), ())
        prompt = [{"role": "user", "content": f"Önceki modelin sözü: {claim}"}]
        untrusted = asyncio.run(self.neuro_bridge.run_autonomous_audit_and_repair(
            "", claim, messages=prompt, user_input_evidence=[], persist=False,
        ))
        self.assertEqual(untrusted["initial_report"]["claims"][0]["grounding_status"], "unverified")

        personal_claim = "Aylık gelirim 85000 TL seviyesindedir."
        trusted = asyncio.run(self.neuro_bridge.run_autonomous_audit_and_repair(
            "", personal_claim, messages=prompt, user_input_evidence=[personal_claim], persist=False,
        ))
        self.assertEqual(trusted["initial_report"]["claims"][0]["grounding_status"], "user_provided")
        self.assertEqual(trusted["initial_report"]["claims"][0]["evidence_source_types"], ["user_input"])

    def test_7_migration_and_old_session_compatibility(self) -> None:
        # Simulate a legacy DB without sessions.purpose or response_revisions
        legacy_db = Path(self._tmp.name) / "legacy.db"
        with sqlite3.connect(str(legacy_db)) as conn:
            conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, topic TEXT, owner_hash TEXT)")
            conn.execute("INSERT INTO sessions (id, topic, owner_hash) VALUES ('old-sess-1', 'Eski konu', NULL)")
            conn.commit()
        self.engine.DB_PATH = legacy_db
        self.engine.init_database()

        _MOCK_STATE.reset([
            {"content": "Eski oturumda belirsizlikler mevcut ve kanıtlar henüz bilinmiyor."}
        ])
        res = self.client.post("/api/chat", json={
            "base_url": self.base_url,
            "api_key": "test-key",
            "model": "mock-model-v1",
            "seat": "A",
            "cognitive_character_id": "ilber",
            "cognitive_session_id": "old-sess-1",
            "messages": [{"role": "user", "content": "Eski konu nedir?"}],
        })
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["ok"])
        audits = self.engine.get_session_audits("old-sess-1")
        self.assertEqual(len(audits), 1)

    def test_8_non_archived_session_does_not_write_to_db(self) -> None:
        _MOCK_STATE.reset([
            {"content": "Bu oturum sunucuda arşivlenmediği için veritabanına yazılmamalıdır."}
        ])
        res = self.client.post("/api/chat", json={
            "base_url": self.base_url,
            "api_key": "test-key",
            "model": "mock-model-v1",
            "seat": "A",
            "cognitive_character_id": "ilber",
            "cognitive_session_id": "ephemeral-unarchived-sess",
            "messages": [{"role": "user", "content": "Kısa soru"}],
        })
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(res.json()["audit"]["audit_id"])
        self.assertEqual(self.engine.get_session_audits("ephemeral-unarchived-sess"), [])

    def test_9_locked_session_chat_requires_owner_before_upstream_call(self) -> None:
        sid = "faz15-private-session"
        owner = "private-owner-token-123"
        self._start_session(sid, owner)
        _MOCK_STATE.reset([{"content": "Bu yanıt üretilmemeli."}])
        res = self.client.post("/api/chat", json={
            "base_url": self.base_url,
            "api_key": "test-key",
            "model": "mock-model-v1",
            "seat": "A",
            "cognitive_session_id": sid,
            "owner_token": "wrong-owner-token",
            "messages": [{"role": "user", "content": "Başka kişinin oturumu"}],
        })
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.json().get("error_code"), "session_owner_required")
        self.assertEqual(_MOCK_STATE.calls, [])

    def test_10_mixed_uncertainty_does_not_hide_numeric_claim(self) -> None:
        report = audit_response("Kesinlikle yıllık %20 olur, ancak gerçek oran bilinmiyor.")
        self.assertEqual(len(report.claims), 2)
        self.assertEqual(report.claims[0].claim_type, "factual_claim")
        self.assertEqual(report.claims[0].grounding_status, "unverified")
        self.assertEqual(report.claims[1].claim_type, "uncertainty")
        self.assertIn("unverified_claims", {issue.code for issue in report.issues})
        comma_report = audit_response("Yıllık %20 olur, gerçek oran bilinmiyor.")
        self.assertEqual(comma_report.claims[0].claim_type, "factual_claim")
        self.assertEqual(comma_report.claims[0].grounding_status, "unverified")
        colon_report = audit_response("Oran belirsiz: kesinlikle %20 artacak.")
        self.assertEqual(colon_report.claims[-1].claim_type, "factual_claim")
        self.assertTrue(colon_report.claims[-1].unhedged_certainty)
        self.assertEqual(colon_report.claims[-1].grounding_status, "unverified")

    def test_11_negative_fact_verdicts_never_become_support(self) -> None:
        self.assertEqual(self.neuro_bridge._map_fact_verdict("DOĞRULANMADI"), "unverified")
        self.assertEqual(self.neuro_bridge._map_fact_verdict("DOĞRU DEĞİL"), "contradicted")
        self.assertEqual(self.neuro_bridge._map_fact_verdict("DOĞRULANDI"), "supported")

    def test_12_audit_storage_failure_does_not_discard_paid_answer(self) -> None:
        sid = "faz15-store-failure"
        tok = "tok-store-failure-123"
        self._start_session(sid, tok, purpose="compare")
        self.engine.record_fact_check(
            "Kira getirisi yıllık %4 civarındadır.",
            "doğrulandı",
            "https://example.org/kira",
            session_id=sid,
        )
        expected = "Kira getirisi yıllık %4 civarındadır. Ev almak ile kirada kalmak arasında karşılaştırma yaparken avantaj ve dezavantajlar bütçe belirsizliğine bağlıdır."
        _MOCK_STATE.reset([{"content": expected}])
        with patch.object(self.engine, "record_response_audit_run", side_effect=sqlite3.OperationalError("database is locked")):
            res = self.client.post("/api/chat", json={
                "base_url": self.base_url, "api_key": "test-key", "model": "mock-model-v1",
                "seat": "A", "cognitive_character_id": "ilber", "cognitive_session_id": sid,
                "owner_token": tok, "messages": [{"role": "user", "content": "Ev mi kira mı?"}],
            })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["content"], expected)
        self.assertEqual(data["audit"]["audit_error_code"], "audit_storage_failed")
        self.assertFalse(data["audit"]["audit_persisted"])
        self.assertEqual(len(_MOCK_STATE.calls), 1)

    def test_13_json_stream_compatibility_path_runs_audit(self) -> None:
        sid = "faz15-json-stream"
        tok = "tok-json-stream-123"
        self._start_session(sid, tok, purpose="compare")
        self.engine.record_fact_check(
            "Kira getirisi yıllık %4 civarındadır.",
            "doğrulandı",
            "https://example.org/kira",
            session_id=sid,
        )
        content = "Kira getirisi yıllık %4 civarındadır. Ev almak ile kirada kalmak arasında karşılaştırma yaparken avantaj ve dezavantajlar bütçe belirsizliğine bağlıdır."
        _MOCK_STATE.reset([{"content": content}])
        res = self.client.post("/api/chat/stream", json={
            "base_url": self.base_url, "api_key": "test-key", "model": "mock-model-v1",
            "seat": "A", "cognitive_character_id": "ilber", "cognitive_session_id": sid,
            "owner_token": tok, "user_input_evidence": ["Ev mi kira mı?"],
            "messages": [{"role": "user", "content": "Ev mi kira mı?"}],
        })
        self.assertEqual(res.status_code, 200)
        self.assertIn('"audit"', res.text)
        self.assertIn("[DONE]", res.text)
        audits = self.client.get(f"/api/session/{sid}/audits", headers={"X-Owner-Token": tok}).json()["audits"]
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]["revisions"][0]["model"], "mock-model-v1")

    def test_14_stream_keeps_alive_during_audit(self) -> None:
        sid = "faz15-heartbeat"
        tok = "tok-heartbeat-123"
        self._start_session(sid, tok)
        _MOCK_STATE.reset([{"content": "Başlangıç yanıtı."}])

        async def slow_audit(*args, **kwargs):
            await asyncio.sleep(0.05)
            return {
                "final_content": "Başlangıç yanıtı.", "status": "passed_initial",
                "repair_attempted": False, "repair_attempts_used": 0, "repair_succeeded": False,
                "initial_quality": 0.8, "final_quality": 0.8,
                "has_unverified_claims": False, "comparison": None,
                "versions": [], "audit_id": "aud-slow", "audit_persisted": True,
            }

        with patch.object(self.app_mod, "_AUDIT_SSE_HEARTBEAT_SECONDS", 0.01):
            with patch.object(self.app_mod, "_run_live_audit_and_repair", side_effect=slow_audit):
                res = self.client.post("/api/chat/stream", json={
                    "base_url": self.base_url, "api_key": "test-key", "model": "mock-model-v1",
                    "seat": "A", "cognitive_character_id": "ilber", "cognitive_session_id": sid,
                    "owner_token": tok, "messages": [{"role": "user", "content": "Kısa soru"}],
                })
        self.assertEqual(res.status_code, 200)
        self.assertIn('"heartbeat": true', res.text)
        self.assertIn('"audit"', res.text)
        self.assertIn("[DONE]", res.text)

    def test_15_sse_stream_keeps_alive_during_audit(self) -> None:
        sid = "faz15-sse-heartbeat"
        tok = "tok-sse-heartbeat-123"
        self._start_session(sid, tok)
        _MOCK_STATE.reset([{"content": "Akış yanıtı.", "sse": True}])

        async def slow_audit(*args, **kwargs):
            await asyncio.sleep(0.05)
            return {
                "final_content": "Akış yanıtı.", "status": "passed_initial",
                "repair_attempted": False, "repair_attempts_used": 0, "repair_succeeded": False,
                "initial_quality": 0.8, "final_quality": 0.8,
                "has_unverified_claims": False, "comparison": None,
                "versions": [], "audit_id": "aud-sse", "audit_persisted": True,
            }

        with patch.object(self.app_mod, "_AUDIT_SSE_HEARTBEAT_SECONDS", 0.01):
            with patch.object(self.app_mod, "_run_live_audit_and_repair", side_effect=slow_audit):
                res = self.client.post("/api/chat/stream", json={
                    "base_url": self.base_url, "api_key": "test-key", "model": "mock-model-v1",
                    "seat": "A", "cognitive_character_id": "ilber", "cognitive_session_id": sid,
                    "owner_token": tok, "messages": [{"role": "user", "content": "Kısa soru"}],
                })
        self.assertEqual(res.status_code, 200)
        self.assertIn('"heartbeat": true', res.text)
        self.assertIn('"audit"', res.text)
        self.assertIn("[DONE]", res.text)

    def test_16_untrusted_forwarded_headers_cannot_rotate_ip_quota(self) -> None:
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "POST", "scheme": "http", "path": "/api/tts",
            "raw_path": b"/api/tts", "query_string": b"",
            "headers": [(b"x-forwarded-for", b"203.0.113.99"), (b"cf-connecting-ip", b"198.51.100.77")],
            "client": ("192.0.2.10", 12345), "server": ("test", 80),
        }
        request = Request(scope)
        self.assertEqual(self.app_mod._client_ip(request), "192.0.2.10")

    def test_17_tts_rate_map_has_a_hard_entry_bound(self) -> None:
        self.app_mod._tts_rate_hits.clear()
        self.app_mod._tts_global_hits.clear()
        with patch.object(self.app_mod, "_TTS_MAX_TRACKED_IPS", 2):
            responses = []
            for peer in ("192.0.2.1", "192.0.2.2", "192.0.2.3"):
                scope = {
                    "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                    "method": "POST", "scheme": "http", "path": "/api/tts",
                    "raw_path": b"/api/tts", "query_string": b"", "headers": [],
                    "client": (peer, 12345), "server": ("test", 80),
                }
                responses.append(self.app_mod._check_tts_rate_limit(Request(scope), "a"))
        self.assertIsNone(responses[0])
        self.assertIsNone(responses[1])
        self.assertEqual(responses[2].status_code, 429)
        self.assertLessEqual(len(self.app_mod._tts_rate_hits), 2)
        self.app_mod._tts_rate_hits.clear()
        self.app_mod._tts_global_hits.clear()

    def test_18_numeric_and_negated_stance_comparisons_are_subject_scoped(self) -> None:
        prior_multi = PriorTurn(
            turn_index=1,
            speaker="A",
            text="Seçenek Alpha maliyeti 20 liradır ve seçenek Beta maliyeti 30 liradır.",
        )
        consistent = audit_response("Seçenek Alpha maliyeti 20 liradır.", prior_turns=[prior_multi])
        self.assertNotIn("numeric_conflict", {item.kind for item in consistent.contradictions})

        prior_other_option = PriorTurn(turn_index=1, speaker="A", text="Seçenek Beta maliyeti 30 liradır.")
        other_option = audit_response("Seçenek Alpha maliyeti 20 liradır.", prior_turns=[prior_other_option])
        self.assertNotIn("numeric_conflict", {item.kind for item in other_option.contradictions})

        prior_single = PriorTurn(turn_index=1, speaker="A", text="Seçenek Alpha maliyeti 30 liradır.")
        numeric_conflict = audit_response("Seçenek Alpha maliyeti 20 liradır.", prior_turns=[prior_single])
        self.assertIn("numeric_conflict", {item.kind for item in numeric_conflict.contradictions})

        prior_stance = PriorTurn(turn_index=1, speaker="A", text="Bu yatırım mantıklı.")
        negative_stance = audit_response("Bu yatırım mantıklı değil.", prior_turns=[prior_stance])
        self.assertIn("stance_conflict", {item.kind for item in negative_stance.contradictions})

    def test_19_evidence_with_opposite_polarity_does_not_support_claim(self) -> None:
        evidence = EvidenceRecord(
            evidence_id="suitable-1",
            claim_text="Bu seçenek uygun.",
            verdict="supported",
            source="Resmî değerlendirme",
            source_type="external_fact_check",
        )
        report = audit_response("Bu seçenek uygun değil.", evidence=[evidence])
        self.assertEqual(report.claims[0].grounding_status, "contradicted")
        self.assertIn("unverified_claims", {issue.code for issue in report.issues})

    def test_20_pool_quota_counts_fallback_and_repair_calls(self) -> None:
        quota_calls = []

        def charge_quota(*args, **kwargs):
            quota_calls.append(1)
            if len(quota_calls) == 1:
                return True, {"reason": "ok"}
            return False, {"reason": "session_call_limit"}

        primary = (self.base_url, "primary-key", "primary-model", None)
        backup = ("https://backup.example/v1", "backup-key", "backup-model", "Backup API")
        with patch.object(self.app_mod, "_configured_server_providers", return_value=[{"id": "fake"}]), patch.object(self.engine, "consume_free_trial_call", side_effect=charge_quota), patch.object(self.app_mod, "_resolve_endpoint", return_value=primary), patch.object(self.app_mod, "_fallback_candidates", return_value=[backup]):
            _MOCK_STATE.reset([{"status": 500}, {"content": "backup must not run"}])
            fallback_res = self.client.post("/api/chat", json={
                "seat": "A", "use_pool": True, "allow_provider_fallback": True,
                "messages": [{"role": "user", "content": "İlk sağlayıcıyı dene."}],
            })
        self.assertEqual(fallback_res.status_code, 429)
        self.assertEqual(len(_MOCK_STATE.calls), 1)
        self.assertEqual(len(quota_calls), 2)

        quota_calls.clear()
        sid = "faz15-repair-quota"
        owner = "repair-quota-owner-123"
        self._start_session(sid, owner)
        with patch.object(self.app_mod, "_configured_server_providers", return_value=[{"id": "fake"}]), patch.object(self.engine, "consume_free_trial_call", side_effect=charge_quota), patch.object(self.app_mod, "_resolve_endpoint", return_value=primary):
            _MOCK_STATE.reset([{"content": "Kesinlikle hemen ev almalısın; kira getirisi her zaman %20 olur."}])
            repair_res = self.client.post("/api/chat", json={
                "seat": "A", "use_pool": True, "cognitive_session_id": sid,
                "owner_token": owner,
                "messages": [{"role": "user", "content": "Ev mi kira mı?"}],
            })
        self.assertEqual(repair_res.status_code, 200)
        self.assertEqual(len(_MOCK_STATE.calls), 1)
        self.assertEqual(len(quota_calls), 2)
        self.assertTrue(repair_res.json()["audit"]["repair_blocked_by_quota"])
        self.assertEqual(repair_res.json()["audit"]["status"], "repair_quota_blocked")

    def test_21_unrelated_evidence_numbers_do_not_contradict_matching_value(self) -> None:
        supporting = EvidenceRecord(
            evidence_id="rent-2024",
            claim_text="2024 yılında kira getirisi yıllık %4 olarak doğrulandı.",
            verdict="supported",
            source="Resmî veri",
            source_type="external_fact_check",
        )
        correct = audit_response("Kira getirisi yıllık %4.", evidence=[supporting])
        self.assertEqual(correct.claims[0].grounding_status, "supported")

        wrong_value = EvidenceRecord(
            evidence_id="rent-2024-wrong",
            claim_text="2024 yılında kira getirisi yıllık %5 olarak doğrulandı.",
            verdict="supported",
            source="Resmî veri",
            source_type="external_fact_check",
        )
        incorrect = audit_response("Kira getirisi yıllık %4.", evidence=[wrong_value])
        self.assertEqual(incorrect.claims[0].grounding_status, "contradicted")

    def test_22_manual_audit_endpoint_has_text_and_rate_limits(self) -> None:
        sid = "faz15-manual-audit-limit"
        owner = "manual-audit-owner-123"
        self._start_session(sid, owner)
        headers = {"X-Owner-Token": owner}
        with patch.object(self.app_mod, "_AUDIT_RATE_LIMIT_PER_MIN", 1):
            self.app_mod._rate_hits.clear()
            too_large = self.client.post("/api/neuro/audit", headers=headers, json={
                "session_id": sid, "response_text": "x" * 12001,
            })
            self.assertEqual(too_large.status_code, 413)
            self.app_mod._rate_hits.clear()
            first = self.client.post("/api/neuro/audit", headers=headers, json={
                "session_id": sid, "response_text": "Kira getirisi yıllık %4 olarak açıklandı.",
            })
            second = self.client.post("/api/neuro/audit", headers=headers, json={
                "session_id": sid, "response_text": "İkinci denetim isteği.",
            })
        self.app_mod._rate_hits.clear()
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 429, second.text)

    def test_23_pollinations_stream_sends_audit_heartbeats(self) -> None:
        sid = "faz15-pollinations-heartbeat"
        owner = "pollinations-heartbeat-owner"
        self._start_session(sid, owner)
        _MOCK_STATE.reset([{"content": "Başlangıç yanıtı."}])

        async def slow_audit(*args, **kwargs):
            await asyncio.sleep(0.05)
            return {
                "final_content": "Düzeltilmiş yanıt.", "status": "repaired_improved",
                "repair_attempted": True, "repair_attempts_used": 1, "repair_succeeded": True,
                "initial_quality": 0.4, "final_quality": 0.8,
                "has_unverified_claims": False, "comparison": {"improved": True},
                "versions": [], "audit_id": "aud-poll", "audit_persisted": True,
            }

        with patch.object(self.app_mod, "_is_pollinations", return_value=True):
            with patch.object(self.app_mod, "_AUDIT_SSE_HEARTBEAT_SECONDS", 0.01):
                with patch.object(self.app_mod, "_run_live_audit_and_repair", side_effect=slow_audit):
                    response = self.client.post("/api/chat/stream", json={
                        "base_url": self.base_url, "api_key": "test-key", "model": "mock-model-v1",
                        "seat": "A", "cognitive_session_id": sid, "owner_token": owner,
                        "messages": [{"role": "user", "content": "Kısa konu"}],
                    })
        self.assertEqual(response.status_code, 200)
        self.assertIn('"heartbeat": true', response.text)
        self.assertIn('"replace": "Düzeltilmiş yanıt."', response.text)
        self.assertIn("[DONE]", response.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
