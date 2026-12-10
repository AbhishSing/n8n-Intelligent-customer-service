"""FastAPI application entrypoint, lifecycle hooks, queue worker registration, and UI mount."""

from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.adapters.webchat import register_default_adapters
from app.api.routes import router
from app.config import get_settings
from app.db.database import db_session, init_db
from app.db.models import HumanAgent, KBDocument
from app.db.schemas import UnifiedInboundMessage
from app.queue.message_queue import QueueTask, message_queue
from app.services.orchestrator import orchestrator
from app.services.rag import rag_service

logger = logging.getLogger(__name__)


def seed_initial_data() -> None:
    """Populate default human agents and baseline company KB docs on first boot."""
    with db_session() as db:
        if db.query(HumanAgent).count() == 0:
            db.add_all([
                HumanAgent(
                    name="Alice Chen",
                    email="alice@company.local",
                    skills=["sales", "technical"],
                    languages=["en", "zh"],
                    max_concurrent_chats=3,
                    status="online",
                ),
                HumanAgent(
                    name="Marco Silva",
                    email="marco@company.local",
                    skills=["billing", "general"],
                    languages=["en", "es", "fr"],
                    max_concurrent_chats=3,
                    status="online",
                ),
                HumanAgent(
                    name="Yuki Tanaka",
                    email="yuki@company.local",
                    skills=["technical", "sales"],
                    languages=["en", "ja", "ko"],
                    max_concurrent_chats=2,
                    status="online",
                ),
            ])

        if db.query(KBDocument).count() == 0:
            rag_service.ingest_text(
                db=db,
                title="Pricing & Plans Guide",
                content=(
                    "Our pricing plans include three tiers: Starter ($29/month, up to 2,000 messages), "
                    "Growth ($99/month, up to 25,000 messages with WhatsApp, Telegram, and LINE integration), "
                    "and Enterprise (custom SLA, dedicated local GPU deployment, SSO/SOC2 compliance, and CRM bi-directional sync)."
                ),
                source_type="markdown",
                language="en",
            )
            rag_service.ingest_text(
                db=db,
                title="Refund & Cancellation Policy",
                content=(
                    "Annual and monthly subscriptions can be refunded in full within 14 days of initial purchase. "
                    "To initiate a refund or plan downgrade, provide your order ID (ORD-xxxx) or request a billing specialist."
                ),
                source_type="markdown",
                language="en",
            )
            rag_service.ingest_text(
                db=db,
                title="API & Webhook Integration FAQ",
                content=(
                    "Webhooks deliver JSON events over HTTPS with HMAC-SHA256 verification. "
                    "Supported channels include WhatsApp Business Cloud API, Telegram Bot API, LINE Messaging API, and custom WebChat."
                ),
                source_type="markdown",
                language="en",
            )


async def _handle_queued_task(task: QueueTask) -> None:
    inbound = UnifiedInboundMessage(**task.payload)
    with db_session() as db:
        await orchestrator.process_unified_message(db, inbound)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))
    init_db()
    register_default_adapters()
    seed_initial_data()
    message_queue.set_handler(_handle_queued_task)
    await message_queue.start(num_workers=2)
    logger.info("%s started (%s)", settings.app_name, settings.app_env)
    yield
    await message_queue.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        description="Multi-channel intelligent customer service backend orchestrated by n8n.",
        lifespan=lifespan,
    )
    application.include_router(router)

    static_dir = Path(__file__).parent / "static"
    if static_dir.exists():
        application.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @application.get("/", include_in_schema=False)
        def serve_console():
            return FileResponse(static_dir / "index.html")

    return application


app = create_app()
