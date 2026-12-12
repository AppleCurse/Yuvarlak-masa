"""Faz 12: explicit goal-progress tracking and conservative completion semantics."""
import os
import tempfile
import unittest
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ["KONSUL_DB_PATH"] = str(Path(_TMP.name) / "faz12.db")

import app
import engine


class GoalProgressTests(unittest.TestCase):
    def setUp(self):
        self.sid = "faz12-session"
        self.owner = "faz12-owner-token-very-long"
        with engine.get_db() as conn:
            conn.execute("DELETE FROM session_progress WHERE session_id=?", (self.sid,))
            conn.execute("DELETE FROM sessions WHERE id=?", (self.sid,))
        engine.create_session(self.sid, "İş değişikliği", owner_token=self.owner, purpose="decide")

    def test_absent_progress_is_not_assumed_complete(self):
        progress = engine.get_session_progress(self.sid)
        self.assertEqual(progress["status"], "not_started")
        self.assertIsNone(progress["completion_basis"])

    def test_progress_persists_allowlisted_missing_items_and_next_step(self):
        saved = engine.set_session_progress(self.sid, {
            "status": "in_progress", "stage": "gathering",
            "missing_items": ["budget", "timeline"],
            "next_step": "gather_evidence", "completion_basis": None,
        })
        loaded = engine.get_session_progress(self.sid)
        self.assertEqual(saved["missing_items"], ["budget", "timeline"])
        self.assertEqual(loaded["next_step"], "gather_evidence")

    def test_completion_requires_explicit_basis_and_no_missing_items(self):
        base = {"status": "completed", "stage": "review", "missing_items": [],
                "next_step": "none"}
        with self.assertRaises(ValueError):
            engine.set_session_progress(self.sid, base)
        with self.assertRaises(ValueError):
            engine.set_session_progress(self.sid, {**base, "completion_basis": "user_confirmed",
                                                   "missing_items": ["evidence"]})
        saved = engine.set_session_progress(self.sid, {**base, "completion_basis": "user_confirmed"})
        self.assertEqual(saved["status"], "completed")
        with self.assertRaises(ValueError):
            engine.normalize_session_progress({**base, "completion_basis": "evidence_verified"})

    def test_unknown_codes_and_duplicate_missing_items_are_rejected(self):
        for data in (
            {"status": "done", "stage": "review", "missing_items": [], "next_step": "none"},
            {"status": "in_progress", "stage": "magic", "missing_items": [], "next_step": "none"},
            {"status": "in_progress", "stage": "analysis", "missing_items": ["private text"], "next_step": "none"},
            {"status": "in_progress", "stage": "analysis", "missing_items": ["budget", "budget"], "next_step": "none"},
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                engine.normalize_session_progress(data)

    def test_progress_api_enforces_session_owner_and_validation(self):
        from fastapi.testclient import TestClient
        with TestClient(app.app) as client:
            denied = client.put("/api/session/progress", json={"session_id": self.sid, "progress": {}})
            headers = {"X-Owner-Token": self.owner}
            invalid = client.put("/api/session/progress", headers=headers, json={
                "session_id": self.sid,
                "progress": {"status": "completed", "stage": "review", "missing_items": [], "next_step": "none"},
            })
            saved = client.put("/api/session/progress", headers=headers, json={
                "session_id": self.sid,
                "progress": {"status": "blocked", "stage": "analysis", "missing_items": ["evidence"],
                             "next_step": "gather_evidence"},
            })
            loaded = client.get(f"/api/session/{self.sid}/progress", headers=headers)
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(loaded.json()["progress"]["status"], "blocked")

    def test_progress_reaches_live_prompt_and_warns_against_false_completion(self):
        engine.set_session_progress(self.sid, {
            "status": "in_progress", "stage": "analysis", "missing_items": ["evidence"],
            "next_step": "gather_evidence",
        })
        messages = [{"role": "system", "content": "Temel yönerge"},
                    {"role": "user", "content": "Bir sonraki adım ne?"}]
        result = app._prepare_cognitive_messages(messages, "A", "faz12-character", self.sid)
        system = result[0]["content"]
        self.assertIn("GÖREV İLERLEME DURUMU", system)
        self.assertIn("kanıtlar", system)
        self.assertIn("eksik", system)
        self.assertIn("Tamamlandığını varsayma", system)


if __name__ == "__main__":
    unittest.main()
