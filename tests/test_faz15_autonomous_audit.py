# -*- coding: utf-8 -*-
"""Faz 15 — Otonom denetim ve sınırlı düzeltme motoru testleri."""

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from neurodynamic_agent.response_audit import (
    EvidenceRecord,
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
        user_ev = extract_user_input_evidence([
            {"role": "user", "content": "Aylık gelirim 85000 TL seviyesindedir."}
        ])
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
        self.assertEqual(report.claims[0].grounding_status, "supported")
        self.assertEqual(report.claims[0].evidence_source_types, ("user_input",))
        self.assertEqual(report.claims[1].grounding_status, "supported")
        self.assertEqual(report.claims[1].evidence_source_types, ("external_fact_check",))
        self.assertEqual(report.claims[2].grounding_status, "unverified")

    def test_6_migration_and_old_session_compatibility(self) -> None:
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

    def test_7_non_archived_session_does_not_write_to_db(self) -> None:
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
