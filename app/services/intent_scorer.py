"""Multi-dimensional customer intent analysis and scoring engine."""

import re

from app.config import get_settings
from app.db.schemas import IntentBreakdown

_HIGH_INTENT_KEYWORDS = {
    "enterprise": 12.0,
    "pricing": 8.0,
    "quote": 10.0,
    "contract": 11.0,
    "purchase": 10.0,
    "buy": 8.0,
    "demo": 9.0,
    "sla": 9.0,
    "human": 18.0,
    "agent": 15.0,
    "representative": 16.0,
    "manager": 16.0,
    "escalate": 18.0,
    "refund": 14.0,
    "cancel": 12.0,
    "complaint": 14.0,
    "broken": 10.0,
    "outage": 15.0,
    "invoice": 8.0,
    "security": 10.0,
}

_NEGATIVE_SENTIMENT_TERMS = {
    "angry", "frustrated", "unacceptable", "terrible", "worst", "disappointed",
    "waiting", "broken", "failed", "scam", "lawsuit", "useless", "ridiculous",
    "outage", "escalate", "escalation", "refund",
}

_URGENCY_TERMS = {
    "urgent", "asap", "immediately", "today", "now", "critical", "deadline", "emergency",
}


class IntentScorer:
    """Computes a 0-100 multi-dimensional intent score from text, conversation depth, and customer tier."""

    def score(
        self,
        normalized_text: str,
        raw_text: str = "",
        turn_count: int = 1,
        vip_tier: str = "standard",
        previous_score: float = 0.0,
    ) -> IntentBreakdown:
        settings = get_settings()
        combined = f"{normalized_text} {raw_text}".lower()
        tokens = set(re.findall(r"[a-z0-9_]+", combined))

        # 1. Keyword dimension (0 - 35)
        matched_kw = [kw for kw in _HIGH_INTENT_KEYWORDS if kw in tokens or kw in combined]
        kw_score = min(35.0, sum(_HIGH_INTENT_KEYWORDS[kw] for kw in matched_kw))

        # 2. Sentiment / emotion dimension (0 - 25)
        neg_hits = sum(1 for w in _NEGATIVE_SENTIMENT_TERMS if w in tokens)
        exclamations = min(3, combined.count("!"))
        all_caps_words = sum(1 for w in raw_text.split() if len(w) >= 4 and w.isupper())
        sentiment_score = min(25.0, neg_hits * 8.0 + exclamations * 2.5 + all_caps_words * 3.0)
        if any(w in tokens for w in {"buy", "purchase", "enterprise", "quote", "contract"}):
            sentiment_score = min(25.0, max(sentiment_score, 12.0))

        # 3. Inquiry depth dimension (0 - 20)
        word_count = len(combined.split())
        question_marks = combined.count("?")
        has_order_or_api = bool(re.search(r"(ord-\d+|#\d+|api|webhook|sso|soc2|gdpr)", combined))
        depth_score = min(
            20.0,
            min(turn_count, 5) * 2.5
            + (4.0 if word_count >= 18 else 1.5 if word_count >= 8 else 0.0)
            + min(question_marks, 3) * 1.5
            + (4.0 if has_order_or_api else 0.0),
        )

        # 4. Urgency & VIP dimension (0 - 20)
        urg_hits = sum(1 for w in _URGENCY_TERMS if w in tokens)
        tier_boost = 10.0 if vip_tier == "enterprise" else 6.0 if vip_tier == "vip" else 0.0
        explicit_human_req = (
            ("human" in tokens and bool(tokens & {"agent", "manager", "representative", "specialist"}))
            or "escalate" in tokens
            or "escalation" in tokens
        )
        urgency_score = min(20.0, urg_hits * 7.0 + tier_boost + (8.0 if explicit_human_req else 0.0))

        # Momentum blend with previous conversation score (capped)
        raw_total = kw_score + sentiment_score + depth_score + urgency_score
        if explicit_human_req and ("refund" in tokens or urg_hits > 0 or neg_hits > 0):
            raw_total = max(raw_total, get_settings().intent_escalation_threshold + 5.0)
        blended = max(raw_total, 0.7 * raw_total + 0.3 * previous_score)
        total_score = round(min(100.0, blended), 2)

        # Intent classification label
        if any(w in tokens for w in {"human", "agent", "representative", "manager", "escalate"}):
            label = "human_escalation_request"
        elif any(w in tokens for w in {"refund", "cancel", "complaint", "broken", "outage"}):
            label = "complaint_or_refund"
        elif any(w in tokens for w in {"enterprise", "pricing", "quote", "contract", "buy", "purchase", "demo"}):
            label = "high_value_sales"
        elif has_order_or_api:
            label = "technical_or_order_support"
        else:
            label = "general_inquiry"

        threshold = settings.intent_escalation_threshold
        exceeded = total_score >= threshold
        rationale = (
            f"label={label}; keywords={matched_kw or ['none']} ({kw_score:.1f}/35); "
            f"sentiment={sentiment_score:.1f}/25; depth(turns={turn_count})={depth_score:.1f}/20; "
            f"urgency(tier={vip_tier})={urgency_score:.1f}/20"
        )

        return IntentBreakdown(
            total_score=total_score,
            keyword_score=round(kw_score, 2),
            sentiment_score=round(sentiment_score, 2),
            depth_score=round(depth_score, 2),
            urgency_score=round(urgency_score, 2),
            intent_label=label,
            threshold=threshold,
            threshold_exceeded=exceeded,
            rationale=rationale,
        )


intent_scorer = IntentScorer()
