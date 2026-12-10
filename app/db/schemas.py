"""Pydantic schemas for request/response validation."""

from datetime import datetime
from typing import Any, Optional
from pydantic import BaseModel, Field


class AttachmentSchema(BaseModel):
    type: str = "file"  # image | file | audio | video
    url: Optional[str] = None
    mime_type: Optional[str] = None
    filename: Optional[str] = None
    caption: Optional[str] = None


class UnifiedInboundMessage(BaseModel):
    platform: str
    platform_user_id: str
    display_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    external_message_id: Optional[str] = None
    message_type: str = "text"
    text: str = ""
    attachments: list[AttachmentSchema] = Field(default_factory=list)
    timestamp: Optional[datetime] = None
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class UnifiedOutboundMessage(BaseModel):
    platform: str
    platform_user_id: str
    text: str
    reply_token: Optional[str] = None
    attachments: list[AttachmentSchema] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class IntentBreakdown(BaseModel):
    total_score: float
    keyword_score: float
    sentiment_score: float
    depth_score: float
    urgency_score: float
    intent_label: str
    threshold: float
    threshold_exceeded: bool
    rationale: str


class LatencyBreakdown(BaseModel):
    translation_in_ms: float = 0.0
    intent_ms: float = 0.0
    rag_ms: float = 0.0
    translation_out_ms: float = 0.0
    crm_ms: float = 0.0
    total_ms: float = 0.0
    within_sla: bool = True


class ProcessMessageResponse(BaseModel):
    conversation_id: int
    customer_id: int
    platform: str
    detected_language: str
    translated_query: str
    route_action: str  # ai_reply | assign_human | queue_human | human_active
    reply_text: str
    reply_language: str
    rag_sources: list[dict[str, Any]] = Field(default_factory=list)
    intent: IntentBreakdown
    assignment: Optional[dict[str, Any]] = None
    outbound_payload: dict[str, Any] = Field(default_factory=dict)
    latency: LatencyBreakdown


class N8NProcessRequest(BaseModel):
    """Flexible input accepted from n8n HTTP Request node (either raw platform payload or normalized unified message)."""
    platform: str
    raw_payload: Optional[dict[str, Any]] = None
    unified_message: Optional[UnifiedInboundMessage] = None
    enqueue: bool = False


class KBTextIngestRequest(BaseModel):
    title: str
    content: str
    source_type: str = "text"
    language: str = "en"
    metadata: dict[str, Any] = Field(default_factory=dict)


class KBUrlIngestRequest(BaseModel):
    title: Optional[str] = None
    url: str
    language: str = "en"


class KBSearchRequest(BaseModel):
    query: str
    top_k: int = 4
    language: Optional[str] = None


class HumanAgentCreate(BaseModel):
    name: str
    email: str
    skills: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=lambda: ["en"])
    max_concurrent_chats: int = 3
    status: str = "online"


class HumanAgentStatusUpdate(BaseModel):
    status: str  # online | busy | offline


class FollowUpCreate(BaseModel):
    customer_id: int
    conversation_id: Optional[int] = None
    owner: str = "support-team"
    due_at: Optional[datetime] = None
    summary: str


class CRMCustomerUpdate(BaseModel):
    display_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    vip_tier: Optional[str] = None
    tags: Optional[list[str]] = None
