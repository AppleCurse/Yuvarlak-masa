"""Live policy integration for learned approach/caution experience traces."""
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from neurodynamic_agent.agent_loop import AgentLoop
from neurodynamic_agent.actions import ActionExecutor
from neurodynamic_agent.eventlog import EventJournal
from neurodynamic_agent.memory import MemoryStore
from neurodynamic_agent.perception import Observation
from neurodynamic_agent.policy import ActionCandidate, CuriosityPolicy
from neurodynamic_agent.prediction import PredictionCore
from neurodynamic_agent.simulation import RewardFeedback


class LiveExperienceTraceTests(unittest.TestCase):
    def setUp(self):
        self.memory = MemoryStore(":memory:")
        self.now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        self.observation = Observation(
            source="test", source_type="test", observed_at=self.now,
            summary="neutral test observation", confidence=1.0, quality=1.0,
            salience=0.1, modality="text",
        )
        self.candidates = (
            ActionCandidate("alpha", 0.1),
            ActionCandidate("beta", 0.1),
        )

    def tearDown(self):
        self.memory.close()

    def test_live_agent_loop_uses_approach_and_caution_traces(self):
        self.memory.update_trace("alpha", direction="approach", evidence=1.0,
                                 learning_rate=0.2, now=self.now)
        self.memory.update_trace("beta", direction="caution", evidence=1.0,
                                 learning_rate=0.2, now=self.now)
        loop = AgentLoop(memory=self.memory, predictor=PredictionCore(),
                         policy=CuriosityPolicy(exploration_weight=0.0,
                                                energy_cost_weight=0.0))
        try:
            result = loop.step(self.observation, self.candidates, now=self.now)
            self.assertEqual(result.decision.selected_key, "alpha")
            scores = {item.key: item for item in result.decision.ranked_actions}
            self.assertAlmostEqual(scores["alpha"].approach_bonus, 0.024)
            self.assertAlmostEqual(scores["beta"].caution_penalty, 0.056)
        finally:
            loop.close()

    def test_no_trace_preserves_equal_score_deterministic_tie_break(self):
        policy = CuriosityPolicy(exploration_weight=0.0, energy_cost_weight=0.0)
        result = policy.decide(self.candidates, energy_level=1.0,
                               predictor=PredictionCore())
        self.assertEqual(result.selected_key, "alpha")
        self.assertEqual(result.ranked_actions[0].approach_bonus, 0.0)
        self.assertEqual(result.ranked_actions[0].caution_penalty, 0.0)

    def test_trace_values_outside_unit_interval_are_rejected(self):
        policy = CuriosityPolicy()
        with self.assertRaises(ValueError):
            policy.decide(self.candidates, energy_level=1.0,
                          predictor=PredictionCore(),
                          approach_traces={"alpha": 1.1})


    def test_same_action_keeps_contextual_traces_separate(self):
        work = ActionCandidate("alpha", 0.1, context_key="topic:work")
        personal = ActionCandidate("alpha", 0.1, context_key="topic:personal")
        self.memory.update_trace(work.experience_key, direction="approach", evidence=1.0,
                                 learning_rate=0.2, now=self.now)
        loop = AgentLoop(memory=self.memory, predictor=PredictionCore(),
                         policy=CuriosityPolicy(exploration_weight=0.0,
                                                energy_cost_weight=0.0))
        try:
            work_result = loop.step(self.observation, (work,), now=self.now)
            personal_result = loop.step(self.observation, (personal,), now=self.now)
            self.assertAlmostEqual(work_result.decision.ranked_actions[0].approach_bonus, 0.024)
            self.assertEqual(personal_result.decision.ranked_actions[0].approach_bonus, 0.0)
            self.assertIsNone(self.memory.get_trace("alpha", "approach"))
        finally:
            loop.close()

    def test_delayed_feedback_updates_original_context_not_later_context(self):
        executor = ActionExecutor({"alpha": lambda _params: "ok"}, dry_run=False)
        loop = AgentLoop(memory=self.memory, predictor=PredictionCore(), executor=executor,
                         policy=CuriosityPolicy(exploration_weight=0.0,
                                                energy_cost_weight=0.0))
        first = ActionCandidate("alpha", 0.1, context_key="topic:work")
        later = ActionCandidate("alpha", 0.1, context_key="topic:personal")
        try:
            first_result = loop.step(self.observation, (first,), now=self.now)
            later_result = loop.step(self.observation, (later,), now=self.now)
            self.assertEqual(first_result.action_result.status, "executed")
            self.assertEqual(later_result.action_result.status, "executed")
            loop.deliver_feedback(RewardFeedback(
                source_step=first_result.cycle_index, action_key="alpha", reward=1.0,
                generated_at_step=first_result.cycle_index, delivered_at_step=2, failed=False,
            ), now=self.now)
            self.assertIsNotNone(self.memory.get_trace(first.experience_key, "approach"))
            self.assertIsNone(self.memory.get_trace(later.experience_key, "approach"))
            self.assertEqual(loop.predictor.state(first.experience_key).observations, 1)
            self.assertEqual(loop.predictor.state(later.experience_key).observations, 0)
        finally:
            loop.close()

    def test_prediction_learning_is_separated_by_context(self):
        work = ActionCandidate("alpha", 0.1, context_key="topic:work")
        personal = ActionCandidate("alpha", 0.1, context_key="topic:personal")
        predictor = PredictionCore()
        predictor.observe(work.experience_key, 1.0)
        policy = CuriosityPolicy(exploration_weight=0.0, energy_cost_weight=0.0)
        work_decision = policy.decide(
            (work,), energy_level=1.0, predictor=predictor,
        )
        personal_decision = policy.decide(
            (personal,), energy_level=1.0, predictor=predictor,
        )
        self.assertAlmostEqual(work_decision.ranked_actions[0].expected_reward, 0.6)
        self.assertAlmostEqual(personal_decision.ranked_actions[0].expected_reward, 0.5)

    def test_context_key_validation(self):
        with self.assertRaises(ValueError):
            ActionCandidate("alpha", 0.1, context_key=" ")
        with self.assertRaises(ValueError):
            ActionCandidate("alpha", 0.1, context_key="x" * 129)


    def test_context_key_survives_deterministic_journal_replay(self):
        journal = EventJournal()
        loop = AgentLoop(memory=self.memory, predictor=PredictionCore(), journal=journal,
                         policy=CuriosityPolicy(exploration_weight=0.0,
                                                energy_cost_weight=0.0))
        try:
            original = loop.step(
                self.observation,
                (ActionCandidate("alpha", 0.1, context_key="topic:work"),),
                now=self.now,
            )
        finally:
            loop.close()
        replayed = AgentLoop.replay(
            journal,
            loop_factory=lambda: AgentLoop(policy=CuriosityPolicy(
                exploration_weight=0.0, energy_cost_weight=0.0
            )),
        )
        self.assertEqual(len(replayed), 1)
        self.assertEqual(replayed[0].decision.selected_key, original.decision.selected_key)
        self.assertTrue(journal.verify())


if __name__ == "__main__":
    unittest.main()
