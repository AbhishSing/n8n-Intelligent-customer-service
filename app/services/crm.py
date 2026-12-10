"""CRM integration layer supporting HubSpot, Salesforce, Generic Webhook, and Local Mock CRM."""

from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Optional
import uuid

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import CRMSyncLog, Customer, FollowUp

logger = logging.getLogger(__name__)


class CRMConnector(ABC):
    provider_name: str

    @abstractmethod
    async def upsert_contact(self, customer: Customer) -> str:
        """Create or update contact in external CRM and return external_id."""

    @abstractmethod
    async def log_interaction(self, external_id: str, summary: str, metadata: dict[str, Any]) -> bool:
        """Log conversation note/ticket/engagement in external CRM."""


class MockCRMConnector(CRMConnector):
    provider_name = "mock"

    async def upsert_contact(self, customer: Customer) -> str:
        return customer.crm_external_id or f"crm-{customer.platform}-{customer.id}"

    async def log_interaction(self, external_id: str, summary: str, metadata: dict[str, Any]) -> bool:
        return True


class HubSpotCRMConnector(CRMConnector):
    provider_name = "hubspot"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.base_url = "https://api.hubapi.com"

    async def upsert_contact(self, customer: Customer) -> str:
        if not self.api_key:
            return customer.crm_external_id or f"hs-sim-{uuid.uuid4().hex[:8]}"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        payload = {
            "properties": {
                "firstname": customer.display_name or customer.platform_user_id,
                "email": customer.email or f"{customer.platform_user_id}@{customer.platform}.chat",
                "phone": customer.phone or "",
                "hs_lead_status": "OPEN",
            }
        }
        async with httpx.AsyncClient(timeout=3.0) as client:
            if customer.crm_external_id:
                resp = await client.patch(
                    f"{self.base_url}/crm/v3/objects/contacts/{customer.crm_external_id}",
                    headers=headers,
                    json=payload,
                )
            else:
                resp = await client.post(
                    f"{self.base_url}/crm/v3/objects/contacts",
                    headers=headers,
                    json=payload,
                )
            resp.raise_for_status()
            return resp.json().get("id", customer.crm_external_id or "")

    async def log_interaction(self, external_id: str, summary: str, metadata: dict[str, Any]) -> bool:
        if not self.api_key:
            return True
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        payload = {
            "properties": {
                "hs_note_body": f"[{metadata.get('platform', 'chat')}] {summary}",
                "hs_timestamp": datetime.now(timezone.utc).isoformat(),
            }
        }
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(f"{self.base_url}/crm/v3/objects/notes", headers=headers, json=payload)
            resp.raise_for_status()
        return True


class SalesforceCRMConnector(CRMConnector):
    provider_name = "salesforce"

    def __init__(self, access_token: str, instance_url: str = "") -> None:
        self.access_token = access_token
        self.instance_url = instance_url.rstrip("/")

    async def upsert_contact(self, customer: Customer) -> str:
        if not self.access_token or not self.instance_url:
            return customer.crm_external_id or f"sf-sim-{uuid.uuid4().hex[:8]}"
        headers = {"Authorization": f"Bearer {self.access_token}", "Content-Type": "application/json"}
        payload = {
            "LastName": customer.display_name or customer.platform_user_id,
            "Email": customer.email,
            "Phone": customer.phone,
            "LeadSource": customer.platform,
        }
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(
                f"{self.instance_url}/services/data/v59.0/sobjects/Contact/",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            return resp.json().get("id", customer.crm_external_id or "")

    async def log_interaction(self, external_id: str, summary: str, metadata: dict[str, Any]) -> bool:
        if not self.access_token or not self.instance_url:
            return True
        headers = {"Authorization": f"Bearer {self.access_token}", "Content-Type": "application/json"}
        payload = {
            "WhoId": external_id,
            "Subject": f"Customer Service Inquiry ({metadata.get('platform', 'chat')})",
            "Description": summary,
            "Status": "Completed",
        }
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(
                f"{self.instance_url}/services/data/v59.0/sobjects/Task/",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
        return True


class WebhookCRMConnector(CRMConnector):
    provider_name = "webhook"

    def __init__(self, webhook_url: str, api_key: str = "") -> None:
        self.webhook_url = webhook_url
        self.api_key = api_key

    async def upsert_contact(self, customer: Customer) -> str:
        ext_id = customer.crm_external_id or f"wh-{customer.platform}-{customer.id}"
        if not self.webhook_url:
            return ext_id
        headers = {"X-CRM-API-Key": self.api_key} if self.api_key else {}
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(
                self.webhook_url,
                headers=headers,
                json={
                    "event": "contact.upsert",
                    "customer_id": customer.id,
                    "external_id": ext_id,
                    "platform": customer.platform,
                    "display_name": customer.display_name,
                    "email": customer.email,
                    "phone": customer.phone,
                },
            )
            resp.raise_for_status()
        return ext_id

    async def log_interaction(self, external_id: str, summary: str, metadata: dict[str, Any]) -> bool:
        if not self.webhook_url:
            return True
        headers = {"X-CRM-API-Key": self.api_key} if self.api_key else {}
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(
                self.webhook_url,
                headers=headers,
                json={"event": "interaction.log", "external_id": external_id, "summary": summary, "metadata": metadata},
            )
            resp.raise_for_status()
        return True


class CRMService:
    """Manages local customer profiles, follow-ups, and external CRM synchronization with audit logging."""

    def __init__(self) -> None:
        settings = get_settings()
        provider = settings.crm_provider.lower()
        if provider == "hubspot":
            self.connector: CRMConnector = HubSpotCRMConnector(settings.crm_api_key)
        elif provider == "salesforce":
            self.connector = SalesforceCRMConnector(settings.crm_api_key, settings.crm_webhook_url)
        elif provider == "webhook":
            self.connector = WebhookCRMConnector(settings.crm_webhook_url, settings.crm_api_key)
        else:
            self.connector = MockCRMConnector()

    async def sync_customer(self, db: Session, customer: Customer) -> Optional[str]:
        payload = {
            "platform": customer.platform,
            "platform_user_id": customer.platform_user_id,
            "display_name": customer.display_name,
            "preferred_language": customer.preferred_language,
            "vip_tier": customer.vip_tier,
        }
        try:
            external_id = await self.connector.upsert_contact(customer)
            customer.crm_provider = self.connector.provider_name
            customer.crm_external_id = external_id
            db.add(CRMSyncLog(
                customer_id=customer.id,
                crm_provider=self.connector.provider_name,
                action="upsert_contact",
                status="success",
                external_id=external_id,
                payload=payload,
            ))
            db.flush()
            return external_id
        except Exception as exc:
            logger.warning("CRM sync failed for customer %s: %s", customer.id, exc)
            db.add(CRMSyncLog(
                customer_id=customer.id,
                crm_provider=self.connector.provider_name,
                action="upsert_contact",
                status="queued_retry",
                payload=payload,
                error_message=str(exc),
            ))
            db.flush()
            return None

    async def sync_interaction(
        self, db: Session, customer: Customer, summary: str, metadata: dict[str, Any]
    ) -> None:
        ext_id = customer.crm_external_id or await self.sync_customer(db, customer) or f"local-{customer.id}"
        try:
            await self.connector.log_interaction(ext_id, summary, metadata)
            db.add(CRMSyncLog(
                customer_id=customer.id,
                crm_provider=self.connector.provider_name,
                action="log_interaction",
                status="success",
                external_id=ext_id,
                payload={"summary": summary[:300], **metadata},
            ))
        except Exception as exc:
            db.add(CRMSyncLog(
                customer_id=customer.id,
                crm_provider=self.connector.provider_name,
                action="log_interaction",
                status="queued_retry",
                external_id=ext_id,
                payload={"summary": summary[:300], **metadata},
                error_message=str(exc),
            ))

    def ensure_followup_on_escalation(
        self, db: Session, customer: Customer, conversation_id: int, intent_score: float, summary: str
    ) -> FollowUp:
        followup = FollowUp(
            customer_id=customer.id,
            conversation_id=conversation_id,
            owner="human-triage",
            status="pending",
            due_at=datetime.now(timezone.utc) + timedelta(hours=2 if intent_score >= 85 else 6),
            summary=summary,
        )
        db.add(followup)
        db.flush()
        return followup


crm_service = CRMService()
