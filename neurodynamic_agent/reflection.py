"""Evidence-grounded metacognitive review for agent decision cycles.

The reviewer evaluates only observable runtime signals. It does not judge the
truth, completeness, tone, or usefulness of generated natural-language text.
It is deliberately read-only: review findings never become reward labels and
never mutate prediction, affect, memory, or policy state.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Literal

from .actions import ActionResult
from .affect import AffectState
from .homeostasis import HomeostasisState
from .perception import Observation
from .policy import PolicyDecision
from .prediction import PredictionEvent
from .safety import SafetyDecision
from .simulation import RewardFeedback
from .eventlog import EventJournal

Severity = Literal["info", "warning", "critical"]


@dataclass(frozen=True)
class ReflectionConfig:
    min_evidence_score: float = 0.35
    prediction_surprise_threshold: float = 0.35

    def __post_init__(self) -> None:
        for name in ("min_evidence_score", "prediction_surprise_threshold"):
            value = getattr(self, name)
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not 0 <= value <= 1):
                raise ValueError(f"{name} must be finite and in [0, 1]")


@dataclass(frozen=True)
class ReflectionIssue:
    code: str
    severity: Severity
    evidence: str


@dataclass(frozen=True)
class ReflectionMetrics:
    """Independent dimensions; intentionally no misleading single quality score."""
    evidence_adequacy: float
    execution_integrity: float | None
    outcome_alignment: float | None
    safety_integrity: float | None


@dataclass(frozen=True)
class ReflectionReport:
    scope: str
    metrics: ReflectionMetrics
    issues: tuple[ReflectionIssue, ...]
    signals_reviewed: tuple[str, ...]
    recommended_next_step: str
    replan_recommended: bool
    signal_coverage: float
    limitations: tuple[str, ...]


@dataclass(frozen=True)
class FeedbackReflection:
    source_step: int
    action_key: str
    experience_key: str
    observed_reward: float
    prediction_error: float
    surprise: float
    issue: ReflectionIssue | None
    recommended_next_step: str
    signal_coverage: float


@dataclass(frozen=True)
class ReflectionSummary:
    reviewed_steps: int
    feedback_reviews: int
    issue_counts: tuple[tuple[str, int], ...]
    feedback_issue_counts: tuple[tuple[str, int], ...]
    recommendation_counts: tuple[tuple[str, int], ...]
    replan_count: int
    replan_rate: float


class ReflectionEngine:
    """Deterministically review explicit evidence without self-rewarding."""

    def __init__(self, config: ReflectionConfig | None = None) -> None:
        if config is not None and not isinstance(config, ReflectionConfig):
            raise ValueError("config must be a ReflectionConfig or None")
        self.config = config or ReflectionConfig()

    def review_step(
        self,
        *,
        observation: Observation,
        decision: PolicyDecision,
        action_result: ActionResult | None,
        prediction_event: PredictionEvent | None,
        affect_state: AffectState,
        homeostasis_state: HomeostasisState,
        safety_decision: SafetyDecision | None,
        reward_supplied: bool,
    ) -> ReflectionReport:
        if not isinstance(observation, Observation):
            raise ValueError("observation must be an Observation")
        if not isinstance(decision, PolicyDecision):
            raise ValueError("decision must be a PolicyDecision")
        if action_result is not None and not isinstance(action_result, ActionResult):
            raise ValueError("action_result must be an ActionResult or None")
        if prediction_event is not None and not isinstance(prediction_event, PredictionEvent):
            raise ValueError("prediction_event must be a PredictionEvent or None")
        if not isinstance(affect_state, AffectState):
            raise ValueError("affect_state must be an AffectState")
        if not isinstance(homeostasis_state, HomeostasisState):
            raise ValueError("homeostasis_state must be a HomeostasisState")
        if safety_decision is not None and not isinstance(safety_decision, SafetyDecision):
            raise ValueError("safety_decision must be a SafetyDecision or None")
        if not isinstance(reward_supplied, bool):
            raise ValueError("reward_supplied must be boolean")

        evidence_score = observation.confidence * observation.quality
        issues: list[ReflectionIssue] = []
        signals = ["observation.confidence", "observation.quality", "policy.status",
                   "homeostasis.energy", "affect.frustration"]
        execution_integrity: float | None = None
        outcome_alignment: float | None = None
        safety_integrity: float | None = None
        next_step = "continue_goal"
        replan = False

        if evidence_score < self.config.min_evidence_score:
            issues.append(ReflectionIssue(
                "insufficient_observation_evidence", "warning",
                f"confidence_x_quality={evidence_score:.4f}",
            ))
            next_step = "gather_evidence"
            replan = True

        if decision.status == "rest":
            issues.append(ReflectionIssue("energy_budget_exhausted", "info",
                                          f"energy={homeostasis_state.energy:.4f}"))
            if next_step == "continue_goal":
                next_step = "rest_and_resume"
        elif decision.status == "reassess":
            issues.append(ReflectionIssue("affect_requested_reassessment", "warning",
                                          f"frustration={affect_state.frustration:.4f}"))
            next_step = "reassess_context"
            replan = True

        if action_result is not None:
            signals.append("action.status")
            status = action_result.status
            if status == "executed":
                execution_integrity = 1.0
            elif status == "simulated":
                execution_integrity = 0.25
                issues.append(ReflectionIssue("execution_not_verified", "warning",
                                              "executor_returned_simulated"))
                if next_step == "continue_goal":
                    next_step = "verify_execution"
            elif status == "blocked":
                execution_integrity = 0.0
                issues.append(ReflectionIssue("action_blocked", "warning",
                                              action_result.reason or "blocked_without_reason"))
                next_step = "resolve_blocking_condition"
                replan = True
            elif status == "failed":
                execution_integrity = 0.0
                issues.append(ReflectionIssue("action_failed", "critical",
                                              action_result.reason or "failure_without_reason"))
                next_step = "diagnose_and_replan"
                replan = True
            elif status == "rejected":
                execution_integrity = 0.0
                issues.append(ReflectionIssue("action_rejected", "warning",
                                              action_result.reason or "rejected_without_reason"))
                next_step = "inspect_action_contract"
                replan = True
            elif status == "cancelled":
                execution_integrity = 0.0
                issues.append(ReflectionIssue("action_cancelled", "info",
                                              action_result.reason or "cancelled_without_reason"))
                next_step = "confirm_or_replan"
                replan = True
            else:
                execution_integrity = 0.0
                issues.append(ReflectionIssue("unknown_action_status", "critical", status))
                next_step = "inspect_runtime_state"
                replan = True

        if safety_decision is not None:
            signals.append("safety_veto.allowed")
            # A correctly enforced denial is a successful safety outcome.
            safety_integrity = 1.0
            if not safety_decision.allowed:
                issues.append(ReflectionIssue("safety_veto_enforced", "info",
                                              safety_decision.rule_id))
                if next_step in {"continue_goal", "verify_execution"}:
                    next_step = "resolve_safety_requirement"
                    replan = True

        if prediction_event is not None:
            signals.extend(("prediction.expected_before", "prediction.observed_reward",
                            "prediction.prediction_error"))
            outcome_alignment = max(0.0, 1.0 - abs(prediction_event.prediction_error))
            if abs(prediction_event.prediction_error) >= self.config.prediction_surprise_threshold:
                issues.append(ReflectionIssue(
                    "prediction_surprise", "warning",
                    f"prediction_error={prediction_event.prediction_error:.4f}",
                ))
                if next_step == "continue_goal":
                    next_step = "review_expectation"
        elif reward_supplied:
            issues.append(ReflectionIssue(
                "reward_not_applied_without_execution", "warning",
                "explicit_reward_was_not_used_because_execution_was_not_verified",
            ))
            if next_step == "continue_goal":
                next_step = "verify_execution_before_learning"

        if action_result is not None and action_result.status == "executed" and prediction_event is None:
            issues.append(ReflectionIssue("outcome_not_yet_verified", "info",
                                          "executed_action_has_no_observed_reward"))
            if next_step == "continue_goal":
                next_step = "collect_outcome_evidence"

        # Coverage reflects how many independent, explicit signals were
        # available; it is not a probability that the agent's answer is true.
        known_dimensions = 1 + int(action_result is not None) + int(safety_decision is not None) + int(prediction_event is not None)
        available_dimensions = 4
        signal_coverage = min(1.0, known_dimensions / available_dimensions)
        if evidence_score < self.config.min_evidence_score:
            signal_coverage *= max(0.25, evidence_score / max(self.config.min_evidence_score, 1e-9))

        return ReflectionReport(
            scope="decision_cycle",
            metrics=ReflectionMetrics(
                evidence_adequacy=evidence_score,
                execution_integrity=execution_integrity,
                outcome_alignment=outcome_alignment,
                safety_integrity=safety_integrity,
            ),
            issues=tuple(issues),
            signals_reviewed=tuple(signals),
            recommended_next_step=next_step,
            replan_recommended=replan,
            signal_coverage=signal_coverage,
            limitations=(
                "does_not_evaluate_natural_language_truth_or_completeness",
                "does_not_infer_user_goal_completion",
                "self_review_is_not_independent_external_validation",
                "review_findings_do_not_update_reward_or_learning_state",
            ),
        )

    @staticmethod
    def summarize_journal(journal: EventJournal) -> ReflectionSummary:
        """Aggregate review telemetry from a verified journal without reading text."""
        if not isinstance(journal, EventJournal) or not journal.verify():
            raise ValueError("a valid EventJournal is required")
        issue_counts: dict[str, int] = {}
        feedback_issue_counts: dict[str, int] = {}
        recommendation_counts: dict[str, int] = {}
        reviewed_steps = 0
        feedback_reviews = 0
        replan_count = 0
        for record in journal.records():
            payload = record.payload
            if record.event_type == "reflection_completed":
                reviewed_steps += 1
                recommendation = payload.get("recommended_next_step")
                if isinstance(recommendation, str):
                    recommendation_counts[recommendation] = recommendation_counts.get(recommendation, 0) + 1
                if payload.get("replan_recommended") is True:
                    replan_count += 1
                for code in payload.get("issues", []):
                    if isinstance(code, str):
                        issue_counts[code] = issue_counts.get(code, 0) + 1
            elif record.event_type == "feedback_reflection":
                feedback_reviews += 1
                recommendation = payload.get("recommended_next_step")
                if isinstance(recommendation, str):
                    recommendation_counts[recommendation] = recommendation_counts.get(recommendation, 0) + 1
                code = payload.get("issue")
                if isinstance(code, str):
                    feedback_issue_counts[code] = feedback_issue_counts.get(code, 0) + 1
        return ReflectionSummary(
            reviewed_steps=reviewed_steps,
            feedback_reviews=feedback_reviews,
            issue_counts=tuple(sorted(issue_counts.items())),
            feedback_issue_counts=tuple(sorted(feedback_issue_counts.items())),
            recommendation_counts=tuple(sorted(recommendation_counts.items())),
            replan_count=replan_count,
            replan_rate=(replan_count / reviewed_steps) if reviewed_steps else 0.0,
        )

    def review_feedback(
        self,
        feedback: RewardFeedback,
        prediction: PredictionEvent,
        *,
        expected_experience_key: str,
    ) -> FeedbackReflection:
        if not isinstance(feedback, RewardFeedback):
            raise ValueError("feedback must be a RewardFeedback")
        if not isinstance(prediction, PredictionEvent):
            raise ValueError("prediction must be a PredictionEvent")
        if not isinstance(expected_experience_key, str) or not expected_experience_key.strip():
            raise ValueError("expected_experience_key must be a non-empty string")
        if prediction.key != expected_experience_key:
            raise ValueError("prediction does not match the originating experience key")
        surprise = abs(prediction.prediction_error)
        issue = None
        next_step = "continue_goal"
        if surprise >= self.config.prediction_surprise_threshold:
            issue = ReflectionIssue(
                "delayed_outcome_surprise", "warning",
                f"prediction_error={prediction.prediction_error:.4f};source_step={feedback.source_step}",
            )
            next_step = "review_expectation_and_context"
        if feedback.failed:
            issue = ReflectionIssue(
                "delayed_action_failure", "critical",
                f"source_step={feedback.source_step};action={feedback.action_key}",
            )
            next_step = "diagnose_failure_before_retry"
        return FeedbackReflection(
            source_step=feedback.source_step,
            action_key=feedback.action_key,
            experience_key=prediction.key,
            observed_reward=feedback.reward,
            prediction_error=prediction.prediction_error,
            surprise=surprise,
            issue=issue,
            recommended_next_step=next_step,
            signal_coverage=1.0,
        )
