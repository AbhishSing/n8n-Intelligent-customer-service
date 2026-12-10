import base64
import os
from pathlib import Path
import tempfile
import unittest

# Configure isolated test storage BEFORE importing app modules
_TEST_DIR = tempfile.mkdtemp(prefix="cs_test_")
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DIR}/test_cs.db"
os.environ["KB_DATA_DIR"] = f"{_TEST_DIR}/kb"
os.environ["LLM_BACKEND"] = "mock"
os.environ["QUEUE_BACKEND"] = "memory"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import create_app  # noqa: E402


class TestEndToEndAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.client_cm = TestClient(cls.app)
        cls.client = cls.client_cm.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_cm.__exit__(None, None, None)

    def test_01_health_and_seeded_kb(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["status"], "ok")
        self.assertIn("whatsapp", data["platforms"])
        self.assertIn("telegram", data["platforms"])
        self.assertIn("line", data["platforms"])

        docs = self.client.get("/api/v1/kb/documents").json()
        self.assertGreaterEqual(len(docs), 3)

    def test_02_n8n_rag_ai_reply_and_multilingual(self):
        # English FAQ via WhatsApp raw payload
        wa_payload = {
            "entry": [{
                "changes": [{
                    "value": {
                        "contacts": [{"wa_id": "wa-faq-1", "profile": {"name": "Sam"}}],
                        "messages": [{"from": "wa-faq-1", "id": "m-1", "type": "text", "text": {"body": "What plans and pricing do you offer?"}}],
                    }
                }]
            }]
        }
        r = self.client.post("/api/v1/n8n/process", json={"platform": "whatsapp", "raw_payload": wa_payload})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["route_action"], "ai_reply")
        self.assertIn("Starter", body["reply_text"])
        self.assertTrue(body["results"][0]["latency"]["within_sla"])

        # Chinese inquiry via Telegram
        tg_payload = {
            "message": {
                "message_id": 77,
                "chat": {"id": 556677},
                "from": {"id": 556677, "first_name": "Wei"},
                "text": "你好，企业版价格是多少？",
            }
        }
        r_zh = self.client.post("/api/v1/n8n/process", json={"platform": "telegram", "raw_payload": tg_payload})
        self.assertEqual(r_zh.status_code, 200)
        res_zh = r_zh.json()["results"][0]
        self.assertEqual(res_zh["detected_language"], "zh")
        self.assertIn("[中文回复]", res_zh["reply_text"])

    def test_03_kb_upload_and_retrieval(self):
        content_b64 = base64.b64encode(b"<html><body><h1>SSO Guide</h1><p>Okta SAML 2.0 is supported on Enterprise.</p></body></html>").decode()
        r = self.client.post("/api/v1/kb/documents/upload", json={
            "filename": "sso_guide.html",
            "content_base64": content_b64,
            "language": "en",
        })
        self.assertEqual(r.status_code, 200)
        search = self.client.post("/api/v1/kb/search", json={"query": "Okta SAML", "top_k": 2}).json()
        self.assertTrue(any("Okta SAML 2.0" in item["content"] for item in search["results"]))

    def test_04_escalation_capacity_priority_queue_and_resolve_dispatch(self):
        # Set all seeded agents offline except 1 agent with max_concurrent_chats=1 via new test agent
        agents = self.client.get("/api/v1/agents").json()
        for a in agents:
            self.client.patch(f"/api/v1/agents/{a['id']}/status", json={"status": "offline"})

        new_agent = self.client.post("/api/v1/agents", json={
            "name": "Solo Specialist",
            "email": "solo@company.local",
            "skills": ["billing", "sales", "technical"],
            "languages": ["en"],
            "max_concurrent_chats": 1,
            "status": "online",
        }).json()
        self.assertIn("id", new_agent)

        def send_urgent(user_id: str, text: str):
            return self.client.post("/api/v1/n8n/process", json={
                "platform": "webchat",
                "unified_message": {
                    "platform": "webchat",
                    "platform_user_id": user_id,
                    "display_name": user_id,
                    "text": text,
                },
            }).json()["results"][0]

        # 1st high-intent customer takes the only slot
        first = send_urgent("vip-1", "Urgent! Enterprise contract escalation, connect me to human manager ASAP! Outage! Refund!")
        self.assertEqual(first["route_action"], "assign_human")

        # 2nd and 3rd overflow into priority queue; 3rd has higher intent score than 2nd
        second = send_urgent("std-2", "Please escalate to a human agent for a refund on my order.")
        self.assertEqual(second["route_action"], "queue_human")

        third = send_urgent("crit-3", "URGENT OUTAGE! Unacceptable! Escalate to human manager immediately, enterprise contract refund broken!")
        self.assertEqual(third["route_action"], "queue_human")

        queue = self.client.get("/api/v1/scheduler/queue").json()
        self.assertGreaterEqual(len(queue), 2)
        # Highest priority score must be at position #1
        self.assertEqual(queue[0]["conversation_id"], third["conversation_id"])
        self.assertGreaterEqual(queue[0]["priority_score"], queue[1]["priority_score"])

        # Resolve 1st conversation -> scheduler must automatically dispatch crit-3!
        resolved = self.client.post(f"/api/v1/conversations/{first['conversation_id']}/resolve").json()
        self.assertIsNotNone(resolved["dispatched_next"])
        self.assertEqual(resolved["dispatched_next"]["action"], "assigned")

        # Verify CRM records & Prometheus metrics
        customers = self.client.get("/api/v1/crm/customers").json()
        self.assertGreaterEqual(len(customers), 3)
        sync_logs = self.client.get("/api/v1/crm/sync-logs").json()
        self.assertGreaterEqual(len(sync_logs), 3)
        metrics_txt = self.client.get("/metrics").text
        self.assertIn("cs_messages_total", metrics_txt)


if __name__ == "__main__":
    unittest.main()
