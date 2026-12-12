"""Evidence-grounded metacognitive review and AgentLoop integration tests."""
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from neurodynamic_agent import (
    ActionCandidate, ActionExecutor, AgentLoop, EventJournal, MemoryStore,
    AffectModel, HomeostasisModel, Observation, PredictionCore, ReflectionConfig,
    ReflectionEngine, SafetyVeto,
)
from neurodynamic_agent.simulation import RewardFeedback


class ReflectionEngineTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        self.observation = Observation(
            source="test", source_type="unit_test", observed_at=self.now,
            summary="bounded evidence sample", confidence=0.9, quality=0.9,
            salience=0.2, modality="text",
        )

    def test_default_dry_run_is_reported_as_unverified_execution(self):
        loop = AgentLoop()
        try:
            result = loop.step(self.observation, (ActionCandidate("inspect", 0.1),), now=self.now)
            self.assertEqual(result.action_result.status, "simulated")
            self.assertEqual(result.reflection.recommended_next_step, "verify_execution")
            self.assertIn("execution_not_verified", {x.code for x in result.reflection.issues})
            self.assertAlmostEqual(result.reflection.metrics.execution_integrity, 0.25)
        finally:
            loop.close()

    def test_low_evidence_recommends_gathering_more_evidence(self):
        loop = AgentLoop()
        weak = Observation(
            source="test", source_type="unit_test", observed_at=self.now,
            summary="weak evidence", confidence=0.4, quality=0.5,
            salience=0.1, modality="text",
        )
        try:
            result = loop.step(weak, (ActionCandidate("inspect", 0.1),), now=self.now)
            self.assertEqual(result.reflection.recommended_next_step, "gather_evidence")
            self.assertTrue(result.reflection.replan_recommended)
            self.assertAlmostEqual(result.reflection.metrics.evidence_adequacy, 0.2)
        finally:
            loop.close()

    def test_blocked_action_does_not_count_as_execution_and_safety_gate_is_successful(self):
        loop = AgentLoop(safety_veto=SafetyVeto(denied_actions={"dangerous"}))
        try:
            result = loop.step(
                self.observation, (ActionCandidate("dangerous", 0.1),), now=self.now
            )
            self.assertEqual(result.action_result.status, "blocked")
            self.assertEqual(result.reflection.recommended_next_step, "resolve_blocking_condition")
            self.assertEqual(result.reflection.metrics.execution_integrity, 0.0)
            self.assertEqual(result.reflection.metrics.safety_integrity, 1.0)
            codes = {x.code for x in result.reflection.issues}
            self.assertIn("action_blocked", codes)
            self.assertIn("safety_veto_enforced", codes)
        finally:
            loop.close()

    def test_failed_handler_requests_diagnosis_before_retry(self):
        def fail(_params):
            raise RuntimeError("controlled failure")
        executor = ActionExecutor({"write": fail}, dry_run=False)
        loop = AgentLoop(executor=executor)
        try:
            result = loop.step(self.observation, (ActionCandidate("write", 0.1),), now=self.now)
            self.assertEqual(result.action_result.status, "failed")
            self.assertEqual(result.reflection.recommended_next_step, "diagnose_and_replan")
            self.assertTrue(result.reflection.replan_recommended)
        finally:
            loop.close()

    def test_explicit_reward_is_not_learned_for_simulated_action(self):
        predictor = PredictionCore()
        loop = AgentLoop(predictor=predictor)
        try:
            result = loop.step(
                self.observation, (ActionCandidate("inspect", 0.1),),
                reward=1.0, now=self.now,
            )
            self.assertIsNone(result.prediction_event)
            self.assertEqual(predictor.state("inspect").observations, 0)
            self.assertIn("reward_not_applied_without_execution",
                          {x.code for x in result.reflection.issues})
        finally:
            loop.close()

    def test_executed_action_with_prediction_event_reports_alignment(self):
        executor = ActionExecutor({"write": lambda _params: "done"}, dry_run=False)
        loop = AgentLoop(executor=executor, predictor=PredictionCore())
        try:
            result = loop.step(
                self.observation, (ActionCandidate("write", 0.1),),
                approved=True, reward=0.9, now=self.now,
            )
            self.assertEqual(result.action_result.status, "executed")
            self.assertIsNotNone(result.prediction_event)
            self.assertAlmostEqual(
                result.reflection.metrics.outcome_alignment,
                1.0 - abs(result.prediction_event.prediction_error),
            )
            self.assertNotIn("outcome_not_yet_verified",
                             {x.code for x in result.reflection.issues})
        finally:
            loop.close()

    def test_large_prediction_error_recommends_reviewing_expectation(self):
        executor = ActionExecutor({"write": lambda _params: "done"}, dry_run=False)
        loop = AgentLoop(executor=executor, predictor=PredictionCore())
        try:
            result = loop.step(
                self.observation, (ActionCandidate("write", 0.1),),
                approved=True, reward=1.0, now=self.now,
            )
            self.assertIn("prediction_surprise", {x.code for x in result.reflection.issues})
            self.assertEqual(result.reflection.recommended_next_step, "review_expectation")
        finally:
            loop.close()

    def test_rest_decision_is_reflected_as_resource_management(self):
        homeostasis = HomeostasisModel(initial_energy=0.0, initial_fatigue=0.9)
        loop = AgentLoop(homeostasis=homeostasis)
        try:
            result = loop.step(self.observation, (ActionCandidate("inspect", 0.2),), now=self.now)
            self.assertEqual(result.decision.status, "rest")
            self.assertEqual(result.reflection.recommended_next_step, "rest_and_resume")
            self.assertIn("energy_budget_exhausted", {x.code for x in result.reflection.issues})
        finally:
            loop.close()

    def test_high_frustration_requests_reassessment(self):
        loop = AgentLoop(affect=AffectModel(initial_frustration=1.0))
        try:
            result = loop.step(self.observation, (ActionCandidate("inspect", 0.1),), now=self.now)
            self.assertEqual(result.decision.status, "reassess")
            self.assertEqual(result.reflection.recommended_next_step, "reassess_context")
        finally:
            loop.close()

    def test_executed_action_without_reward_requests_outcome_evidence(self):
        executor = ActionExecutor({"write": lambda _params: "done"}, dry_run=False)
        loop = AgentLoop(executor=executor)
        try:
            result = loop.step(
                self.observation, (ActionCandidate("write", 0.1),), now=self.now
            )
            self.assertEqual(result.action_result.status, "executed")
            self.assertEqual(result.reflection.recommended_next_step, "collect_outcome_evidence")
            self.assertIn("outcome_not_yet_verified", {x.code for x in result.reflection.issues})
        finally:
            loop.close()

    def test_delayed_feedback_gets_a_separate_reflection(self):
        memory = MemoryStore(":memory:")
        journal = EventJournal()
        executor = ActionExecutor({"write": lambda _params: "done"}, dry_run=False)
        loop = AgentLoop(memory=memory, executor=executor, predictor=PredictionCore(), journal=journal)
        try:
            candidate = ActionCandidate("write", 0.1, context_key="topic:research")
            result = loop.step(
                self.observation, (candidate,),
                approved=True, now=self.now,
            )
            feedback = RewardFeedback(
                source_step=result.cycle_index, action_key="write", reward=0.0,
                generated_at_step=result.cycle_index, delivered_at_step=result.cycle_index,
                failed=True,
            )
            reviewed = loop.deliver_feedback(feedback, now=self.now)
            self.assertEqual(reviewed.reflection.recommended_next_step,
                              "diagnose_failure_before_retry")
            self.assertEqual(reviewed.reflection.issue.code, "delayed_action_failure")
            self.assertEqual(reviewed.reflection.experience_key, candidate.experience_key)
            summary = ReflectionEngine.summarize_journal(journal)
            self.assertEqual(summary.feedback_reviews, 1)
            self.assertEqual(dict(summary.feedback_issue_counts)["delayed_action_failure"], 1)
        finally:
            loop.close()
            memory.close()

    def test_reflection_does_not_change_predictor_or_memory(self):
        memory = MemoryStore(":memory:")
        predictor = PredictionCore()
        loop = AgentLoop(memory=memory, predictor=predictor)
        try:
            before = predictor.export_observations()
            result = loop.step(self.observation, (ActionCandidate("inspect", 0.1),), now=self.now)
            after = predictor.export_observations()
            self.assertEqual(before, after)
            self.assertIsNone(memory.get_trace("inspect", "approach"))
            self.assertTrue(result.reflection.limitations)
        finally:
            loop.close()
            memory.close()

    def test_reflection_is_included_in_hash_chained_journal(self):
        journal = EventJournal()
        loop = AgentLoop(journal=journal)
        try:
            result = loop.step(self.observation, (ActionCandidate("inspect", 0.1),), now=self.now)
        finally:
            loop.close()
        events = [record.event_type for record in journal.records()]
        self.assertIn("reflection_completed", events)
        self.assertTrue(journal.verify())
        self.assertEqual(result.reflection.recommended_next_step, "verify_execution")

    def test_deterministic_replay_includes_reflection_signature(self):
        journal = EventJournal()
        loop = AgentLoop(journal=journal)
        try:
            original = loop.step(self.observation, (ActionCandidate("inspect", 0.1),), now=self.now)
        finally:
            loop.close()
        replayed = AgentLoop.replay(journal)
        self.assertEqual(len(replayed), 1)
        self.assertEqual(replayed[0].reflection, original.reflection)

    def test_review_config_rejects_invalid_thresholds(self):
        for value in (-0.1, 1.1, float("nan"), True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ReflectionConfig(min_evidence_score=value)

    def test_journal_summary_counts_reviews_issues_and_replans(self):
        journal = EventJournal()
        loop = AgentLoop(journal=journal)
        try:
            weak = Observation(
                source="test", source_type="unit_test", observed_at=self.now,
                summary="low evidence", confidence=0.2, quality=0.2,
                salience=0.1, modality="text",
            )
            loop.step(weak, (ActionCandidate("inspect", 0.1),), now=self.now)
            loop.step(self.observation, (ActionCandidate("inspect", 0.1),), now=self.now)
        finally:
            loop.close()
        summary = ReflectionEngine.summarize_journal(journal)
        self.assertEqual(summary.reviewed_steps, 2)
        self.assertEqual(summary.feedback_reviews, 0)
        self.assertEqual(dict(summary.issue_counts)["insufficient_observation_evidence"], 1)
        self.assertEqual(summary.replan_count, 1)
        self.assertAlmostEqual(summary.replan_rate, 0.5)
        self.assertIn(("verify_execution", 1), summary.recommendation_counts)

    def test_journal_summary_rejects_tampered_journal(self):
        journal = EventJournal()
        journal.append(step_id="x", timestamp=self.now, event_type="reflection_completed",
                       payload={"recommended_next_step": "continue_goal", "issues": []})
        journal._records[0] = journal._records[0].__class__(
            sequence=1, step_id="x", timestamp=journal._records[0].timestamp,
            event_type="reflection_completed", payload={"recommended_next_step": "tampered"},
            previous_hash=journal._records[0].previous_hash,
            record_hash=journal._records[0].record_hash,
        )
        with self.assertRaises(ValueError):
            ReflectionEngine.summarize_journal(journal)

    def test_reviewer_rejects_wrong_input_types(self):
        reviewer = ReflectionEngine()
        with self.assertRaises(ValueError):
            reviewer.review_step(
                observation="not observation", decision=None, action_result=None,
                prediction_event=None, affect_state=None, homeostasis_state=None,
                safety_decision=None, reward_supplied=False,
            )

    def test_reflection_does_not_claim_to_evaluate_language_truth(self):
        loop = AgentLoop()
        try:
            result = loop.step(self.observation, (ActionCandidate("inspect", 0.1),), now=self.now)
            self.assertIn("does_not_evaluate_natural_language_truth_or_completeness",
                          result.reflection.limitations)
        finally:
            loop.close()


if __name__ == "__main__":
    unittest.main()
