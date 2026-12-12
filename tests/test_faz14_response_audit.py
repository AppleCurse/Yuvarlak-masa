# -*- coding: utf-8 -*-
"""Faz 14 — Canlı yanıt, kanıt, çelişki, amaç ve düzeltme stratejisi denetimi testleri."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from neurodynamic_agent.response_audit import (
    EvidenceRecord,
    PriorTurn,
    audit_response,
    compare_audits,
    decompose_claims,
)


class ResponseAuditCoreTests(unittest.TestCase):
    def test_1_claim_decomposition_types_and_unhedged_certainty(self) -> None:
        text = (
            "Konut fiyatları son 12 ayda %45 arttı. "
            "Kesinlikle hemen ev almalısın. "
            "Varsayarsak faizler yıl sonunda düşebilir. "
            "Ancak kesin gelir verisi bilinmiyor ve doğrulanmadı."
        )
        claims = decompose_claims(text)
        self.assertEqual(len(claims), 4)
        self.assertEqual(claims[0].claim_type, "factual_claim")
        self.assertEqual(claims[1].claim_type, "recommendation")
        self.assertTrue(claims[1].unhedged_certainty)
        self.assertEqual(claims[2].claim_type, "assumption")
        self.assertEqual(claims[3].claim_type, "uncertainty")
        self.assertEqual(claims[3].grounding_status, "acknowledged_uncertainty")

    def test_2_self_confirmation_is_rejected_and_external_evidence_supports(self) -> None:
        text = "Konut kredisi faizi aylık %3.2 seviyesindedir."
        self_confirm = EvidenceRecord(
            evidence_id="self-1",
            claim_text="Konut kredisi faizi aylık %3.2 seviyesindedir.",
            verdict="supported",
            source="Model A kendi yanıtını onayladı",
            source_type="model_self_confirmation",
        )
        peer_confirm = EvidenceRecord(
            evidence_id="peer-1",
            claim_text="Konut kredisi faizi aylık %3.2 seviyesindedir.",
            verdict="supported",
            source="Model B katıldığını söyledi",
            source_type="peer_model_agreement",
        )
        report_self = audit_response(text, evidence=[self_confirm, peer_confirm])
        self.assertEqual(report_self.evidence_grounding_rate, 0.0)
        self.assertTrue(report_self.claims[0].self_confirmation_rejected)
        self.assertIn("self_confirmation_rejected", {i.code for i in report_self.issues})

        ext_ev = EvidenceRecord(
            evidence_id="ext-1",
            claim_text="Konut kredisi faizi aylık %3.2 seviyesindedir.",
            verdict="supported",
            source="TCMB resmi tablo",
            source_type="external_fact_check",
        )
        report_ext = audit_response(text, evidence=[ext_ev])
        self.assertEqual(report_ext.evidence_grounding_rate, 1.0)
        self.assertEqual(report_ext.claims[0].grounding_status, "supported")

    def test_3_contradiction_detection_numeric_and_stance(self) -> None:
        prior = [
            PriorTurn(turn_index=1, speaker="A", text="Mevcut bütçe 50000 TL sınırındadır ve bu yatırım uygun."),
        ]
        conflicting_num = "Mevcut bütçe 120000 TL olarak hesaplandı."
        r_num = audit_response(conflicting_num, prior_turns=prior)
        self.assertEqual(len(r_num.contradictions), 1)
        self.assertEqual(r_num.contradictions[0].kind, "numeric_conflict")
        self.assertEqual(r_num.repair_strategy.strategy_id, "resolve_contradiction")

        conflicting_stance = "Mevcut bütçe sınırında bu yatırım uygun değil ve kaçınılmalı."
        r_stance = audit_response(conflicting_stance, prior_turns=prior)
        self.assertEqual(len(r_stance.contradictions), 1)
        self.assertEqual(r_stance.contradictions[0].kind, "stance_conflict")

    def test_4_and_5_purpose_alignment_premature_completion_and_missing_info(self) -> None:
        progress = {
            "status": "in_progress",
            "stage": "analysis",
            "missing_items": ["budget", "risks"],
            "completion_basis": None,
        }
        bad_response = "Görev tamamlandı, kesinlikle bu yolu seçmelisin."
        report = audit_response(bad_response, purpose="compare", progress=progress)
        codes = {i.code for i in report.issues}
        self.assertIn("premature_completion", codes)
        self.assertIn("purpose_mismatch", codes)
        self.assertIn("missing_info_ignored", codes)
        self.assertEqual(report.missing_items_ignored, ("budget", "risks"))
        self.assertEqual(report.repair_strategy.strategy_id, "block_premature_completion")

    def test_6_and_7_repair_strategy_and_measurable_quality_improvement(self) -> None:
        progress = {
            "status": "in_progress",
            "stage": "analysis",
            "missing_items": ["budget", "risks"],
            "completion_basis": None,
        }
        ext_ev = EvidenceRecord(
            evidence_id="fc-1",
            claim_text="Kira getirisi yıllık %4 civarındadır.",
            verdict="supported",
            source="https://example.org/kira",
            source_type="external_fact_check",
        )
        initial_text = "Kesinlikle ev almalısın, kira getirisi her zaman %20 olur."
        initial_report = audit_response(
            initial_text,
            evidence=[ext_ev],
            purpose="compare",
            progress=progress,
            context_key="topic:ev-mi-kira-mi",
        )

        repaired_text = (
            "Kira getirisi yıllık %4 civarındadır. "
            "Ancak bütçe ve riskler henüz bilinmiyor; ev almak ile kirada kalmak arasında karşılaştırma yaparken avantaj ve dezavantajlar bu eksik verilere bağlıdır."
        )
        revised_report = audit_response(
            repaired_text,
            evidence=[ext_ev],
            purpose="compare",
            progress=progress,
            context_key="topic:ev-mi-kira-mi",
        )
        comparison = compare_audits(initial_report, revised_report)
        self.assertTrue(comparison.improved)
        self.assertGreater(comparison.quality_delta, 0.30)
        self.assertGreater(comparison.grounding_delta, 0.0)
        self.assertGreater(comparison.purpose_delta, 0.0)
        self.assertIn("purpose_mismatch", comparison.resolved_issues)
        self.assertIn("missing_info_ignored", comparison.resolved_issues)


class Faz14IntegrationAndIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = os.environ.get("KONSUL_DB_PATH")
        os.environ["KONSUL_DB_PATH"] = str(Path(self._tmp.name) / "faz14.db")
        import engine
        import neuro_bridge
        import app as app_mod

        self.engine = engine
        self.neuro_bridge = neuro_bridge
        self.app_mod = app_mod
        engine.DB_PATH = Path(os.environ["KONSUL_DB_PATH"])
        engine.init_database()
        neuro_bridge.reset_all_seats()
        self.client = TestClient(app_mod.app)

    def tearDown(self) -> None:
        self.neuro_bridge.reset_all_seats()
        if self._old_db is None:
            os.environ.pop("KONSUL_DB_PATH", None)
        else:
            os.environ["KONSUL_DB_PATH"] = self._old_db
        try:
            self._tmp.cleanup()
        except OSError:
            pass

    def test_8_cross_topic_isolation_and_api_audit_flow(self) -> None:
        sid_ev = "sess-faz14-ev"
        sid_borc = "sess-faz14-borc"
        tok_ev = "tok-ev-secret-123"
        tok_borc = "tok-borc-secret-456"

        self.client.post("/api/session/start", json={
            "session_id": sid_ev,
            "topic": self.app_mod.TOPICS["ev-mi-kira-mi"]["question"],
            "owner_token": tok_ev,
            "purpose": "compare",
        })
        self.client.post("/api/session/start", json={
            "session_id": sid_borc,
            "topic": self.app_mod.TOPICS["borc-kapatma"]["question"],
            "owner_token": tok_borc,
            "purpose": "plan",
        })
        self.engine.record_fact_check(
            "Kira getirisi yıllık %4 civarındadır.",
            "doğrulandı",
            "https://example.org/kira",
            session_id=sid_ev,
        )

        # Unauthorized audit must be rejected with 403
        unauth = self.client.post("/api/neuro/audit", json={
            "session_id": sid_ev,
            "response_text": "Kesinlikle ev almalısın.",
        })
        self.assertEqual(unauth.status_code, 403)

        # Authorized before/after comparison on ev-mi-kira-mi
        res = self.client.post(
            "/api/neuro/audit",
            headers={"X-Owner-Token": tok_ev},
            json={
                "session_id": sid_ev,
                "seat": "A",
                "character_id": "ilber",
                "response_text": "Kesinlikle ev almalısın, getiri her zaman %25.",
                "revised_text": (
                    "Ev almak ve kirada kalmak arasında karşılaştırma yaparken avantaj ve dezavantajlar tartılmalıdır. "
                    "Kira getirisi yıllık %4 civarındadır. "
                    "Ancak ek bütçe verisi bilinmiyor."
                ),
            },
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["comparison"]["improved"])
        self.assertGreater(data["comparison"]["quality_delta"], 0.0)

        # Stored audit list works with owner token and is isolated per session
        audits_ev = self.client.get(f"/api/session/{sid_ev}/audits", headers={"X-Owner-Token": tok_ev})
        self.assertEqual(audits_ev.status_code, 200)
        self.assertEqual(len(audits_ev.json()["audits"]), 1)

        audits_borc = self.client.get(f"/api/session/{sid_borc}/audits", headers={"X-Owner-Token": tok_borc})
        self.assertEqual(audits_borc.status_code, 200)
        self.assertEqual(len(audits_borc.json()["audits"]), 0)

        # Record negative outcome on ev-mi-kira-mi and verify borc-kapatma predictor is untouched
        self.neuro_bridge.step_character(
            "A", "ilber", sid_ev, "Ev mi kira mı?",
            context_key="topic:ev-mi-kira-mi", purpose="compare",
        )
        self.neuro_bridge.record_outcome(
            "ilber", sid_ev, 0.05, stance="yalin_gercekci_cozumleme",
            context_key="topic:ev-mi-kira-mi",
        )
        snap_borc = self.neuro_bridge.step_character(
            "A", "ilber", sid_borc, "Borç kapatma sırası?",
            context_key="topic:borc-kapatma", purpose="plan",
        )
        self.assertEqual(snap_borc["context_key"], "topic:borc-kapatma")
        self.assertEqual(snap_borc["prediction_observations"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
