"""Core orchestration pipeline invoked by API endpoints, n8n workflows, and async queue workers."""

import time
from typing import Any, Optional

from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.adapters.base import adapter_registry
from app.config import get_settings
from app.db.models import Conversation, Customer, IntentScoreHistory, Message
from app.db.schemas import (
    LatencyBreakdown,
    ProcessMessageResponse,
    UnifiedInboundMessage,
    UnifiedOutboundMessage,
)
from app.metrics import inference_limiter, metrics_registry
from app.services.crm import crm_service
from app.services.intent_scorer import intent_scorer
from app.services.rag import rag_service
from app.services.scheduler import scheduler
from app.services.translation import translation_service


class CustomerServiceOrchestrator:
    """Executes all business logic cleanly separated from n8n workflow orchestration."""

    async def process_unified_message(self, db: Session, inbound: UnifiedInboundMessage) -> ProcessMessageResponse:
        t_start = time.perf_counter()
        settings = get_settings()

        async with inference_limiter:
            # 1. Upsert Customer & Open Conversation
            customer = (
                db.query(Customer)
                .filter(
                    Customer.platform == inbound.platform,
                    Customer.platform_user_id == inbound.platform_user_id,
                )
                .first()
            )
            if not customer:
                customer = Customer(
                    platform=inbound.platform,
                    platform_user_id=inbound.platform_user_id,
                    display_name=inbound.display_name,
                    phone=inbound.phone,
                    email=inbound.email,
                )
                db.add(customer)
                db.flush()
            else:
                if inbound.display_name and not customer.display_name:
                    customer.display_name = inbound.display_name
                if inbound.phone and not customer.phone:
                    customer.phone = inbound.phone
                if inbound.email and not customer.email:
                    customer.email = inbound.email

            conversation = (
                db.query(Conversation)
                .filter(Conversation.customer_id == customer.id, Conversation.status != "resolved")
                .order_by(desc(Conversation.id))
                .first()
            )
            if not conversation:
                conversation = Conversation(
                    customer_id=customer.id,
                    platform=inbound.platform,
                    status="bot",
                )
                db.add(conversation)
                db.flush()

            # 2. Language Identification & Inbound Translation
            t0 = time.perf_counter()
            detected_lang = translation_service.detect_language(inbound.text)
            translated_query = await translation_service.translate(
                inbound.text, detected_lang, settings.default_kb_language
            )
            translation_in_ms = (time.perf_counter() - t0) * 1000.0

            customer.preferred_language = detected_lang
            conversation.detected_language = detected_lang

            # Archive inbound message
            inbound_msg = Message(
                conversation_id=conversation.id,
                external_message_id=inbound.external_message_id,
                direction="inbound",
                sender_type="customer",
                message_type=inbound.message_type,
                content_original=inbound.text,
                detected_language=detected_lang,
                content_translated=translated_query,
                attachments=[a.model_dump() for a in inbound.attachments],
                extra_data=inbound.raw_payload,
            )
            db.add(inbound_msg)
            db.flush()

            # 3. Multi-dimensional Intent Scoring
            t0 = time.perf_counter()
            turn_count = (
                db.query(Message)
                .filter(Message.conversation_id == conversation.id, Message.direction == "inbound")
                .count()
            )
            intent = intent_scorer.score(
                normalized_text=translated_query,
                raw_text=inbound.text,
                turn_count=turn_count,
                vip_tier=customer.vip_tier,
                previous_score=conversation.current_intent_score,
            )
            intent_ms = (time.perf_counter() - t0) * 1000.0

            conversation.current_intent_score = intent.total_score
            db.add(IntentScoreHistory(
                conversation_id=conversation.id,
                message_id=inbound_msg.id,
                total_score=intent.total_score,
                keyword_score=intent.keyword_score,
                sentiment_score=intent.sentiment_score,
                depth_score=intent.depth_score,
                urgency_score=intent.urgency_score,
                intent_label=intent.intent_label,
                threshold_exceeded=intent.threshold_exceeded,
                rationale=intent.rationale,
            ))

            # 4. Decision: Already human-handled, Escalate to Human, or RAG AI Reply
            t0 = time.perf_counter()
            rag_sources: list[dict[str, Any]] = []
            assignment_info: Optional[dict[str, Any]] = None

            if conversation.status == "assigned_human":
                route_action = "human_active"
                assignment_info = scheduler.assign_or_enqueue(
                    db, conversation, intent.total_score, intent.intent_label, detected_lang
                )
                english_reply = (
                    f"Your message has been forwarded directly to {assignment_info.get('agent_name', 'your assigned specialist')}."
                )
            elif intent.threshold_exceeded or conversation.status == "queued_human":
                assignment_info = scheduler.assign_or_enqueue(
                    db, conversation, intent.total_score, intent.intent_label, detected_lang
                )
                if assignment_info["action"] == "assigned":
                    route_action = "assign_human"
                    english_reply = (
                        f"I am connecting you directly with {assignment_info['agent_name']} from our team "
                        "who has full context of your inquiry."
                    )
                else:
                    route_action = "queue_human"
                    english_reply = (
                        f"Your request has been prioritized for a human specialist "
                        f"(Priority score: {intent.total_score:.0f}/100, Queue position: #{assignment_info['queue_position']}). "
                        "An agent will join shortly."
                    )
                crm_service.ensure_followup_on_escalation(
                    db,
                    customer,
                    conversation.id,
                    intent.total_score,
                    f"Escalated ({intent.intent_label}): {translated_query[:180]}",
                )
            else:
                route_action = "ai_reply"
                recent_msgs = (
                    db.query(Message)
                    .filter(Message.conversation_id == conversation.id)
                    .order_by(desc(Message.id))
                    .limit(6)
                    .all()
                )
                history_lines = [
                    f"{m.sender_type}: {m.content_translated or m.content_original}"
                    for m in reversed(recent_msgs)
                ]
                english_reply, rag_sources = await rag_service.generate_reply(
                    question=translated_query,
                    history_lines=history_lines,
                )
            rag_ms = (time.perf_counter() - t0) * 1000.0

            # 5. Translate Reply Back to Customer Language
            t0 = time.perf_counter()
            localized_reply = await translation_service.translate(
                english_reply, settings.default_kb_language, detected_lang
            )
            translation_out_ms = (time.perf_counter() - t0) * 1000.0

            # 6. Format Outbound Platform Payload & Archive Outbound Message
            adapter = adapter_registry.get(inbound.platform)
            outbound = UnifiedOutboundMessage(
                platform=inbound.platform,
                platform_user_id=inbound.platform_user_id,
                text=localized_reply,
                reply_token=inbound.raw_payload.get("replyToken"),
                metadata={"conversation_id": conversation.id, "route_action": route_action},
            )
            outbound_payload = adapter.format_outbound(outbound)

            db.add(Message(
                conversation_id=conversation.id,
                direction="outbound",
                sender_type="ai" if route_action == "ai_reply" else "system",
                message_type="text",
                content_original=localized_reply,
                detected_language=detected_lang,
                content_translated=english_reply,
                extra_data={"rag_sources": rag_sources, "route_action": route_action},
            ))

            # 7. Sync CRM Contact & Interaction Log
            t0 = time.perf_counter()
            await crm_service.sync_customer(db, customer)
            await crm_service.sync_interaction(
                db,
                customer,
                summary=f"[{route_action} | score={intent.total_score}] Q: {translated_query[:160]} | A: {english_reply[:160]}",
                metadata={"platform": inbound.platform, "conversation_id": conversation.id},
            )
            crm_ms = (time.perf_counter() - t0) * 1000.0

            db.commit()

            total_ms = (time.perf_counter() - t_start) * 1000.0
            within_sla = total_ms <= (settings.sla_target_seconds * 1000.0)
            metrics_registry.record_message(
                platform=inbound.platform,
                route_action=route_action,
                total_ms=total_ms,
                stages={
                    "translation_in_ms": translation_in_ms,
                    "intent_ms": intent_ms,
                    "rag_ms": rag_ms,
                    "translation_out_ms": translation_out_ms,
                    "crm_ms": crm_ms,
                },
            )

            return ProcessMessageResponse(
                conversation_id=conversation.id,
                customer_id=customer.id,
                platform=inbound.platform,
                detected_language=detected_lang,
                translated_query=translated_query,
                route_action=route_action,
                reply_text=localized_reply,
                reply_language=detected_lang,
                rag_sources=rag_sources,
                intent=intent,
                assignment=assignment_info,
                outbound_payload=outbound_payload,
                latency=LatencyBreakdown(
                    translation_in_ms=round(translation_in_ms, 2),
                    intent_ms=round(intent_ms, 2),
                    rag_ms=round(rag_ms, 2),
                    translation_out_ms=round(translation_out_ms, 2),
                    crm_ms=round(crm_ms, 2),
                    total_ms=round(total_ms, 2),
                    within_sla=within_sla,
                ),
            )


orchestrator = CustomerServiceOrchestrator()
