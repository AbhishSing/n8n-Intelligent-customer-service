import base64
import hashlib
import hmac
import json
import unittest

from app.adapters.base import AdapterRegistry, PlatformAdapter
from app.adapters.line import LineAdapter
from app.adapters.telegram import TelegramAdapter
from app.adapters.webchat import WebChatAdapter
from app.adapters.whatsapp import WhatsAppAdapter
from app.config import get_settings
from app.db.schemas import UnifiedOutboundMessage


class TestAdapters(unittest.TestCase):
    def test_whatsapp_text_and_document_parse_and_outbound(self):
        adapter = WhatsAppAdapter()
        payload = {
            "entry": [{
                "changes": [{
                    "value": {
                        "contacts": [{"wa_id": "15551234567", "profile": {"name": "Elena"}}],
                        "messages": [
                            {"from": "15551234567", "id": "wamid.1", "timestamp": "1700000000", "type": "text", "text": {"body": "Hello pricing"}},
                            {"from": "15551234567", "id": "wamid.2", "timestamp": "1700000001", "type": "document", "document": {"id": "media99", "filename": "invoice.pdf", "mime_type": "application/pdf"}},
                        ],
                    }
                }]
            }]
        }
        msgs = adapter.parse_inbound(payload)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0].platform, "whatsapp")
        self.assertEqual(msgs[0].display_name, "Elena")
        self.assertEqual(msgs[0].text, "Hello pricing")
        self.assertEqual(msgs[1].message_type, "file")
        self.assertEqual(msgs[1].attachments[0].filename, "invoice.pdf")

        outbound = adapter.format_outbound(UnifiedOutboundMessage(platform="whatsapp", platform_user_id="15551234567", text="Hi!"))
        self.assertEqual(outbound["messaging_product"], "whatsapp")
        self.assertEqual(outbound["text"]["body"], "Hi!")

    def test_telegram_photo_and_text_parse(self):
        adapter = TelegramAdapter()
        payload = {
            "message": {
                "message_id": 42,
                "date": 1700000000,
                "chat": {"id": 98765},
                "from": {"id": 98765, "first_name": "Kenji", "last_name": "Sato"},
                "photo": [{"file_id": "small"}, {"file_id": "large"}],
                "caption": "Order screenshot",
            }
        }
        msgs = adapter.parse_inbound(payload)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0].platform_user_id, "98765")
        self.assertEqual(msgs[0].display_name, "Kenji Sato")
        self.assertEqual(msgs[0].message_type, "image")
        self.assertEqual(msgs[0].attachments[0].url, "telegram-file://large")

    def test_line_hmac_signature_and_reply_token(self):
        adapter = LineAdapter()
        body = json.dumps({
            "events": [{
                "type": "message",
                "replyToken": "tok-abc",
                "timestamp": 1700000000000,
                "source": {"userId": "U12345"},
                "message": {"id": "m1", "type": "text", "text": "Need help"},
            }]
        }).encode("utf-8")
        secret = get_settings().line_channel_secret.encode("utf-8")
        sig = base64.b64encode(hmac.new(secret, body, hashlib.sha256).digest()).decode("utf-8")
        self.assertTrue(adapter.verify_signature({"X-Line-Signature": sig}, body))
        self.assertFalse(adapter.verify_signature({"X-Line-Signature": "invalid"}, body))

        msgs = adapter.parse_inbound(json.loads(body))
        self.assertEqual(msgs[0].raw_payload.get("replyToken"), "tok-abc")
        out = adapter.format_outbound(UnifiedOutboundMessage(platform="line", platform_user_id="U12345", text="Sure", reply_token="tok-abc"))
        self.assertEqual(out["replyToken"], "tok-abc")

    def test_extensible_registry(self):
        class CustomWeChatAdapter(PlatformAdapter):
            platform_name = "wechat"
            def verify_signature(self, headers, raw_body): return True
            def parse_inbound(self, payload): return []
            def format_outbound(self, message): return {"text": message.text}
            async def send_message(self, message): return {"ok": True}

        reg = AdapterRegistry()
        reg.register(WebChatAdapter())
        reg.register(CustomWeChatAdapter())
        self.assertEqual(reg.list_platforms(), ["webchat", "wechat"])


if __name__ == "__main__":
    unittest.main()
