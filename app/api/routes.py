"""FastAPI REST endpoints for n8n orchestration, webhooks, RAG KB, CRM, and scheduling."""

import base64
from datetime import datetime, timezone
import json
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import desc, text
from sqlalchemy.orm import Session

from app.adapters.base import adapter_registry
from app.config import get_settings
from app.db.database import get_db
from app.db.models import (
    AgentAssignment,
    Conversation,
    CRMSyncLog,
    Customer,
    FollowUp,
    HumanAgent,
    IntentScoreHistory,
    KBDocument,
    Message,
)
from app.db.schemas import (
    CRMCustomerUpdate,
    FollowUpCreate,
    HumanAgentCreate,
    HumanAgentStatusUpdate,
    KBSearchRequest,
    KBTextIngestRequest,
    KBUrlIngestRequest,
    N8NProcessRequest,
)
from app.metrics import metrics_registry
from app.queue.message_queue import message_queue
from app.services.crm import crm_service
from app.services.orchestrator import orchestrator
from app.services.rag import extract_text_from_bytes, rag_service
from app.services.scheduler import scheduler

router = APIRouter()


# ---------------------------------------------------------------------------
# Health & Observability
# ---------------------------------------------------------------------------
@router.get("/health")
def health_check(db: Session = Depends(get_db)) -> dict[str, Any]:
    db.execute(text("SELECT 1"))
    customer_count = db.query(Customer).count()
    return {
        "status": "ok",
        "platforms": adapter_registry.list_platforms(),
        "queue": message_queue.stats(),
        "customers_count": customer_count,
        "llm_backend": get_settings().llm_backend,
    }


@router.get("/metrics", response_class=PlainTextResponse)
def prometheus_metrics() -> PlainTextResponse:
    return PlainTextResponse(metrics_registry.export_prometheus(), media_type="text/plain; version=0.0.4")


@router.get("/api/v1/metrics/summary")
def metrics_summary() -> dict[str, Any]:
    return {
        "metrics": metrics_registry.snapshot(),
        "queue": message_queue.stats(),
    }


# ---------------------------------------------------------------------------
# n8n Orchestration & Multi-Platform Webhooks
# ---------------------------------------------------------------------------
@router.post("/api/v1/n8n/process")
async def n8n_process_message(req: N8NProcessRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Primary endpoint called by n8n HTTP Request node.

    Keeps n8n thin: n8n forwards the raw webhook payload (or normalized object)
    and receives back `route_action` + `outbound_payload` for simple Switch routing.
    """
    try:
        adapter = adapter_registry.get(req.platform)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if req.unified_message is not None:
        inbound_list = [req.unified_message]
    elif req.raw_payload is not None:
        inbound_list = adapter.parse_inbound(req.raw_payload)
    else:
        raise HTTPException(status_code=400, detail="Provide either 'unified_message' or 'raw_payload'.")

    if not inbound_list:
        return {"status": "ignored", "reason": "No user messages in payload", "results": []}

    if req.enqueue:
        tasks = []
        for msg in inbound_list:
            t = await message_queue.enqueue(msg.platform, msg.model_dump(mode="json"))
            tasks.append({"task_id": t.task_id, "platform": t.platform})
        return {"status": "queued", "tasks": tasks}

    results = []
    for msg in inbound_list:
        res = await orchestrator.process_unified_message(db, msg)
        results.append(res.model_dump(mode="json"))

    primary = results[0]
    return {
        "status": "processed",
        "route_action": primary["route_action"],
        "reply_text": primary["reply_text"],
        "outbound_payload": primary["outbound_payload"],
        "results": results,
    }


@router.get("/api/v1/webhooks/whatsapp")
def whatsapp_verify(
    hub_mode: str = Query(default="", alias="hub.mode"),
    hub_verify_token: str = Query(default="", alias="hub.verify_token"),
    hub_challenge: str = Query(default="", alias="hub.challenge"),
) -> Response:
    if hub_mode == "subscribe" and hub_verify_token == get_settings().whatsapp_verify_token:
        return PlainTextResponse(hub_challenge)
    raise HTTPException(status_code=403, detail="Invalid WhatsApp verify token")


@router.post("/api/v1/webhooks/{platform}")
async def platform_webhook(
    platform: str,
    request: Request,
    async_queue: bool = Query(default=False, alias="async"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        adapter = adapter_registry.get(platform)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    raw_body = await request.body()
    if not adapter.verify_signature(request.headers, raw_body):
        raise HTTPException(status_code=401, detail=f"Invalid {platform} webhook signature")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    inbound_list = adapter.parse_inbound(payload)
    if not inbound_list:
        return {"status": "ok", "processed": 0}

    if async_queue:
        task_ids = []
        for msg in inbound_list:
            t = await message_queue.enqueue(platform, msg.model_dump(mode="json"))
            task_ids.append(t.task_id)
        return {"status": "queued", "task_ids": task_ids}

    responses = []
    for msg in inbound_list:
        res = await orchestrator.process_unified_message(db, msg)
        responses.append(res.model_dump(mode="json"))

    return {"status": "ok", "processed": len(responses), "results": responses}


# ---------------------------------------------------------------------------
# Queue Management
# ---------------------------------------------------------------------------
@router.get("/api/v1/queue/status")
def queue_status() -> dict[str, Any]:
    return {
        "stats": message_queue.stats(),
        "dlq": message_queue.list_dlq(),
    }


@router.post("/api/v1/queue/drain")
async def drain_queue() -> dict[str, Any]:
    count = await message_queue.drain_once()
    return {"drained": count, "stats": message_queue.stats()}


# ---------------------------------------------------------------------------
# Knowledge Base & RAG
# ---------------------------------------------------------------------------
@router.get("/api/v1/kb/documents")
def list_kb_documents(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    docs = db.query(KBDocument).order_by(desc(KBDocument.id)).all()
    return [
        {
            "id": d.id,
            "title": d.title,
            "source_type": d.source_type,
            "source_ref": d.source_ref,
            "language": d.language,
            "chunk_count": d.chunk_count,
            "char_count": d.char_count,
            "status": d.status,
            "created_at": d.created_at.isoformat(),
        }
        for d in docs
    ]


@router.post("/api/v1/kb/documents")
def ingest_kb_text(req: KBTextIngestRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    doc = rag_service.ingest_text(
        db=db,
        title=req.title,
        content=req.content,
        source_type=req.source_type,
        language=req.language,
        metadata=req.metadata,
    )
    db.commit()
    return {"id": doc.id, "title": doc.title, "chunk_count": doc.chunk_count, "status": doc.status}


class KBFileUploadBase64(BaseModel):
    filename: str
    content_base64: str
    title: Optional[str] = None
    language: str = "en"


@router.post("/api/v1/kb/documents/upload")
async def upload_kb_file(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Supports JSON base64 payload or raw binary upload with X-Filename header (PDF, DOCX, HTML, TXT, MD)."""
    ctype = request.headers.get("content-type", "")
    if "application/json" in ctype:
        body = await request.json()
        parsed = KBFileUploadBase64(**body)
        filename = parsed.filename
        raw_bytes = base64.b64decode(parsed.content_base64)
        title = parsed.title or filename
        language = parsed.language
    else:
        filename = request.headers.get("x-filename", "document.txt")
        title = request.headers.get("x-title", filename)
        language = request.headers.get("x-language", "en")
        raw_bytes = await request.body()

    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Empty file payload")

    text, source_type = extract_text_from_bytes(filename, raw_bytes)
    if not text.strip():
        raise HTTPException(status_code=400, detail="Could not extract text from uploaded file")

    doc = rag_service.ingest_text(
        db=db,
        title=title,
        content=text,
        source_type=source_type,
        source_ref=filename,
        language=language,
    )
    db.commit()
    return {
        "id": doc.id,
        "title": doc.title,
        "source_type": doc.source_type,
        "chunk_count": doc.chunk_count,
        "char_count": doc.char_count,
    }


@router.post("/api/v1/kb/documents/url")
async def ingest_kb_url(req: KBUrlIngestRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        doc = await rag_service.ingest_url(db=db, url=req.url, title=req.title, language=req.language)
        db.commit()
        return {"id": doc.id, "title": doc.title, "chunk_count": doc.chunk_count, "status": doc.status}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to ingest URL: {exc}")


@router.post("/api/v1/kb/search")
def search_kb(req: KBSearchRequest) -> dict[str, Any]:
    return {"results": rag_service.retrieve(req.query, top_k=req.top_k, language=req.language)}


@router.delete("/api/v1/kb/documents/{doc_id}")
def delete_kb_document(doc_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    if not rag_service.delete_document(db, doc_id):
        raise HTTPException(status_code=404, detail="Document not found")
    db.commit()
    return {"deleted": True, "id": doc_id}


# ---------------------------------------------------------------------------
# Human Agents, Scheduler & Conversations
# ---------------------------------------------------------------------------
@router.get("/api/v1/agents")
def list_agents(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    agents = db.query(HumanAgent).order_by(HumanAgent.id).all()
    return [
        {
            "id": a.id,
            "name": a.name,
            "email": a.email,
            "skills": a.skills,
            "languages": a.languages,
            "max_concurrent_chats": a.max_concurrent_chats,
            "active_chats": a.active_chats,
            "status": a.status,
        }
        for a in agents
    ]


@router.post("/api/v1/agents")
def create_agent(req: HumanAgentCreate, db: Session = Depends(get_db)) -> dict[str, Any]:
    agent = HumanAgent(**req.model_dump())
    db.add(agent)
    db.commit()
    return {"id": agent.id, "name": agent.name, "status": agent.status}


@router.patch("/api/v1/agents/{agent_id}/status")
def update_agent_status(agent_id: int, req: HumanAgentStatusUpdate, db: Session = Depends(get_db)) -> dict[str, Any]:
    agent = db.get(HumanAgent, agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    agent.status = req.status
    db.commit()
    return {"id": agent.id, "status": agent.status}


@router.get("/api/v1/scheduler/queue")
def get_priority_queue(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return scheduler.get_queue(db)


@router.get("/api/v1/conversations")
def list_conversations(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.query(Conversation).order_by(desc(Conversation.id)).limit(50).all()
    out = []
    for c in rows:
        out.append({
            "id": c.id,
            "customer_id": c.customer_id,
            "customer_name": c.customer.display_name or c.customer.platform_user_id,
            "platform": c.platform,
            "status": c.status,
            "assigned_agent_id": c.assigned_agent_id,
            "current_intent_score": c.current_intent_score,
            "detected_language": c.detected_language,
            "created_at": c.created_at.isoformat(),
        })
    return out


@router.get("/api/v1/conversations/{conversation_id}")
def get_conversation_detail(conversation_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    conv = db.get(Conversation, conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    msgs = db.query(Message).filter(Message.conversation_id == conversation_id).order_by(Message.id).all()
    scores = (
        db.query(IntentScoreHistory)
        .filter(IntentScoreHistory.conversation_id == conversation_id)
        .order_by(IntentScoreHistory.id)
        .all()
    )
    assignments = (
        db.query(AgentAssignment)
        .filter(AgentAssignment.conversation_id == conversation_id)
        .order_by(AgentAssignment.id)
        .all()
    )
    return {
        "id": conv.id,
        "platform": conv.platform,
        "status": conv.status,
        "current_intent_score": conv.current_intent_score,
        "detected_language": conv.detected_language,
        "assigned_agent_id": conv.assigned_agent_id,
        "messages": [
            {
                "id": m.id,
                "direction": m.direction,
                "sender_type": m.sender_type,
                "message_type": m.message_type,
                "content_original": m.content_original,
                "content_translated": m.content_translated,
                "detected_language": m.detected_language,
                "attachments": m.attachments,
                "created_at": m.created_at.isoformat(),
            }
            for m in msgs
        ],
        "intent_history": [
            {
                "id": s.id,
                "total_score": s.total_score,
                "keyword_score": s.keyword_score,
                "sentiment_score": s.sentiment_score,
                "depth_score": s.depth_score,
                "urgency_score": s.urgency_score,
                "intent_label": s.intent_label,
                "threshold_exceeded": s.threshold_exceeded,
                "rationale": s.rationale,
                "created_at": s.created_at.isoformat(),
            }
            for s in scores
        ],
        "assignments": [
            {
                "id": a.id,
                "agent_id": a.agent_id,
                "priority_score": a.priority_score,
                "status": a.status,
                "notes": a.notes,
            }
            for a in assignments
        ],
    }


@router.post("/api/v1/conversations/{conversation_id}/resolve")
def resolve_conversation(conversation_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    conv = db.get(Conversation, conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    dispatched = scheduler.resolve_and_dispatch_next(db, conversation_id)
    db.commit()
    return {"resolved_conversation_id": conversation_id, "dispatched_next": dispatched}


# ---------------------------------------------------------------------------
# CRM & Follow-ups
# ---------------------------------------------------------------------------
@router.get("/api/v1/crm/customers")
def list_customers(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    customers = db.query(Customer).order_by(desc(Customer.id)).limit(100).all()
    return [
        {
            "id": c.id,
            "platform": c.platform,
            "platform_user_id": c.platform_user_id,
            "display_name": c.display_name,
            "email": c.email,
            "phone": c.phone,
            "preferred_language": c.preferred_language,
            "vip_tier": c.vip_tier,
            "crm_provider": c.crm_provider,
            "crm_external_id": c.crm_external_id,
            "tags": c.tags,
        }
        for c in customers
    ]


@router.patch("/api/v1/crm/customers/{customer_id}")
async def update_customer(customer_id: int, req: CRMCustomerUpdate, db: Session = Depends(get_db)) -> dict[str, Any]:
    customer = db.get(Customer, customer_id)
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")
    for field, value in req.model_dump(exclude_none=True).items():
        setattr(customer, field, value)
    await crm_service.sync_customer(db, customer)
    db.commit()
    return {"id": customer.id, "vip_tier": customer.vip_tier, "crm_external_id": customer.crm_external_id}


@router.get("/api/v1/crm/followups")
def list_followups(due_only: bool = False, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    query = db.query(FollowUp)
    if due_only:
        query = query.filter(FollowUp.status == "pending", FollowUp.due_at <= datetime.now(timezone.utc))
    rows = query.order_by(FollowUp.due_at).all()
    return [
        {
            "id": f.id,
            "customer_id": f.customer_id,
            "conversation_id": f.conversation_id,
            "owner": f.owner,
            "status": f.status,
            "due_at": f.due_at.isoformat(),
            "summary": f.summary,
        }
        for f in rows
    ]


@router.post("/api/v1/crm/followups")
def create_followup(req: FollowUpCreate, db: Session = Depends(get_db)) -> dict[str, Any]:
    f = FollowUp(
        customer_id=req.customer_id,
        conversation_id=req.conversation_id,
        owner=req.owner,
        due_at=req.due_at or datetime.now(timezone.utc),
        summary=req.summary,
    )
    db.add(f)
    db.commit()
    return {"id": f.id, "status": f.status}


@router.get("/api/v1/crm/sync-logs")
def list_crm_sync_logs(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    logs = db.query(CRMSyncLog).order_by(desc(CRMSyncLog.id)).limit(50).all()
    return [
        {
            "id": l.id,
            "customer_id": l.customer_id,
            "crm_provider": l.crm_provider,
            "action": l.action,
            "status": l.status,
            "external_id": l.external_id,
            "error_message": l.error_message,
            "created_at": l.created_at.isoformat(),
        }
        for l in logs
    ]
