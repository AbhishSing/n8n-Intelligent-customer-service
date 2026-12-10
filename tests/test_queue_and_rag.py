import asyncio
import io
import unittest
import zipfile

from app.queue.message_queue import AsyncMessageQueue
from app.services.intent_scorer import IntentScorer
from app.services.rag import extract_text_from_bytes
from app.services.translation import TranslationService


class TestQueueIntentTranslationAndDocs(unittest.TestCase):
    def test_queue_retry_and_dlq(self):
        async def run():
            q = AsyncMessageQueue()
            q.max_retries = 2
            attempts_seen = []

            async def failing_handler(task):
                attempts_seen.append(task.attempts)
                raise RuntimeError("transient downstream error")

            q.set_handler(failing_handler)
            await q.enqueue("whatsapp", {"text": "test"})
            await q.drain_once()
            await q.drain_once()
            stats = q.stats()
            self.assertEqual(stats["failed_dlq"], 1)
            self.assertEqual(len(attempts_seen), 2)

        asyncio.run(run())

    def test_multilingual_detection_and_translation(self):
        ts = TranslationService()
        self.assertEqual(ts.detect_language("你好，请问价格是多少？"), "zh")
        self.assertEqual(ts.detect_language("こんにちは、価格を教えてください"), "ja")
        self.assertEqual(ts.detect_language("Hola, necesito ayuda urgente"), "es")
        self.assertEqual(ts.detect_language("What is your pricing?"), "en")

        translated = asyncio.run(ts.translate("你好，需要人工客服报价", "zh", "en"))
        self.assertIn("human agent", translated)
        self.assertIn("quote", translated)

    def test_intent_scoring_dimensions_and_threshold(self):
        scorer = IntentScorer()
        low = scorer.score("What are your opening hours?", turn_count=1, vip_tier="standard")
        self.assertFalse(low.threshold_exceeded)
        self.assertLess(low.total_score, 70.0)

        high = scorer.score(
            "Urgent! Our enterprise API webhook is broken, need refund and escalate to human manager ASAP! ORD-9912",
            raw_text="URGENT! API broken!",
            turn_count=4,
            vip_tier="enterprise",
        )
        self.assertTrue(high.threshold_exceeded)
        self.assertGreaterEqual(high.total_score, 70.0)
        self.assertEqual(high.intent_label, "human_escalation_request")

    def test_extract_docx_and_html(self):
        # Build minimal valid DOCX zip in memory
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>Enterprise SLA is 99.99% uptime.</w:t></w:r></w:p></w:body></w:document>",
            )
        text, stype = extract_text_from_bytes("sla.docx", buf.getvalue())
        self.assertEqual(stype, "docx")
        self.assertIn("99.99% uptime", text)

        html_bytes = b"<html><body><h1>Support Hours</h1><p>24/7 coverage</p><script>ignore()</script></body></html>"
        htext, htype = extract_text_from_bytes("faq.html", html_bytes)
        self.assertEqual(htype, "html")
        self.assertIn("24/7 coverage", htext)
        self.assertNotIn("ignore()", htext)


if __name__ == "__main__":
    unittest.main()
