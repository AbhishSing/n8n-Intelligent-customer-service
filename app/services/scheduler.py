"""Intelligent human customer service assignment and priority queue scheduler."""

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import asc, desc
from sqlalchemy.orm import Session

from app.db.models import AgentAssignment, Conversation, HumanAgent


class AssignmentScheduler:
    """Assigns escalated conversations to best-fit agents or prioritizes a waiting queue."""

    def _score_candidate(self, agent: HumanAgent, language: str, intent_label: str) -> float:
        load_ratio = agent.active_chats / max(1, agent.max_concurrent_chats)
        score = (1.0 - load_ratio) * 40.0
        if language in (agent.languages or []):
            score += 50.0
        elif "en" in (agent.languages or []):
            score += 15.0
        skills = set(s.lower() for s in (agent.skills or []))
        if "sales" in skills and intent_label == "high_value_sales":
            score += 20.0
        elif "billing" in skills and intent_label == "complaint_or_refund":
            score += 20.0
        elif "technical" in skills and intent_label == "technical_or_order_support":
            score += 20.0
        return score

    def assign_or_enqueue(
        self,
        db: Session,
        conversation: Conversation,
        intent_score: float,
        intent_label: str,
        language: str,
    ) -> dict[str, Any]:
        # Check if already assigned to an active agent
        if conversation.status == "assigned_human" and conversation.assigned_agent_id:
            agent = db.get(HumanAgent, conversation.assigned_agent_id)
            if agent:
                return {
                    "action": "already_assigned",
                    "agent_id": agent.id,
                    "agent_name": agent.name,
                    "priority_score": intent_score,
                    "queue_position": 0,
                }

        candidates = (
            db.query(HumanAgent)
            .filter(HumanAgent.status == "online")
            .all()
        )
        available = [a for a in candidates if a.active_chats < a.max_concurrent_chats]

        if available:
            best = max(available, key=lambda a: self._score_candidate(a, language, intent_label))
            best.active_chats += 1
            if best.active_chats >= best.max_concurrent_chats:
                best.status = "busy"

            now = datetime.now(timezone.utc)
            conversation.status = "assigned_human"
            conversation.assigned_agent_id = best.id

            # Close any prior queued assignment for this conversation
            existing_queued = (
                db.query(AgentAssignment)
                .filter(AgentAssignment.conversation_id == conversation.id, AgentAssignment.status == "queued")
                .first()
            )
            if existing_queued:
                existing_queued.agent_id = best.id
                existing_queued.status = "active"
                existing_queued.priority_score = intent_score
                existing_queued.assigned_at = now
            else:
                db.add(AgentAssignment(
                    conversation_id=conversation.id,
                    agent_id=best.id,
                    priority_score=intent_score,
                    status="active",
                    assigned_at=now,
                    notes=f"Auto-assigned on {intent_label}",
                ))
            db.flush()
            return {
                "action": "assigned",
                "agent_id": best.id,
                "agent_name": best.name,
                "agent_email": best.email,
                "priority_score": intent_score,
                "queue_position": 0,
            }

        # No capacity: enqueue or update priority in queue
        now = datetime.now(timezone.utc)
        conversation.status = "queued_human"
        if conversation.queued_at is None:
            conversation.queued_at = now

        existing = (
            db.query(AgentAssignment)
            .filter(AgentAssignment.conversation_id == conversation.id, AgentAssignment.status == "queued")
            .first()
        )
        if existing:
            existing.priority_score = max(existing.priority_score, intent_score)
        else:
            db.add(AgentAssignment(
                conversation_id=conversation.id,
                agent_id=None,
                priority_score=intent_score,
                status="queued",
                notes=f"Queued on {intent_label} (all agents at capacity)",
            ))
        db.flush()

        pos = self.get_queue_position(db, conversation.id)
        return {
            "action": "queued",
            "agent_id": None,
            "agent_name": None,
            "priority_score": intent_score,
            "queue_position": pos,
        }

    def get_queue(self, db: Session) -> list[dict[str, Any]]:
        rows = (
            db.query(AgentAssignment, Conversation)
            .join(Conversation, AgentAssignment.conversation_id == Conversation.id)
            .filter(AgentAssignment.status == "queued")
            .order_by(desc(AgentAssignment.priority_score), asc(AgentAssignment.created_at))
            .all()
        )
        result = []
        for idx, (assignment, conv) in enumerate(rows, start=1):
            result.append({
                "position": idx,
                "assignment_id": assignment.id,
                "conversation_id": conv.id,
                "customer_id": conv.customer_id,
                "platform": conv.platform,
                "language": conv.detected_language,
                "priority_score": assignment.priority_score,
                "queued_at": assignment.created_at.isoformat(),
                "notes": assignment.notes,
            })
        return result

    def get_queue_position(self, db: Session, conversation_id: int) -> int:
        for item in self.get_queue(db):
            if item["conversation_id"] == conversation_id:
                return item["position"]
        return 0

    def resolve_and_dispatch_next(self, db: Session, conversation_id: int) -> Optional[dict[str, Any]]:
        conv = db.get(Conversation, conversation_id)
        if not conv:
            return None

        now = datetime.now(timezone.utc)
        if conv.assigned_agent_id:
            agent = db.get(HumanAgent, conv.assigned_agent_id)
            if agent and agent.active_chats > 0:
                agent.active_chats -= 1
                if agent.status == "busy" and agent.active_chats < agent.max_concurrent_chats:
                    agent.status = "online"

        active_assignment = (
            db.query(AgentAssignment)
            .filter(AgentAssignment.conversation_id == conversation_id, AgentAssignment.status == "active")
            .first()
        )
        if active_assignment:
            active_assignment.status = "resolved"
            active_assignment.resolved_at = now

        conv.status = "resolved"
        conv.assigned_agent_id = None
        db.flush()

        # Dispatch highest-priority waiting conversation if capacity opened up
        next_item = (
            db.query(AgentAssignment)
            .filter(AgentAssignment.status == "queued")
            .order_by(desc(AgentAssignment.priority_score), asc(AgentAssignment.created_at))
            .first()
        )
        if next_item:
            next_conv = db.get(Conversation, next_item.conversation_id)
            if next_conv:
                return self.assign_or_enqueue(
                    db=db,
                    conversation=next_conv,
                    intent_score=next_item.priority_score,
                    intent_label="queued_priority_dispatch",
                    language=next_conv.detected_language,
                )
        return None


scheduler = AssignmentScheduler()
