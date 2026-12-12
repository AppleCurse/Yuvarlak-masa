# -*- coding: utf-8 -*-
"""
KONSÜL 2.0 — Nörodinamik Bilişsel Köprü (neuro_bridge)

`neurodynamic_agent` (v0.7.4) çekirdeğini konsey konuşmalarında karakterlere bağlar.
Her sandalye için enerji, yorgunluk, tahmin hatası, epistemik merak,
duygulanım düzenlemesi (valans/uyarılma/frustrasyon) ve yeniden değerlendirme (reassess)
durumunu izler; sistem istemine insani konuşma ve düşünme direktifi üretir.
"""

from __future__ import annotations

import re
import json
from collections import OrderedDict
import threading
from contextlib import closing
from typing import Any, Dict, List

from neurodynamic_agent.affect import AffectModel
from neurodynamic_agent.homeostasis import HomeostasisModel
from neurodynamic_agent.memory import WorkingMemory
from neurodynamic_agent.policy import ActionCandidate, CuriosityPolicy
from neurodynamic_agent.prediction import PredictionCore
from neurodynamic_agent.response_audit import (
    MAX_REPAIR_ATTEMPTS,
    AttemptTelemetry,
    AutonomousAuditResult,
    EvidenceRecord,
    PriorTurn,
    ResponseAuditReport,
    audit_response,
    compare_audits,
    extract_user_input_evidence,
)

PURPOSE_DIRECTIVES: Dict[str, str] = {
    "understand": "Önce kavramları ve belirsizlikleri açıkla; erken hüküm verme.",
    "explore": "Önce ilgili bilgi boşluklarını ve makul seçenekleri keşfet.",
    "compare": "Seçenekleri aynı ölçütlerle karşılaştır; ödünleşimleri görünür kıl.",
    "assess_risks": "Önce olası zararları, belirsizlikleri ve başarısızlık koşullarını değerlendir.",
    "decide": "Kanıtları ve ölçütleri tart; gerekçeli, koşullu bir karar öner.",
    "plan": "Kararı uygulanabilir adımlara, bağımlılıklara ve kontrol noktalarına dönüştür.",
}


STANCE_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    "empatik_insani_bakis": {
        "energy_cost": 0.12,
        "label": "Empatik İnsani Bakış",
        "prompt": "Sorunun insan hayatındaki, acılarındaki, korkularındaki ve vicdanındaki gerçek karşılığına odaklan.",
    },
    "derin_sorgulama": {
        "energy_cost": 0.15,
        "label": "Derin Sorgulama",
        "prompt": "Yüzeydeki kalıpları soyup sorunun en can alıcı düğüm noktasını ve saklı çelişkisini kurcala.",
    },
    "oz_elestiri_ve_esneklik": {
        "energy_cost": 0.10,
        "label": "Öz Eleştiri ve Esneklik",
        "prompt": "Önceki konuşmacının iddialarını kanıtlarıyla değerlendir; haklı bulduğun nokta varsa açıkla, yoksa sırf uzlaşmak için katılma. Kendi varsayımlarını da sorgula.",
    },
    "yalin_gercekci_cozumleme": {
        "energy_cost": 0.08,
        "label": "Yalın Gerçekçi Çözümleme",
        "prompt": "Süslü kelimeleri ve büyük lafları bırakıp sokağın, gündelik hayatın çıplak gerçeğini yalın dille söyle.",
    },
}

ACTION_CANDIDATES = tuple(
    ActionCandidate(key=k, energy_cost=v["energy_cost"])
    for k, v in STANCE_DEFINITIONS.items()
)


def _estimate_cognitive_load(last_text: str) -> float:
    """Estimate attention demand from text shape; never infer reward from wording."""
    text = (last_text or "").strip()
    if not text:
        return 0.25
    length = len(text)
    questions = text.count("?")
    return min(0.95, 0.20 + (length / 1800.0) * 0.45 + min(3, questions) * 0.10)


def _validate_observed_reward(value: Any) -> float | None:
    """Accept only explicit, finite [0, 1] outcome feedback."""
    if value is None:
        return None
    import math
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("observed_reward must be None or a finite number in [0, 1]")
    if not math.isfinite(value) or value < 0 or value > 1:
        raise ValueError("observed_reward must be None or a finite number in [0, 1]")
    return float(value)


class SeatCognitiveAgent:
    """Tek bir konsey koltuğu için nörodinamik bilişsel durum yöneticisi."""

    def __init__(self, seat: str) -> None:
        self.seat = seat
        self.reset()

    def reset(self) -> None:
        self.predictor = PredictionCore(
            learning_rate=0.25,
            prior_expectation=0.55,
            curiosity_gain=0.30,
        )
        self.homeostasis = HomeostasisModel(
            initial_energy=0.85,
            initial_fatigue=0.10,
            recovery_per_rest_unit=0.14,
            fatigue_gain=0.16,
            fatigue_recovery_per_rest_unit=0.12,
        )
        self.affect = AffectModel(
            initial_valence=0.05,
            initial_arousal=0.15,
            initial_frustration=0.0,
        )
        self.policy = CuriosityPolicy(
            exploration_weight=0.35,
            energy_cost_weight=0.20,
            frustration_pause_threshold=0.85,
        )
        self.working_memory = WorkingMemory(capacity=16)
        self._last_stance: str = "yalin_gercekci_cozumleme"
        self._last_context_key: str | None = None
        self._last_purpose: str | None = None
        self._step_count: int = 0
        self._last_snapshot: Dict[str, Any] = self._build_snapshot("init", self._last_stance, "")

    def _build_snapshot(self, status: str, stance: str, directive: str) -> Dict[str, Any]:
        h = self.homeostasis.state()
        a = self.affect.state()
        experience_key = ActionCandidate(
            key=stance, energy_cost=STANCE_DEFINITIONS[stance]["energy_cost"],
            context_key=self._last_context_key,
        ).experience_key
        p = self.predictor.state(experience_key)
        return {
            "seat": self.seat,
            "step_count": self._step_count,
            "status": status,
            "stance": stance,
            "context_key": self._last_context_key,
            "purpose": self._last_purpose,
            "stance_label": STANCE_DEFINITIONS[stance]["label"],
            "energy": round(h.energy, 3),
            "fatigue": round(h.fatigue, 3),
            "capacity": round(h.capacity, 3),
            "homeostasis_mode": h.mode,
            "valence": round(a.valence, 3),
            "arousal": round(a.arousal, 3),
            "frustration": round(a.frustration, 3),
            "affect_mode": a.mode,
            "epistemic_uncertainty": round(p.epistemic_uncertainty, 3),
            "prediction_observations": p.observations,
            "working_memory_size": len(self.working_memory),
            "directive": directive,
        }

    def snapshot(self) -> Dict[str, Any]:
        return dict(self._last_snapshot)

    def step(
        self, last_text: str = "", *, observed_reward: float | None = None,
        context_key: str | None = None, purpose: str | None = None,
    ) -> Dict[str, Any]:
        self._step_count += 1
        reward = _validate_observed_reward(observed_reward)
        if context_key is not None:
            # Reuse ActionCandidate's validation and stable, non-raw context key contract.
            ActionCandidate("context_validation", 0.0, context_key=context_key)
        if purpose is not None and (
            not isinstance(purpose, str) or purpose not in PURPOSE_DIRECTIVES
        ):
            raise ValueError("unsupported cognitive purpose")
        prior_context_key = self._last_context_key
        cognitive_load = _estimate_cognitive_load(last_text)

        # Metnin onay/itiraz tonu sonuç değildir. Yalnızca açık sonuç geri bildirimi öğrenir.
        h_before = self.homeostasis.state()
        if reward is not None:
            prior_key = ActionCandidate(
                self._last_stance, STANCE_DEFINITIONS[self._last_stance]["energy_cost"],
                context_key=prior_context_key,
            ).experience_key
            pred_evt = self.predictor.observe(prior_key, reward)
            self.affect.update(
                pred_evt.prediction_error,
                significance=min(1.0, max(0.30, cognitive_load)),
                homeostasis=h_before,
            )
        a_state = self.affect.state()
        self._last_context_key = context_key
        self._last_purpose = purpose

        # 3. Politika kararı
        contextual_candidates = tuple(
            ActionCandidate(candidate.key, candidate.energy_cost, context_key=context_key)
            for candidate in ACTION_CANDIDATES
        )
        decision = self.policy.decide(
            contextual_candidates,
            energy_level=h_before.energy,
            predictor=self.predictor,
            affect=a_state,
        )

        special_notes: List[str] = []

        if decision.status == "rest":
            self.homeostasis.rest(rest_units=1.0)
            self.affect.settle(duration=0.5, homeostasis=self.homeostasis.state())
            chosen_stance = "yalin_gercekci_cozumleme"
            special_notes.append(
                "Zihnin biraz duruldu ve nefes aldın; gösterişten uzak, sade bir dille konuş."
            )
        elif decision.status == "reassess":
            self.homeostasis.rest(rest_units=0.5)
            self.affect.settle(duration=0.6, homeostasis=self.homeostasis.state())
            chosen_stance = "oz_elestiri_ve_esneklik"
            special_notes.append(
                "Şu an kendi ezberini boz, dur ve gerçekten şüphe duyarak farklı bir açıdan bak."
            )
        else:
            chosen_stance = decision.selected_key or "yalin_gercekci_cozumleme"
            cost = STANCE_DEFINITIONS[chosen_stance]["energy_cost"]
            self.homeostasis.apply_action(energy_cost=cost, cognitive_load=cognitive_load)
            self._last_stance = chosen_stance

        h_after = self.homeostasis.state()
        a_after = self.affect.state()

        if a_after.frustration >= 0.60 and decision.status != "reassess":
            special_notes.append(
                "Ezber cümlelerin tıkandığını fark ediyorsun; tartışmayı klişeden çıkarıp samimi bir yere çek."
            )

        if h_after.fatigue >= 0.55 or h_after.mode in ("reduced_load", "rest"):
            special_notes.append(
                "Uzun nutuk çekme; yorgun ama çok samimi bir insan gibi 2-3 cümleyle en can alıcı gerçeği söyle."
            )

        stance_info = STANCE_DEFINITIONS[chosen_stance]
        notes_block = (" " + " ".join(special_notes)) if special_notes else ""

        chosen_experience_key = ActionCandidate(
            chosen_stance, STANCE_DEFINITIONS[chosen_stance]["energy_cost"],
            context_key=self._last_context_key,
        ).experience_key
        chosen_prediction = self.predictor.state(chosen_experience_key)
        directive = (
            "\n\nİNSANİ BİLİŞSEL DURUM VE DOĞAL KONUŞMA DİREKTİFİ:\n"
            f"- Şu anki zihinsel tavrın: {stance_info['label']} -> {stance_info['prompt']}\n"
            f"- İç durumun: Odak/Enerji %{int(round(h_after.energy * 100))}, "
            f"Zihinsel Yorgunluk %{int(round(h_after.fatigue * 100))}, "
            f"Merak/Sorgulama %{int(round(chosen_prediction.epistemic_uncertainty * 100))}.\n"
            + (f"- Oturum amacı: {PURPOSE_DIRECTIVES[purpose]}\n" if purpose else "")
            + "- Konuşma disiplini: Tiyatro oynama, kendi özgeçmişini veya mesleğini her soruya zorla yama. "
            "Soru neyse doğrudan insanlık ve gerçek hayat üzerinden düşün; arkadaşlarınla gece yarısı "
            "ciddi bir mesele konuşuyormuş gibi samimi, tereddüt edebilen, gerçek bir insan gibi konuş."
            + (f"\n- Özel durum notu:{notes_block}" if notes_block else "")
        )

        self.working_memory.add({
            "step": self._step_count,
            "status": decision.status,
            "stance": chosen_stance,
            "context_key": context_key,
            "reward": round(reward, 4) if reward is not None else None,
            "feedback_received": reward is not None,
            "cognitive_load": round(cognitive_load, 4),
        })

        snap = self._build_snapshot(decision.status, chosen_stance, directive)
        self._last_snapshot = snap
        return snap


# Session-specific transient energy/affect and character-specific persisted estimates.
_LOCK = threading.Lock()
_AGENTS = OrderedDict()
_MAX_AGENTS = 512


def step_character(
    seat: str, character_id: str, session_id: str, last_text: str = "",
    *, context_key: str | None = None, purpose: str | None = None,
) -> Dict[str, Any]:
    """Run a council step without training on unverified or subjective feedback.

    Only the separate evidence namespace is read. Legacy estimates are preserved
    but never imported: they may have been learned from agreement or ratings.
    """
    import engine
    seat = (seat or "").strip().upper()
    character_id = (character_id or "").strip()
    session_id = (session_id or "").strip()
    if not seat or seat == "OP" or not character_id or not session_id:
        return {"seat": seat, "directive": "", "status": "bypass"}
    if len(seat) > 32 or len(character_id) > 200 or len(session_id) > 200:
        return {"seat": seat, "directive": "", "status": "bypass"}
    key = (session_id, character_id)
    with _LOCK:
        agent = _AGENTS.get(key)
        if agent is None:
            agent = SeatCognitiveAgent(seat)
            _AGENTS[key] = agent
            if len(_AGENTS) > _MAX_AGENTS:
                _AGENTS.popitem(last=False)
        _AGENTS.move_to_end(key)
        agent.seat = seat
        with closing(engine.get_db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("CREATE TABLE IF NOT EXISTS neuro_evidence_estimates_v1 (character_id TEXT PRIMARY KEY, estimates TEXT NOT NULL)")
            row = conn.execute("SELECT estimates FROM neuro_evidence_estimates_v1 WHERE character_id=?", (character_id,)).fetchone()
            if row:
                agent.predictor.import_observations(json.loads(row[0]))
            else:
                agent.predictor.import_observations({})
            snap = agent.step(last_text, context_key=context_key, purpose=purpose)
            conn.execute("INSERT INTO neuro_evidence_estimates_v1(character_id, estimates) VALUES (?, ?) "
                         "ON CONFLICT(character_id) DO UPDATE SET estimates=excluded.estimates",
                         (character_id, json.dumps(agent.predictor.export_observations())))
        return snap



def enqueue_feedback(
    feedback_id: str, character_id: str, session_id: str, reward: Any,
    message_id: str = "",
) -> bool:
    """Store an explicitly subjective rating; it never trains the predictor.

    Old feedback queues remain untouched. Message association is client supplied,
    not independently authenticated or verified against the session archive.
    """
    import engine
    values = (feedback_id, character_id, session_id, message_id)
    if not all(isinstance(item, str) for item in values):
        raise ValueError("identifiers must be strings")
    feedback_id, character_id, session_id, message_id = (x.strip() for x in values)
    if not feedback_id or len(feedback_id) > 128:
        raise ValueError("feedback_id must contain 1-128 characters")
    if not character_id or len(character_id) > 200:
        raise ValueError("character_id must contain 1-200 characters")
    if not session_id or len(session_id) > 200:
        raise ValueError("session_id must contain 1-200 characters")
    if len(message_id) > 128:
        raise ValueError("message_id must contain at most 128 characters")
    value = _validate_observed_reward(reward)
    if value is None:
        raise ValueError("reward is required")
    with closing(engine.get_db()) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS neuro_subjective_ratings (
            feedback_id TEXT PRIMARY KEY, character_id TEXT NOT NULL,
            session_id TEXT NOT NULL, message_id TEXT NOT NULL,
            rating REAL NOT NULL CHECK(rating >= 0 AND rating <= 1),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        cursor = conn.execute(
            "INSERT OR IGNORE INTO neuro_subjective_ratings "
            "(feedback_id, character_id, session_id, message_id, rating) VALUES (?, ?, ?, ?, ?)",
            (feedback_id, character_id, session_id, message_id, value),
        )
        if cursor.rowcount == 1:
            return True
        row = conn.execute(
            "SELECT character_id, session_id, message_id, rating FROM neuro_subjective_ratings WHERE feedback_id=?",
            (feedback_id,),
        ).fetchone()
        if not row or tuple(row) != (character_id, session_id, message_id, value):
            raise ValueError("feedback_id is already used with different data")
        return False


def record_outcome(
    character_id: str, session_id: str, outcome: Any, stance: str | None = None,
    note: str = "", *, context_key: str | None = None,
) -> Dict[str, Any]:
    """Explicit real-world outcome of the user's decision: evidence, not a like.

    Trains the evidence-namespace predictor and stores a backtest row whose
    `expectation` is captured BEFORE the observation. Subjective ratings go
    through enqueue_feedback and never reach this path (Faz 4 separation).
    """
    import engine
    value = _validate_observed_reward(outcome)
    if value is None:
        raise ValueError("outcome is required (explicit number in [0, 1])")
    character_id = (character_id or "").strip()
    session_id = (session_id or "").strip()
    if not character_id or len(character_id) > 200:
        raise ValueError("character_id must be 1-200 characters")
    if not session_id or len(session_id) > 200:
        raise ValueError("session_id must be 1-200 characters")
    note = str(note or "")[:500]
    key = (session_id, character_id)
    with _LOCK:
        agent = _AGENTS.get(key)
        if agent is None:
            agent = SeatCognitiveAgent("A")
            _AGENTS[key] = agent
            if len(_AGENTS) > _MAX_AGENTS:
                _AGENTS.popitem(last=False)
        _AGENTS.move_to_end(key)
        chosen = stance if stance in STANCE_DEFINITIONS else agent._last_stance
        if context_key is not None:
            ActionCandidate(chosen, STANCE_DEFINITIONS[chosen]["energy_cost"], context_key=context_key)
        experience_key = ActionCandidate(
            chosen, STANCE_DEFINITIONS[chosen]["energy_cost"], context_key=context_key,
        ).experience_key
        with closing(engine.get_db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS neuro_evidence_estimates_v1 "
                "(character_id TEXT PRIMARY KEY, estimates TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS neuro_backtest_v1 ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL, "
                "session_id TEXT NOT NULL, stance TEXT NOT NULL, expectation REAL NOT NULL, "
                "outcome REAL NOT NULL, note TEXT NOT NULL DEFAULT '', "
                "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            row = conn.execute(
                "SELECT estimates FROM neuro_evidence_estimates_v1 WHERE character_id=?",
                (character_id,),
            ).fetchone()
            agent.predictor.import_observations(json.loads(row[0]) if row else {})
            st = agent.predictor.state(experience_key)
            expectation = float(st.expected_reward)
            observations_before = int(st.observations)
            evt = agent.predictor.observe(experience_key, value)
            conn.execute(
                "INSERT INTO neuro_backtest_v1(character_id, session_id, stance, expectation, outcome, note) "
                "VALUES (?,?,?,?,?,?)",
                (character_id, session_id, chosen, expectation, value, note),
            )
            conn.execute(
                "INSERT INTO neuro_evidence_estimates_v1(character_id, estimates) VALUES (?, ?) "
                "ON CONFLICT(character_id) DO UPDATE SET estimates=excluded.estimates",
                (character_id, json.dumps(agent.predictor.export_observations())),
            )
    return {
        "ok": True,
        "learning": True,
        "source": "explicit_outcome",
        "character_id": character_id,
        "session_id": session_id,
        "stance": chosen,
        "context_key": context_key,
        "expectation": round(expectation, 6),
        "outcome": value,
        "prediction_error": round(float(evt.prediction_error), 6),
        "observations_before": observations_before,
        "observations_after": observations_before + 1,
        "note": note,
    }


def evaluate_backtest(character_id: str | None = None, limit: int = 50) -> Dict[str, Any]:
    """Backtest: recorded expectations vs later explicit outcomes (evidence only)."""
    import engine
    try:
        limit = max(1, min(int(limit or 50), 200))
    except (TypeError, ValueError):
        limit = 50
    with closing(engine.get_db()) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS neuro_backtest_v1 ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL, "
            "session_id TEXT NOT NULL, stance TEXT NOT NULL, expectation REAL NOT NULL, "
            "outcome REAL NOT NULL, note TEXT NOT NULL DEFAULT '', "
            "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        if character_id:
            rows = conn.execute(
                "SELECT character_id, session_id, stance, expectation, outcome, note, created_at "
                "FROM neuro_backtest_v1 WHERE character_id=? ORDER BY id DESC LIMIT ?",
                (character_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT character_id, session_id, stance, expectation, outcome, note, created_at "
                "FROM neuro_backtest_v1 ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    items = [dict(r) for r in rows]
    count = len(items)
    mae = baseline_mae = None
    by_stance: Dict[str, Dict[str, Any]] = {}
    if count:
        mae = sum(abs(i["expectation"] - i["outcome"]) for i in items) / count
        baseline_mae = sum(abs(0.5 - i["outcome"]) for i in items) / count
        for i in items:
            b = by_stance.setdefault(i["stance"], {"count": 0, "mae_sum": 0.0})
            b["count"] += 1
            b["mae_sum"] += abs(i["expectation"] - i["outcome"])
        by_stance = {
            k: {"count": v["count"], "mae": round(v["mae_sum"] / v["count"], 6)}
            for k, v in by_stance.items()
        }
    return {
        "ok": True,
        "count": count,
        "mae": round(mae, 6) if mae is not None else None,
        "baseline_mae": round(baseline_mae, 6) if baseline_mae is not None else None,
        "skill_vs_baseline": (round(baseline_mae - mae, 6) if mae is not None else None),
        "by_stance": by_stance,
        "recent": items,
        "note": "Yalnızca açık sonuç geri bildirimleri (kanıt) değerlendirilir; beğeniler dahil edilmez.",
    }


def _map_fact_verdict(verdict: str) -> str:
    v = (verdict or "").strip().lower()
    if any(k in v for k in ("doğrulandı", "dogrulandi", "supported", "true", "verified", "doğru")):
        return "supported"
    if any(k in v for k in ("çürütüldü", "curutuldu", "contradicted", "false", "refuted", "yanlış")):
        return "contradicted"
    return "unverified"


def _load_session_audit_inputs(session_id: str) -> tuple[list[EvidenceRecord], list[PriorTurn], str | None, dict[str, Any] | None]:
    import engine
    evidence: list[EvidenceRecord] = []
    for fc in engine.get_session_fact_checks(session_id):
        source = (fc.get("source") or "").strip()
        claim = (fc.get("claim") or "").strip()
        if not claim or not source:
            continue
        evidence.append(
            EvidenceRecord(
                evidence_id=str(fc.get("id") or f"fc-{len(evidence)+1}"),
                claim_text=claim,
                verdict=_map_fact_verdict(str(fc.get("verdict") or "")),
                source=source,
                source_type="external_fact_check",
            )
        )
    prior_turns: list[PriorTurn] = []
    for idx, msg in enumerate(engine.get_session_messages(session_id), start=1):
        content = (msg.get("content") or "").strip()
        if not content:
            continue
        speaker = str(msg.get("seat") or msg.get("role") or "unknown")
        prior_turns.append(PriorTurn(turn_index=idx, speaker=speaker, text=content))
    purpose = engine.get_session_purpose(session_id)
    progress = engine.get_session_progress(session_id)
    return evidence, prior_turns, purpose, progress


def audit_council_response(
    session_id: str,
    response_text: str,
    *,
    seat: str = "",
    character_id: str = "",
    context_key: str | None = None,
    purpose: str | None = None,
    extra_evidence: tuple[EvidenceRecord, ...] = (),
    persist: bool = True,
) -> Dict[str, Any]:
    """Independently audit a live council response against session evidence, prior turns, purpose, and progress."""
    import engine
    sid = (session_id or "").strip()
    if not sid:
        raise ValueError("session_id is required")
    evidence, prior_turns, session_purpose, progress = _load_session_audit_inputs(sid)
    all_evidence = tuple(evidence) + tuple(extra_evidence)
    effective_purpose = purpose if purpose is not None else session_purpose

    report = audit_response(
        response_text,
        evidence=all_evidence,
        prior_turns=prior_turns,
        purpose=effective_purpose,
        progress=progress,
        context_key=context_key,
    )
    payload = report.to_dict()
    if persist:
        audit_id = engine.record_response_audit(
            session_id=sid,
            seat=(seat or "").strip().upper(),
            character_id=(character_id or "").strip(),
            context_key=context_key,
            report=payload,
        )
        payload["audit_id"] = audit_id
    return payload


def compare_council_revisions(
    session_id: str,
    initial_text: str,
    revised_text: str,
    *,
    seat: str = "",
    character_id: str = "",
    context_key: str | None = None,
    purpose: str | None = None,
    extra_evidence: tuple[EvidenceRecord, ...] = (),
    persist: bool = True,
) -> Dict[str, Any]:
    """Audit initial and repaired responses and measure the quality delta."""
    import engine
    sid = (session_id or "").strip()
    if not sid:
        raise ValueError("session_id is required")
    evidence, prior_turns, session_purpose, progress = _load_session_audit_inputs(sid)
    all_evidence = tuple(evidence) + tuple(extra_evidence)
    effective_purpose = purpose if purpose is not None else session_purpose

    initial_report = audit_response(
        initial_text,
        evidence=all_evidence,
        prior_turns=prior_turns,
        purpose=effective_purpose,
        progress=progress,
        context_key=context_key,
    )
    revised_report = audit_response(
        revised_text,
        evidence=all_evidence,
        prior_turns=prior_turns,
        purpose=effective_purpose,
        progress=progress,
        context_key=context_key,
    )
    comparison = compare_audits(initial_report, revised_report)
    result = {
        "ok": True,
        "initial": initial_report.to_dict(),
        "revised": revised_report.to_dict(),
        "comparison": comparison.to_dict(),
    }
    if persist:
        audit_id = engine.record_response_audit(
            session_id=sid,
            seat=(seat or "").strip().upper(),
            character_id=(character_id or "").strip(),
            context_key=context_key,
            report=result["revised"],
            comparison=result["comparison"],
        )
        result["audit_id"] = audit_id
    return result


def build_repair_messages(
    base_messages: List[Dict[str, Any]],
    previous_draft: str,
    report: ResponseAuditReport,
    *,
    context_key: str | None = None,
    purpose: str | None = None,
) -> List[Dict[str, Any]]:
    """Build a bounded, context-scoped repair prompt from audit findings."""
    issue_lines = [f"- {i.code}: {i.detail}" for i in report.issues] or ["- genel kalite iyileştirmesi"]
    missing_line = ", ".join(report.missing_items_ignored) if report.missing_items_ignored else "yok"
    repair_instruction = (
        "ÖNCEKİ YANIT BAĞIMSIZ DENETİMDEN GEÇEMEDİ. Yalnızca şu düzeltmeyi uygula:\n"
        f"- Bağlam: {context_key or 'genel'} | Amaç: {purpose or 'belirtilmedi'}\n"
        f"- Strateji ({report.repair_strategy.strategy_id}): {report.repair_strategy.directive}\n"
        f"- Tespit edilen sorunlar:\n" + "\n".join(issue_lines) + "\n"
        f"- Ele alınmamış eksik bilgiler: {missing_line}\n"
        "- Zorunlu kural: Bağımsız kanıtı olmayan iddiaları kesin gerçek gibi sunma; "
        "eksik bilgi ve belirsizlikleri açıkça belirt, kullanıcının verdiği bilgi ile harici kanıtı karıştırma."
    )
    out = [dict(m) for m in base_messages]
    out.append({"role": "assistant", "content": previous_draft})
    out.append({"role": "user", "content": repair_instruction})
    return out


async def run_autonomous_audit_and_repair(
    session_id: str,
    initial_content: str,
    *,
    messages: List[Dict[str, Any]] = (),
    seat: str = "",
    character_id: str = "",
    context_key: str | None = None,
    purpose: str | None = None,
    model: str = "",
    provider: str = "",
    latency_ms: float | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    total_tokens: int | None = None,
    cost_usd: float | None = None,
    repair_fn: Any = None,
    max_repairs: int = MAX_REPAIR_ATTEMPTS,
    persist: bool = True,
) -> Dict[str, Any]:
    """Audit a live LLM response and run up to MAX_REPAIR_ATTEMPTS bounded repairs."""
    import engine

    sid = (session_id or "").strip()
    capped_repairs = max(0, min(int(max_repairs), MAX_REPAIR_ATTEMPTS))

    if sid and engine.session_exists(sid):
        ext_evidence, prior_turns, session_purpose, progress = _load_session_audit_inputs(sid)
    else:
        ext_evidence, prior_turns, session_purpose, progress = [], [], None, None

    user_evidence = extract_user_input_evidence(messages)
    all_evidence = tuple(ext_evidence) + tuple(user_evidence)
    effective_purpose = purpose if purpose is not None else session_purpose

    initial_report = audit_response(
        initial_content,
        evidence=all_evidence,
        prior_turns=prior_turns,
        purpose=effective_purpose,
        progress=progress,
        context_key=context_key,
    )
    versions: list[AttemptTelemetry] = [
        AttemptTelemetry(
            attempt_index=0,
            content=initial_content,
            model=model,
            provider=provider,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cost_usd=cost_usd,
            audit_report=initial_report,
        )
    ]

    needs_repair = bool(initial_report.issues) and initial_report.repair_strategy.strategy_id != "maintain_course"
    if not needs_repair or repair_fn is None or capped_repairs == 0:
        has_unverified = any(
            c.grounding_status in {"unverified", "contradicted"}
            for c in initial_report.claims
            if c.claim_type in {"factual_claim", "recommendation"}
        )
        result = AutonomousAuditResult(
            final_content=initial_content,
            selected_attempt_index=0,
            repair_attempted=False,
            repair_attempts_used=0,
            repair_succeeded=False,
            status="passed_initial" if not needs_repair else "repaired_no_improvement",
            initial_report=initial_report,
            final_report=initial_report,
            comparison=None,
            versions=tuple(versions),
            has_unverified_claims=has_unverified,
        ).to_dict()
        if persist and sid and engine.session_exists(sid):
            result["audit_id"] = engine.record_response_audit_run(
                sid, seat, character_id, context_key, result,
            )
        return result

    best_idx = 0
    best_content = initial_content
    best_report = initial_report
    latest_content = initial_content
    latest_report = initial_report
    attempts_used = 0

    for attempt_idx in range(1, capped_repairs + 1):
        attempts_used = attempt_idx
        repair_msgs = build_repair_messages(
            list(messages),
            latest_content,
            latest_report,
            context_key=context_key,
            purpose=effective_purpose,
        )
        rep = await repair_fn(repair_msgs)
        rep_content = str(rep.get("content") or "").strip()
        if not rep_content:
            break
        rep_report = audit_response(
            rep_content,
            evidence=all_evidence,
            prior_turns=prior_turns,
            purpose=effective_purpose,
            progress=progress,
            context_key=context_key,
        )
        versions.append(
            AttemptTelemetry(
                attempt_index=attempt_idx,
                content=rep_content,
                model=str(rep.get("model") or model),
                provider=str(rep.get("provider") or provider),
                latency_ms=rep.get("latency_ms"),
                prompt_tokens=rep.get("prompt_tokens"),
                completion_tokens=rep.get("completion_tokens"),
                total_tokens=rep.get("total_tokens"),
                cost_usd=rep.get("cost_usd"),
                audit_report=rep_report,
            )
        )
        latest_content = rep_content
        latest_report = rep_report
        if rep_report.quality_score > best_report.quality_score:
            best_idx = attempt_idx
            best_content = rep_content
            best_report = rep_report
        if not rep_report.issues and rep_report.quality_score > initial_report.quality_score:
            break

    comparison = compare_audits(initial_report, best_report)
    repair_succeeded = best_report.quality_score > initial_report.quality_score
    if repair_succeeded:
        status = "repaired_improved"
    elif attempts_used >= capped_repairs:
        status = "max_attempts_reached"
    else:
        status = "repaired_no_improvement"

    has_unverified = any(
        c.grounding_status in {"unverified", "contradicted"}
        for c in best_report.claims
        if c.claim_type in {"factual_claim", "recommendation"}
    )
    result = AutonomousAuditResult(
        final_content=best_content,
        selected_attempt_index=best_idx,
        repair_attempted=attempts_used > 0,
        repair_attempts_used=attempts_used,
        repair_succeeded=repair_succeeded,
        status=status,
        initial_report=initial_report,
        final_report=best_report,
        comparison=comparison,
        versions=tuple(versions),
        has_unverified_claims=has_unverified,
    ).to_dict()

    if persist and sid and engine.session_exists(sid):
        result["audit_id"] = engine.record_response_audit_run(
            sid, seat, character_id, context_key, result,
        )
    return result


def get_all_states() -> Dict[str, Dict[str, Any]]:
    with _LOCK:
        return {f"{session}:{character}": agent.snapshot()
                for (session, character), agent in _AGENTS.items()}


def reset_all_seats() -> None:
    """Clear transient state only; stored estimates are not deleted."""
    with _LOCK:
        _AGENTS.clear()


_KNOWN_PREFIXES = (
    "Sülün Osman",
    "Frank Abagnale Jr.",
    "Frank Abagnale",
    "Nikola Tesla",
    "Vangelia Pandeva",
    "Baba Vanga",
    "Nelson Mandela",
    "Madiba",
    "Güç Radikali",
    "Prof. Dr. İlber Ortaylı",
    "İlber Ortaylı",
    "Niccolò Machiavelli",
    "Machiavelli",
    "Sigmund Freud",
    "Sokrates",
    "Mahatma Gandhi",
    "Gandhi",
)

_THEATER_OPENINGS_RE = re.compile(
    r"^\s*(?:Ey\s+(?:dinleyiciler|insanoğlu|dostlar|halk|millet|konsey)[,!.:;\s]+|"
    r"Sevgili\s+(?:dinleyiciler|dostlar|arkadaşlar)[,!.:;\s]+)",
    re.IGNORECASE,
)


def clean_human_speech(text: str, speaker_name: str = "") -> str:
    """
    Model çıktısındaki yapay tiyatro etiketlerini ('Frank Abagnale Jr.:'),
    dış sarmalayan tırnak işaretlerini ('“...”' veya '\"...\"') ve
    'Ey dinleyiciler,' gibi yapay tirat açılışlarını temizler.
    """
    if not text or not isinstance(text, str):
        return text or ""

    s = text.strip()

    # 1. Başta yer alan "Karakter Adı:" önekini temizle (bazen iki satır halinde gelir)
    names = list(_KNOWN_PREFIXES)
    if speaker_name and speaker_name.strip():
        names.insert(0, speaker_name.strip())
    for name in names:
        pat = re.compile(
            r"^\s*\*{0,2}" + re.escape(name) + r"\*{0,2}\s*(?:\([^\)]*\))?\s*:\s*",
            re.IGNORECASE,
        )
        if pat.match(s):
            s = pat.sub("", s, count=1).lstrip()
            break

    # Genel kısa konuşmacı etiketi (örn: "Model A:" veya "Konuşmacı:" ilk satırda ise)
    generic_label = re.match(r"^\s*\[?[A-ZÇĞİÖŞÜ][A-Za-zÇĞİÖŞÜçğıöşü.\s]{1,32}\]?:\s*\n+", s)
    if generic_label:
        s = s[generic_label.end():].lstrip()

    # 2. Tüm metni saran dış tırnak işaretlerini kaldır
    quote_pairs = [('"', '"'), ("“", "”"), ("'", "'"), ("«", "»")]
    for left, right in quote_pairs:
        if len(s) >= 2 and s.startswith(left) and s.endswith(right):
            inner = s[len(left):-len(right)].strip()
            # İçeride eşleşmemiş tek tırnak bırakmıyorsa dış tırnağı soy
            if inner:
                s = inner
                break

    # 3. Başta kalan yapay "Ey dinleyiciler," hitabını temizle ve ilk harfi büyüt
    if _THEATER_OPENINGS_RE.match(s):
        s = _THEATER_OPENINGS_RE.sub("", s, count=1).lstrip()
        if s:
            s = s[0].upper() + s[1:]

    return s.strip()
