"""WhatsApp Business Cloud API adapter."""

from datetime import datetime, timezone
import hashlib
import hmac
from typing import Any, Mapping

import httpx

from app.adapters.base import PlatformAdapter
from app.config import get_settings
from app.db.schemas import AttachmentSchema, UnifiedInboundMessage, UnifiedOutboundMessage


class WhatsAppAdapter(PlatformAdapter):
    platform_name = "whatsapp"

    def verify_signature(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        secret = get_settings().whatsapp_app_secret
        if not secret:
            return True
        sig_header = headers.get("x-hub-signature-256") or headers.get("X-Hub-Signature-256") or ""
        if not sig_header.startswith("sha256="):
            return False
        expected = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig_header, expected)

    def parse_inbound(self, payload: dict[str, Any]) -> list[UnifiedInboundMessage]:
        messages: list[UnifiedInboundMessage] = []
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                contacts = {c.get("wa_id"): c.get("profile", {}).get("name") for c in value.get("contacts", [])}
                for msg in value.get("messages", []):
                    sender_id = msg.get("from", "unknown")
                    msg_type = msg.get("type", "text")
                    text = ""
                    attachments: list[AttachmentSchema] = []

                    if msg_type == "text":
                        text = msg.get("text", {}).get("body", "")
                    elif msg_type == "image":
                        img = msg.get("image", {})
                        text = img.get("caption", "[Image received]")
                        attachments.append(AttachmentSchema(
                            type="image",
                            url=img.get("url") or f"whatsapp-media://{img.get('id', '')}",
                            mime_type=img.get("mime_type"),
                            caption=img.get("caption"),
                        ))
                    elif msg_type == "document":
                        doc = msg.get("document", {})
                        text = doc.get("caption") or f"[Document: {doc.get('filename', 'file')}]"
                        attachments.append(AttachmentSchema(
                            type="file",
                            url=doc.get("url") or f"whatsapp-media://{doc.get('id', '')}",
                            mime_type=doc.get("mime_type"),
                            filename=doc.get("filename"),
                            caption=doc.get("caption"),
                        ))
                    elif msg_type == "audio":
                        aud = msg.get("audio", {})
                        text = "[Audio message received]"
                        attachments.append(AttachmentSchema(
                            type="audio",
                            url=aud.get("url") or f"whatsapp-media://{aud.get('id', '')}",
                            mime_type=aud.get("mime_type"),
                        ))

                    ts_raw = msg.get("timestamp")
                    ts = datetime.fromtimestamp(int(ts_raw), tz=timezone.utc) if ts_raw and str(ts_raw).isdigit() else None

                    messages.append(UnifiedInboundMessage(
                        platform=self.platform_name,
                        platform_user_id=sender_id,
                        display_name=contacts.get(sender_id),
                        phone=sender_id,
                        external_message_id=msg.get("id"),
                        message_type="file" if msg_type == "document" else msg_type,
                        text=text,
                        attachments=attachments,
                        timestamp=ts,
                        raw_payload=msg,
                    ))
        return messages

    def format_outbound(self, message: UnifiedOutboundMessage) -> dict[str, Any]:
        if message.attachments:
            att = message.attachments[0]
            media_type = "document" if att.type == "file" else att.type
            return {
                "messaging_product": "whatsapp",
                "to": message.platform_user_id,
                "type": media_type,
                media_type: {"link": att.url, "caption": message.text},
            }
        return {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": message.platform_user_id,
            "type": "text",
            "text": {"preview_url": False, "body": message.text},
        }

    async def send_message(self, message: UnifiedOutboundMessage) -> dict[str, Any]:
        settings = get_settings()
        body = self.format_outbound(message)
        if not settings.whatsapp_access_token or not settings.whatsapp_phone_number_id:
            return {"status": "dry_run", "platform": self.platform_name, "payload": body}
        url = f"https://graph.facebook.com/v20.0/{settings.whatsapp_phone_number_id}/messages"
        headers = {"Authorization": f"Bearer {settings.whatsapp_access_token}"}
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            return resp.json()
