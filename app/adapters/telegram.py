"""Telegram Bot API adapter."""

from datetime import datetime, timezone
import hmac
from typing import Any, Mapping

import httpx

from app.adapters.base import PlatformAdapter
from app.config import get_settings
from app.db.schemas import AttachmentSchema, UnifiedInboundMessage, UnifiedOutboundMessage


class TelegramAdapter(PlatformAdapter):
    platform_name = "telegram"

    def verify_signature(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        expected = get_settings().telegram_webhook_secret
        if not expected:
            return True
        token = headers.get("x-telegram-bot-api-secret-token") or headers.get("X-Telegram-Bot-Api-Secret-Token") or ""
        if not token:
            # Allow unsigned calls in dev mode unless header was supplied
            return get_settings().app_env == "development"
        return hmac.compare_digest(token, expected)

    def parse_inbound(self, payload: dict[str, Any]) -> list[UnifiedInboundMessage]:
        msg = payload.get("message") or payload.get("edited_message") or {}
        if not msg:
            return []
        sender = msg.get("from", {})
        chat = msg.get("chat", {})
        user_id = str(chat.get("id") or sender.get("id") or "unknown")
        first = sender.get("first_name", "")
        last = sender.get("last_name", "")
        display_name = " ".join(p for p in [first, last] if p).strip() or sender.get("username")

        text = msg.get("text") or msg.get("caption") or ""
        msg_type = "text"
        attachments: list[AttachmentSchema] = []

        if "photo" in msg and msg["photo"]:
            msg_type = "image"
            largest = msg["photo"][-1]
            attachments.append(AttachmentSchema(
                type="image",
                url=f"telegram-file://{largest.get('file_id', '')}",
                caption=msg.get("caption"),
            ))
            if not text:
                text = "[Photo received]"
        elif "document" in msg:
            msg_type = "file"
            doc = msg["document"]
            attachments.append(AttachmentSchema(
                type="file",
                url=f"telegram-file://{doc.get('file_id', '')}",
                mime_type=doc.get("mime_type"),
                filename=doc.get("file_name"),
                caption=msg.get("caption"),
            ))
            if not text:
                text = f"[File: {doc.get('file_name', 'document')}]"
        elif "voice" in msg:
            msg_type = "audio"
            attachments.append(AttachmentSchema(
                type="audio",
                url=f"telegram-file://{msg['voice'].get('file_id', '')}",
                mime_type=msg["voice"].get("mime_type"),
            ))
            if not text:
                text = "[Voice message received]"

        ts_raw = msg.get("date")
        ts = datetime.fromtimestamp(int(ts_raw), tz=timezone.utc) if ts_raw else None

        return [UnifiedInboundMessage(
            platform=self.platform_name,
            platform_user_id=user_id,
            display_name=display_name,
            external_message_id=str(msg.get("message_id")) if msg.get("message_id") is not None else None,
            message_type=msg_type,
            text=text,
            attachments=attachments,
            timestamp=ts,
            raw_payload=payload,
        )]

    def format_outbound(self, message: UnifiedOutboundMessage) -> dict[str, Any]:
        return {
            "chat_id": message.platform_user_id,
            "text": message.text,
            "parse_mode": "Markdown",
        }

    async def send_message(self, message: UnifiedOutboundMessage) -> dict[str, Any]:
        settings = get_settings()
        body = self.format_outbound(message)
        if not settings.telegram_bot_token:
            return {"status": "dry_run", "platform": self.platform_name, "payload": body}
        url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url, json=body)
            resp.raise_for_status()
            return resp.json()
