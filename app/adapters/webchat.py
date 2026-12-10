"""Reserved extension adapter for WebChat / custom social platforms."""

from typing import Any, Mapping

from app.adapters.base import PlatformAdapter, adapter_registry
from app.adapters.line import LineAdapter
from app.adapters.telegram import TelegramAdapter
from app.adapters.whatsapp import WhatsAppAdapter
from app.db.schemas import AttachmentSchema, UnifiedInboundMessage, UnifiedOutboundMessage


class WebChatAdapter(PlatformAdapter):
    """Reference extension adapter showing how additional channels plug into the registry."""

    platform_name = "webchat"

    def verify_signature(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        return True

    def parse_inbound(self, payload: dict[str, Any]) -> list[UnifiedInboundMessage]:
        attachments = [AttachmentSchema(**a) for a in payload.get("attachments", [])]
        return [UnifiedInboundMessage(
            platform=self.platform_name,
            platform_user_id=str(payload.get("user_id", "web-guest")),
            display_name=payload.get("display_name"),
            email=payload.get("email"),
            external_message_id=payload.get("message_id"),
            message_type=payload.get("message_type", "text"),
            text=payload.get("text", ""),
            attachments=attachments,
            raw_payload=payload,
        )]

    def format_outbound(self, message: UnifiedOutboundMessage) -> dict[str, Any]:
        return {
            "platform": self.platform_name,
            "recipient": message.platform_user_id,
            "text": message.text,
            "attachments": [a.model_dump() for a in message.attachments],
        }

    async def send_message(self, message: UnifiedOutboundMessage) -> dict[str, Any]:
        return {"status": "ready", "payload": self.format_outbound(message)}


def register_default_adapters() -> None:
    adapter_registry.register(WhatsAppAdapter())
    adapter_registry.register(TelegramAdapter())
    adapter_registry.register(LineAdapter())
    adapter_registry.register(WebChatAdapter())
