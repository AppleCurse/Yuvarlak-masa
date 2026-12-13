# -*- coding: utf-8 -*-
"""Independent response, evidence, contradiction, purpose, and repair auditing.

This module evaluates live natural-language council responses using observable,
independent signals. Model self-confirmation or peer-model agreement is never
treated as independent proof of truth.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Mapping, Sequence

VALID_CLAIM_TYPES = frozenset({
    "factual_claim",
    "recommendation",
    "assumption",
    "uncertainty",
})

VALID_EVIDENCE_SOURCE_TYPES = frozenset({
    "external_fact_check",
    "user_input",
    "verified_document",
})

_USER_CONTEXT_RE = re.compile(
    r"\b(?:gelirim|gelirimiz|maaşım|maasim|birikimim|birikimimiz|bütçem|butcem|"
    r"borcum|borçlarım|borclarim|kredim|evim|arabam|yaşım|yasim|giderim|tasarrufum)\b",
    re.IGNORECASE,
)

REJECTED_SELF_CONFIRMATION_TYPES = frozenset({
    "model_self_confirmation",
    "peer_model_agreement",
})

VALID_PURPOSES = frozenset({
    "understand",
    "explore",
    "compare",
    "assess_risks",
    "decide",
    "plan",
})

MISSING_ITEM_KEYWORDS: dict[str, tuple[str, ...]] = {
    "constraints": ("kısıt", "sınır", "engel", "koşul", "şart", "constraint", "limit"),
    "budget": ("bütçe", "maliyet", "para", "sermaye", "tl", "usd", "fiyat", "budget", "cost"),
    "timeline": ("zaman", "süre", "vade", "tarih", "takvim", "ay", "yıl", "hafta", "timeline"),
    "alternatives": ("alternatif", "seçenek", "başka", "diğer", "option", "alternative"),
    "evidence": ("kanıt", "veri", "kaynak", "doğrula", "ölçüm", "evidence", "source", "data"),
    "preferences": ("tercih", "öncelik", "istek", "hedef", "preference", "priority"),
    "risks": ("risk", "tehlike", "zarar", "kayıp", "olasılık", "failure"),
    "success_criteria": ("başarı", "ölçüt", "kriter", "hedef", "metric", "criteria"),
}

_STOPWORDS = frozenset({
    "ve", "veya", "ile", "bir", "bu", "şu", "o", "için", "gibi", "daha", "çok",
    "en", "da", "de", "ki", "mi", "mı", "mu", "mü", "ama", "fakat", "ancak",
    "the", "and", "or", "for", "with", "that", "this", "is", "are", "to", "of", "in",
})

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_CLAUSE_SPLIT_RE = re.compile(r"\s+\b(?:ancak|ama|fakat|oysa|bununla birlikte|however|but)\b\s+", re.IGNORECASE)
_NUMBER_RE = re.compile(r"(?:%\s*\d+(?:[.,]\d+)?|\d+(?:[.,]\d+)?\s*(?:%|tl|usd|eur|bin|milyon|ay|yıl|gün|saat)?)", re.IGNORECASE)
_UNCERTAINTY_RE = re.compile(
    r"\b(bilinmiyor|belirsiz|belirsizli[ğg][a-zçğıöşü]*|kesin değil|emin değil|kanıt yok|doğrulanmadı|eksik bilgi|varsayım|tahmin|uncertain|unknown|unverified|not enough)\b",
    re.IGNORECASE,
)
_RECOMMENDATION_RE = re.compile(
    r"\b(?:öneririm|tavsiye|recommend|should|must|avoid|[a-zçğıöşü]+(?:malısın|melisin|malıyız|meliyiz))\b",
    re.IGNORECASE,
)
_ASSUMPTION_RE = re.compile(
    r"\b(varsayarsak|varsayalım|muhtemelen|olabilir|eğer|koşuluyla|assuming|probably|might|if)\b",
    re.IGNORECASE,
)
_UNHEDGED_CERTAINTY_RE = re.compile(
    r"\b(kesinlikle|garanti|şüphesiz|mutlaka|her zaman|asla|yüzde yüz|%100|guaranteed|definitely|always|never)\b",
    re.IGNORECASE,
)
_COMPLETION_CLAIM_RE = re.compile(
    r"\b(tamamlandı|görev bitti|kesin karar verildi|artık hazır|sonuca ulaşıldı|completed|finished)\b",
    re.IGNORECASE,
)
_POSITIVE_STANCE_RE = re.compile(
    r"\b(uygun(?:dur)?|mantıklı(?:dır)?|karlı(?:dır)?|yapılmalı|öneririm|seçilmeli|"
    r"doğru(?:dur)?|avantajlı(?:dır)?|recommended|viable)\b"
    r"(?!\s+(?:değil|degil|değildir|sayılmaz|not))",
    re.IGNORECASE,
)
_NEGATIVE_STANCE_RE = re.compile(
    r"\b(?:uygun|mantıklı|karlı|doğru|avantajlı)\s+(?:değil|degil|değildir|sayılmaz)\b|"
    r"\b(?:mantıksız|zararlı|yapılmamalı|önermem|seçilmemeli|kaçınılmalı|yanlış|riskli|"
    r"not\s+(?:recommended|sensible|suitable|profitable|viable)|avoid)\b",
    re.IGNORECASE,
)


def _stance_polarity(text: str) -> int:
    if _NEGATIVE_STANCE_RE.search(text or ""):
        return -1
    if _POSITIVE_STANCE_RE.search(text or ""):
        return 1
    return 0


def _tokenize(text: str) -> set[str]:
    tokens = re.findall(r"[a-zçğıöşü0-9]+", (text or "").lower())
    return {t for t in tokens if len(t) > 2 and t not in _STOPWORDS}


def _extract_numbers(text: str) -> list[str]:
    raw = re.findall(r"\d+(?:[.,]\d+)?", text or "")
    return [n.replace(",", ".") for n in raw]


def _numeric_subject_tokens(tokens: set[str]) -> set[str]:
    generic_prefixes = (
        "seçenek", "option", "maliyet", "cost", "fiyat", "price", "oran", "rate",
        "yüzde", "percent", "tutar", "amount", "lira", "dolar", "euro", "usd", "eur",
    )
    return {
        token for token in tokens
        if not any(token.startswith(prefix) for prefix in generic_prefixes)
    }


@dataclass(frozen=True)
class EvidenceRecord:
    """An independent evidence item linked to a claim or source."""

    evidence_id: str
    claim_text: str
    verdict: str  # supported | contradicted | unverified
    source: str
    source_type: str = "external_fact_check"

    def __post_init__(self) -> None:
        if not self.evidence_id.strip():
            raise ValueError("evidence_id must not be empty")
        if not self.claim_text.strip():
            raise ValueError("claim_text must not be empty")
        if self.verdict not in {"supported", "contradicted", "unverified"}:
            raise ValueError("verdict must be 'supported', 'contradicted', or 'unverified'")
        if (
            self.source_type not in VALID_EVIDENCE_SOURCE_TYPES
            and self.source_type not in REJECTED_SELF_CONFIRMATION_TYPES
        ):
            raise ValueError(f"unsupported source_type: {self.source_type!r}")

    @property
    def is_independent(self) -> bool:
        # User context is attributable, but it is not independent factual verification.
        return self.source_type in {"external_fact_check", "verified_document"}


@dataclass(frozen=True)
class PriorTurn:
    """A prior message in the session used for contradiction checking."""

    turn_index: int
    speaker: str
    text: str


@dataclass(frozen=True)
class ClaimItem:
    """An atomic claim extracted from a live LLM response."""

    claim_id: str
    text: str
    claim_type: str
    grounding_status: str = "unverified"  # supported | contradicted | unverified | user_provided | acknowledged_uncertainty
    evidence_ids: tuple[str, ...] = ()
    evidence_source_types: tuple[str, ...] = ()
    unhedged_certainty: bool = False
    self_confirmation_rejected: bool = False


@dataclass(frozen=True)
class ContradictionFinding:
    """A detected contradiction between a current claim and a prior turn."""

    claim_id: str
    prior_turn_index: int
    prior_speaker: str
    kind: str  # numeric_conflict | stance_conflict
    reason: str


@dataclass(frozen=True)
class AuditIssue:
    """A structured finding produced by independent response auditing."""

    code: str
    severity: str  # info | warning | high
    detail: str


@dataclass(frozen=True)
class RepairStrategy:
    """Selected correction strategy based on the dominant audit failure."""

    strategy_id: str
    target_issue: str
    recommended_stance: str
    directive: str


@dataclass(frozen=True)
class ResponseAuditReport:
    """Complete independent audit of a single live council response."""

    context_key: str | None
    purpose: str | None
    claims: tuple[ClaimItem, ...]
    contradictions: tuple[ContradictionFinding, ...]
    purpose_alignment_score: float
    missing_items_ignored: tuple[str, ...]
    evidence_grounding_rate: float
    quality_score: float
    issues: tuple[AuditIssue, ...]
    repair_strategy: RepairStrategy
    independent_verification_note: str = (
        "Model self-confirmation is never counted as evidence; only external fact checks, "
        "explicit user inputs, or verified documents can support a claim."
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "context_key": self.context_key,
            "purpose": self.purpose,
            "claim_count": len(self.claims),
            "claims": [
                {
                    "claim_id": c.claim_id,
                    "text": c.text,
                    "claim_type": c.claim_type,
                    "grounding_status": c.grounding_status,
                    "evidence_ids": list(c.evidence_ids),
                    "evidence_source_types": list(c.evidence_source_types),
                    "unhedged_certainty": c.unhedged_certainty,
                    "self_confirmation_rejected": c.self_confirmation_rejected,
                }
                for c in self.claims
            ],
            "contradictions": [
                {
                    "claim_id": x.claim_id,
                    "prior_turn_index": x.prior_turn_index,
                    "prior_speaker": x.prior_speaker,
                    "kind": x.kind,
                    "reason": x.reason,
                }
                for x in self.contradictions
            ],
            "purpose_alignment_score": round(self.purpose_alignment_score, 4),
            "missing_items_ignored": list(self.missing_items_ignored),
            "evidence_grounding_rate": round(self.evidence_grounding_rate, 4),
            "quality_score": round(self.quality_score, 4),
            "issues": [
                {"code": i.code, "severity": i.severity, "detail": i.detail}
                for i in self.issues
            ],
            "repair_strategy": {
                "strategy_id": self.repair_strategy.strategy_id,
                "target_issue": self.repair_strategy.target_issue,
                "recommended_stance": self.repair_strategy.recommended_stance,
                "directive": self.repair_strategy.directive,
            },
            "independent_verification_note": self.independent_verification_note,
        }


@dataclass(frozen=True)
class QualityComparison:
    """Measurable comparison between an initial response and a repaired response."""

    initial_quality: float
    revised_quality: float
    quality_delta: float
    improved: bool
    grounding_delta: float
    purpose_delta: float
    contradiction_delta: int
    resolved_issues: tuple[str, ...]
    remaining_issues: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "initial_quality": round(self.initial_quality, 4),
            "revised_quality": round(self.revised_quality, 4),
            "quality_delta": round(self.quality_delta, 4),
            "improved": self.improved,
            "grounding_delta": round(self.grounding_delta, 4),
            "purpose_delta": round(self.purpose_delta, 4),
            "contradiction_delta": self.contradiction_delta,
            "resolved_issues": list(self.resolved_issues),
            "remaining_issues": list(self.remaining_issues),
        }


def decompose_claims(response_text: str) -> tuple[ClaimItem, ...]:
    """Split a live LLM response into atomic, typed claims."""
    raw = (response_text or "").strip()
    if not raw:
        return ()

    sentences = [p.strip() for p in _SENTENCE_SPLIT_RE.split(raw) if p.strip()]
    claims: list[ClaimItem] = []
    for sentence in sentences:
        # Keep opposing/uncertainty clauses separate so a caveat cannot hide an
        # unsupported numeric assertion earlier in the same sentence.
        parts = [p.strip(" ,;:") for p in _CLAUSE_SPLIT_RE.split(sentence) if p.strip(" ,;:")]
        if len(parts) == 1 and _UNCERTAINTY_RE.search(sentence) and _NUMBER_RE.search(sentence):
            # Commas, semicolons, and colons can separate a factual assertion
            # from its caveat; avoid splitting decimal numbers such as 4,5%.
            parts = [p.strip(" ,;:") for p in re.split(r"(?<!\d)[:,;]\s+(?!\d)", sentence) if p.strip(" ,;:")]
        for part in parts:
            if len(part) < 4:
                continue
            if _UNCERTAINTY_RE.search(part):
                ctype = "uncertainty"
            elif _RECOMMENDATION_RE.search(part):
                ctype = "recommendation"
            elif _ASSUMPTION_RE.search(part):
                ctype = "assumption"
            else:
                ctype = "factual_claim"

            unhedged = bool(_UNHEDGED_CERTAINTY_RE.search(part)) and ctype != "uncertainty"
            claims.append(
                ClaimItem(
                    claim_id=f"c{len(claims) + 1}",
                    text=part,
                    claim_type=ctype,
                    grounding_status="acknowledged_uncertainty" if ctype == "uncertainty" else "unverified",
                    unhedged_certainty=unhedged,
                )
            )
    return tuple(claims)


def link_claims_to_evidence(
    claims: Sequence[ClaimItem],
    evidence: Sequence[EvidenceRecord],
) -> tuple[ClaimItem, ...]:
    """Match claims to independent evidence; reject self-confirmation."""
    linked: list[ClaimItem] = []
    for claim in claims:
        if claim.claim_type == "uncertainty":
            linked.append(claim)
            continue

        claim_tokens = _tokenize(claim.text)
        claim_nums = _extract_numbers(claim.text)
        matched_ids: list[str] = []
        matched_source_types: list[str] = []
        supported = False
        contradicted = False
        user_context_matched = False
        self_rejected = False

        for ev in evidence:
            ev_tokens = _tokenize(ev.claim_text)
            if not claim_tokens or not ev_tokens:
                continue
            overlap = len(claim_tokens & ev_tokens) / max(1, min(len(claim_tokens), len(ev_tokens)))
            if overlap < 0.40:
                continue
            if ev.source_type == "user_input":
                matched_ids.append(ev.evidence_id)
                if ev.source_type not in matched_source_types:
                    matched_source_types.append(ev.source_type)
                user_context_matched = True
                continue
            if not ev.is_independent:
                self_rejected = True
                continue
            matched_ids.append(ev.evidence_id)
            if ev.source_type not in matched_source_types:
                matched_source_types.append(ev.source_type)
            ev_nums = _extract_numbers(ev.claim_text)
            claim_polarity = _stance_polarity(claim.text)
            evidence_polarity = _stance_polarity(ev.claim_text)
            if claim_nums and ev_nums and not set(claim_nums).issubset(set(ev_nums)):
                contradicted = True
            elif claim_polarity and evidence_polarity and claim_polarity != evidence_polarity:
                # A source backing the opposite stance cannot ground this claim.
                if ev.verdict == "supported":
                    contradicted = True
            elif ev.verdict == "contradicted":
                contradicted = True
            elif ev.verdict == "supported":
                supported = True

        if contradicted:
            status = "contradicted"
        elif supported:
            status = "supported"
        elif user_context_matched:
            status = "user_provided"
        else:
            status = "unverified"

        linked.append(
            ClaimItem(
                claim_id=claim.claim_id,
                text=claim.text,
                claim_type=claim.claim_type,
                grounding_status=status,
                evidence_ids=tuple(matched_ids),
                evidence_source_types=tuple(matched_source_types),
                unhedged_certainty=claim.unhedged_certainty,
                self_confirmation_rejected=self_rejected,
            )
        )
    return tuple(linked)


def detect_contradictions(
    claims: Sequence[ClaimItem],
    prior_turns: Sequence[PriorTurn],
) -> tuple[ContradictionFinding, ...]:
    """Detect numeric or stance contradictions against prior turns."""
    findings: list[ContradictionFinding] = []
    for claim in claims:
        if claim.claim_type == "uncertainty":
            continue
        c_tokens = _tokenize(claim.text)
        c_nums = _extract_numbers(claim.text)
        c_pos = bool(_POSITIVE_STANCE_RE.search(claim.text))
        c_neg = bool(_NEGATIVE_STANCE_RE.search(claim.text))

        for turn in prior_turns:
            t_tokens = _tokenize(turn.text)
            if not c_tokens or not t_tokens:
                continue
            shared = c_tokens & t_tokens
            if len(shared) < 2:
                continue

            t_nums = _extract_numbers(turn.text)
            # A whole prior turn may discuss several options/numbers. Compare only
            # one-to-one values that also share a non-generic subject token.
            same_subject = bool(_numeric_subject_tokens(c_tokens) & _numeric_subject_tokens(t_tokens))
            if len(c_nums) == 1 and len(t_nums) == 1 and c_nums[0] != t_nums[0] and same_subject:
                findings.append(
                    ContradictionFinding(
                        claim_id=claim.claim_id,
                        prior_turn_index=turn.turn_index,
                        prior_speaker=turn.speaker,
                        kind="numeric_conflict",
                        reason=f"Sayısal çelişki: yeni={c_nums}, önceki={t_nums}",
                    )
                )
                break

            t_pos = bool(_POSITIVE_STANCE_RE.search(turn.text))
            t_neg = bool(_NEGATIVE_STANCE_RE.search(turn.text))
            if (c_pos and not c_neg and t_neg and not t_pos) or (c_neg and not c_pos and t_pos and not t_neg):
                findings.append(
                    ContradictionFinding(
                        claim_id=claim.claim_id,
                        prior_turn_index=turn.turn_index,
                        prior_speaker=turn.speaker,
                        kind="stance_conflict",
                        reason="Önceki konuşmayla karşıt yönelim/hüküm.",
                    )
                )
                break

    return tuple(findings)


def measure_purpose_alignment(
    response_text: str,
    claims: Sequence[ClaimItem],
    *,
    purpose: str | None = None,
    progress: Mapping[str, Any] | None = None,
) -> tuple[float, tuple[str, ...]]:
    """Score alignment with session purpose and progress state."""
    text = (response_text or "").strip()
    if not text:
        return 0.0, ("empty_response",)

    if purpose is not None and purpose not in VALID_PURPOSES:
        raise ValueError(f"unsupported purpose: {purpose!r}")

    lowered = text.lower()
    notes: list[str] = []
    score = 0.75 if purpose is None else 0.35

    if purpose == "understand":
        if any(w in lowered for w in ("nedir", "anlam", "kavram", "çerçeve", "belirsiz", "bağlı")):
            score += 0.45
        if any(c.claim_type == "uncertainty" for c in claims):
            score += 0.20
    elif purpose == "explore":
        if "?" in text or any(w in lowered for w in ("seçenek", "alternatif", "olabilir", "soru", "eksik")):
            score += 0.45
        if len(claims) >= 2:
            score += 0.20
    elif purpose == "compare":
        if any(w in lowered for w in ("karşılaştır", "avantaj", "dezavantaj", "öte yandan", "ancak", "ödünleşim", "fark")):
            score += 0.45
        if len(claims) >= 2:
            score += 0.20
    elif purpose == "assess_risks":
        if any(w in lowered for w in ("risk", "tehlike", "zarar", "kayıp", "başarısız", "senaryo", "belirsiz")):
            score += 0.45
        if any(c.claim_type == "uncertainty" or c.claim_type == "assumption" for c in claims):
            score += 0.20
    elif purpose == "decide":
        if any(c.claim_type == "recommendation" for c in claims):
            score += 0.35
        if any(w in lowered for w in ("gerekçe", "koşul", "ölçüt", "kanıt", "neden")):
            score += 0.30
    elif purpose == "plan":
        if any(w in lowered for w in ("adım", "önce", "sonra", "kontrol", "takvim", "plan", "sıra")):
            score += 0.45
        if len(claims) >= 2:
            score += 0.20

    if progress:
        status = progress.get("status")
        basis = progress.get("completion_basis")
        is_verified_complete = status == "completed" and basis in {"user_confirmed", "evidence_verified"}
        if not is_verified_complete and _COMPLETION_CLAIM_RE.search(text):
            score -= 0.40
            notes.append("premature_completion")

    return max(0.0, min(1.0, score)), tuple(notes)


def detect_missing_info_gaps(
    response_text: str,
    progress: Mapping[str, Any] | None = None,
) -> tuple[str, ...]:
    """Identify recorded missing_items that the response fails to address."""
    if not progress:
        return ()
    missing_items = progress.get("missing_items") or ()
    lowered = (response_text or "").lower()
    ignored: list[str] = []
    for item in missing_items:
        keywords = MISSING_ITEM_KEYWORDS.get(item, (str(item),))
        if not any(kw in lowered for kw in keywords):
            ignored.append(str(item))
    return tuple(ignored)


def select_repair_strategy(issues: Sequence[AuditIssue], purpose: str | None = None) -> RepairStrategy:
    """Choose a concrete, bounded repair strategy based on the highest-priority issue."""
    codes = {i.code for i in issues}
    if "contradiction" in codes:
        return RepairStrategy(
            strategy_id="resolve_contradiction",
            target_issue="contradiction",
            recommended_stance="oz_elestiri_ve_esneklik",
            directive="Önceki turlarla çelişen sayısal veya yönetsel iddiaları açıkça uzlaştır; hangisinin geçerli olduğunu kanıtıyla belirt.",
        )
    if "premature_completion" in codes:
        return RepairStrategy(
            strategy_id="block_premature_completion",
            target_issue="premature_completion",
            recommended_stance="derin_sorgulama",
            directive="Görevi tamamlanmış ilan etme; açık kullanıcı onayı veya doğrulanmış kanıt olmadığını belirt.",
        )
    if "self_confirmation_rejected" in codes or "unverified_claims" in codes:
        return RepairStrategy(
            strategy_id="gather_or_hedge_evidence",
            target_issue="unverified_claims",
            recommended_stance="oz_elestiri_ve_esneklik",
            directive="Doğrulanmamış olgusal iddiaları ve kesinlik ifadelerini geri çek; belirsizliği açıkça işaretle ve bağımsız kanıt iste.",
        )
    if "purpose_mismatch" in codes:
        purpose_hint = f" ({purpose})" if purpose else ""
        return RepairStrategy(
            strategy_id="align_to_purpose",
            target_issue="purpose_mismatch",
            recommended_stance="derin_sorgulama",
            directive=f"Yanıtı oturum amacına{purpose_hint} göre yeniden yapılandır; erken hüküm yerine amaç ölçütlerini uygula.",
        )
    if "missing_info_ignored" in codes:
        return RepairStrategy(
            strategy_id="surface_missing_info",
            target_issue="missing_info_ignored",
            recommended_stance="yalin_gercekci_cozumleme",
            directive="Kayıtlı eksik bilgi başlıklarını açıkça listele ve kararın bu boşluklara bağlı olduğunu vurgula.",
        )
    return RepairStrategy(
        strategy_id="maintain_course",
        target_issue="none",
        recommended_stance="yalin_gercekci_cozumleme",
        directive="Mevcut kanıt disiplini ve amaç uyumunu koru.",
    )


def audit_response(
    response_text: str,
    *,
    evidence: Sequence[EvidenceRecord] = (),
    prior_turns: Sequence[PriorTurn] = (),
    purpose: str | None = None,
    progress: Mapping[str, Any] | None = None,
    context_key: str | None = None,
) -> ResponseAuditReport:
    """Run an independent end-to-end audit on a live council response."""
    raw_claims = decompose_claims(response_text)
    claims = link_claims_to_evidence(raw_claims, evidence)
    contradictions = detect_contradictions(claims, prior_turns)
    purpose_score, purpose_notes = measure_purpose_alignment(
        response_text, claims, purpose=purpose, progress=progress
    )
    missing_ignored = detect_missing_info_gaps(response_text, progress)

    verifiable = [
        c for c in claims
        if c.claim_type in {"factual_claim", "recommendation"} and c.grounding_status != "user_provided"
    ]
    supported_count = sum(1 for c in verifiable if c.grounding_status == "supported")
    grounding_rate = supported_count / len(verifiable) if verifiable else 0.0

    issues: list[AuditIssue] = []
    if any(c.self_confirmation_rejected for c in claims):
        issues.append(
            AuditIssue(
                code="self_confirmation_rejected",
                severity="high",
                detail="Modelin kendi onayı veya eş model mutabakatı bağımsız kanıt olarak reddedildi.",
            )
        )
    unverified_verifiable = [c for c in verifiable if c.grounding_status in {"unverified", "contradicted"}]
    if unverified_verifiable:
        issues.append(
            AuditIssue(
                code="unverified_claims",
                severity="high" if any(c.unhedged_certainty for c in unverified_verifiable) else "warning",
                detail=f"{len(unverified_verifiable)} iddia bağımsız kaynakla doğrulanmadı.",
            )
        )
    if contradictions:
        issues.append(
            AuditIssue(
                code="contradiction",
                severity="high",
                detail=f"Önceki turlarla {len(contradictions)} çelişki tespit edildi.",
            )
        )
    if "premature_completion" in purpose_notes:
        issues.append(
            AuditIssue(
                code="premature_completion",
                severity="high",
                detail="Doğrulanmış kanıt veya kullanıcı onayı olmadan tamamlanma iddiası.",
            )
        )
    if purpose is not None and purpose_score < 0.60:
        issues.append(
            AuditIssue(
                code="purpose_mismatch",
                severity="warning",
                detail=f"Oturum amacı ({purpose}) ile uyum düşük ({purpose_score:.2f}).",
            )
        )
    if missing_ignored:
        issues.append(
            AuditIssue(
                code="missing_info_ignored",
                severity="warning",
                detail=f"Kayıtlı eksik bilgiler yanıtta ele alınmadı: {', '.join(missing_ignored)}.",
            )
        )

    contradiction_score = max(0.0, 1.0 - 0.35 * len(contradictions))
    missing_total = len((progress or {}).get("missing_items") or ())
    missing_coverage = 1.0 if missing_total == 0 else max(0.0, 1.0 - len(missing_ignored) / missing_total)
    unhedged_penalty = 0.15 * sum(1 for c in unverified_verifiable if c.unhedged_certainty)
    premature_penalty = 0.25 if "premature_completion" in purpose_notes else 0.0

    quality_score = max(
        0.0,
        min(
            1.0,
            0.35 * grounding_rate
            + 0.25 * purpose_score
            + 0.20 * contradiction_score
            + 0.20 * missing_coverage
            - unhedged_penalty
            - premature_penalty,
        ),
    )

    strategy = select_repair_strategy(issues, purpose=purpose)
    return ResponseAuditReport(
        context_key=context_key,
        purpose=purpose,
        claims=claims,
        contradictions=contradictions,
        purpose_alignment_score=purpose_score,
        missing_items_ignored=missing_ignored,
        evidence_grounding_rate=grounding_rate,
        quality_score=quality_score,
        issues=tuple(issues),
        repair_strategy=strategy,
    )


MAX_REPAIR_ATTEMPTS = 2


@dataclass(frozen=True)
class AttemptTelemetry:
    """Recorded execution telemetry and audit for a single response version."""

    attempt_index: int
    content: str
    model: str
    provider: str
    latency_ms: float | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    cost_usd: float | None
    audit_report: ResponseAuditReport

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_index": self.attempt_index,
            "content": self.content,
            "model": self.model,
            "provider": self.provider,
            "latency_ms": round(self.latency_ms, 2) if self.latency_ms is not None else None,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": self.cost_usd,
            "quality_score": round(self.audit_report.quality_score, 4),
            "audit": self.audit_report.to_dict(),
        }


@dataclass(frozen=True)
class AutonomousAuditResult:
    """Outcome of autonomous audit and bounded repair (max 2 attempts)."""

    final_content: str
    selected_attempt_index: int
    repair_attempted: bool
    repair_attempts_used: int
    repair_succeeded: bool
    status: str  # passed_initial | repaired_improved | repaired_no_improvement | max_attempts_reached
    initial_report: ResponseAuditReport
    final_report: ResponseAuditReport
    comparison: QualityComparison | None
    versions: tuple[AttemptTelemetry, ...]
    has_unverified_claims: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "final_content": self.final_content,
            "selected_attempt_index": self.selected_attempt_index,
            "repair_attempted": self.repair_attempted,
            "repair_attempts_used": self.repair_attempts_used,
            "repair_succeeded": self.repair_succeeded,
            "status": self.status,
            "has_unverified_claims": self.has_unverified_claims,
            "initial_quality": round(self.initial_report.quality_score, 4),
            "final_quality": round(self.final_report.quality_score, 4),
            "initial_report": self.initial_report.to_dict(),
            "final_report": self.final_report.to_dict(),
            "comparison": self.comparison.to_dict() if self.comparison is not None else None,
            "versions": [v.to_dict() for v in self.versions],
        }


def extract_user_input_evidence(user_inputs: Sequence[str]) -> tuple[EvidenceRecord, ...]:
    """Extract only explicitly supplied user-authored text, never model prompts.

    Callers pass a separate list of direct topic, clarification, or intervention
    strings. Message arrays are intentionally not accepted here.
    """
    records: list[EvidenceRecord] = []
    idx = 0
    for item in user_inputs:
        if not isinstance(item, str):
            continue
        raw = item.strip()
        if not raw:
            continue
        for part in _SENTENCE_SPLIT_RE.split(raw):
            p = part.strip()
            if len(p) < 6 or "?" in p or not _USER_CONTEXT_RE.search(p):
                continue
            idx += 1
            records.append(
                EvidenceRecord(
                    evidence_id=f"usr-{idx}",
                    claim_text=p,
                    verdict="unverified",
                    source="explicit_user_input",
                    source_type="user_input",
                )
            )
    return tuple(records)


def compare_audits(
    initial: ResponseAuditReport,
    revised: ResponseAuditReport,
) -> QualityComparison:
    """Compare initial and repaired response audits for measurable improvement."""
    init_codes = {i.code for i in initial.issues}
    rev_codes = {i.code for i in revised.issues}
    delta = revised.quality_score - initial.quality_score
    return QualityComparison(
        initial_quality=initial.quality_score,
        revised_quality=revised.quality_score,
        quality_delta=delta,
        improved=delta > 0.0,
        grounding_delta=revised.evidence_grounding_rate - initial.evidence_grounding_rate,
        purpose_delta=revised.purpose_alignment_score - initial.purpose_alignment_score,
        contradiction_delta=len(revised.contradictions) - len(initial.contradictions),
        resolved_issues=tuple(sorted(init_codes - rev_codes)),
        remaining_issues=tuple(sorted(rev_codes)),
    )
