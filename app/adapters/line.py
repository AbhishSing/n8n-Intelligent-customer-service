"""LINE Messaging API adapter."""

import base64
from datetime import datetime, timezone
import hashlib
import hmac
from typing import Any, Mapping

import httpx

from app.adapters.base import PlatformAdapter
from app.config import get_settings
from app.db.schemas import AttachmentSchema, UnifiedInboundMessage, UnifiedOutboundMessage


class LineAdapter(PlatformAdapter):
    platform_name = "line"

    def verify_signature(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        secret = get_settings().line_channel_secret
        sig = headers.get("x-line-signature") or headers.get("X-Line-Signature") or ""
        if not sig:
            return get_settings().app_env == "development"
        digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).digest()
        expected = base64.b64encode(digest).decode("utf-8")
        return hmac.compare_digest(sig, expected)

    def parse_inbound(self, payload: dict[str, Any]) -> list[UnifiedInboundMessage]:
        messages: list[UnifiedInboundMessage] = []
        for event in payload.get("events", []):
            if event.get("type") != "message":
                continue
            source = event.get("source", {})
            user_id = source.get("userId") or source.get("groupId") or "unknown"
            msg = event.get("message", {})
            msg_type = msg.get("type", "text")
            text = ""
            attachments: list[AttachmentSchema] = []

            if msg_type == "text":
                text = msg.get("text", "")
            elif msg_type == "image":
                text = "[LINE Image received]"
                attachments.append(AttachmentSchema(type="image", url=f"line-content://{msg.get('id', '')}"))
            elif msg_type == "file":
                fname = msg.get("fileName", "file")
                text = f"[LINE File: {fname}]"
                attachments.append(AttachmentSchema(
                    type="file",
                    url=f"line-content://{msg.get('id', '')}",
                    filename=fname,
                ))
            elif msg_type == "audio":
                text = "[LINE Audio received]"
                attachments.append(AttachmentSchema(type="audio", url=f"line-content://{msg.get('id', '')}"))

            ts_ms = event.get("timestamp")
            ts = datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=timezone.utc) if ts_ms else None

            raw_with_token = {**event, "replyToken": event.get("replyToken")}
            messages.append(UnifiedInboundMessage(
                platform=self.platform_name,
                platform_user_id=user_id,
                external_message_id=msg.get("id"),
                message_type=msg_type,
                text=text,
                attachments=attachments,
                timestamp=ts,
                raw_payload=raw_with_token,
            ))
        return messages

    def format_outbound(self, message: UnifiedOutboundMessage) -> dict[str, Any]:
        msgs: list[dict[str, Any]] = [{"type": "text", "text": message.text}]
        if message.reply_token:
            return {"replyToken": message.reply_token, "messages": msgs}
        return {"to": message.platform_user_id, "messages": msgs}

    async def send_message(self, message: UnifiedOutboundMessage) -> dict[str, Any]:
        settings = get_settings()
        body = self.format_outbound(message)
        if not settings.line_channel_access_token:
            return {"status": "dry_run", "platform": self.platform_name, "payload": body}
        endpoint = "reply" if message.reply_token else "push"
        url = f"https://api.line.me/v2/bot/message/{endpoint}"
        headers = {"Authorization": f"Bearer {settings.line_channel_access_token}"}
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            return {"status": "sent", "endpoint": endpoint}
