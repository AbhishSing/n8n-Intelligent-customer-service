"""Application configuration via Pydantic Settings."""

from functools import lru_cache
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "N8N Intelligent Customer Service"
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"

    # Database
    database_url: str = "sqlite:///./data/customer_service.db"

    # Queue & concurrency
    queue_backend: str = "memory"  # memory | redis
    redis_url: str = "redis://localhost:6379/0"
    queue_max_retries: int = 3
    max_concurrent_inference: int = 8

    # Local LLM
    llm_backend: str = "mock"  # ollama | vllm | mock
    llm_base_url: str = "http://localhost:11434"
    llm_model: str = "qwen2.5:7b-instruct"
    llm_timeout_seconds: float = 4.0
    sla_target_seconds: float = 5.0

    # RAG & Vector DB
    vector_store_backend: str = "local_faiss"  # local_faiss | qdrant | chroma
    qdrant_url: str = "http://localhost:6333"
    qdrant_collection: str = "company_knowledge"
    embedding_model: str = "BAAI/bge-m3"
    kb_data_dir: str = "./data/kb"

    # Translation
    translation_backend: str = "rule_plus_llm"
    default_kb_language: str = "en"

    # Intent scoring
    intent_escalation_threshold: float = Field(default=70.0, ge=0.0, le=100.0)

    # Social Platforms
    whatsapp_verify_token: str = "dev-whatsapp-verify-token"
    whatsapp_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_app_secret: str = ""

    telegram_bot_token: str = ""
    telegram_webhook_secret: str = "dev-telegram-secret"

    line_channel_secret: str = "dev-line-channel-secret"
    line_channel_access_token: str = ""

    # CRM
    crm_provider: str = "mock"  # mock | hubspot | salesforce | webhook
    crm_api_key: str = ""
    crm_webhook_url: str = ""

    # n8n
    n8n_api_key: str = "dev-n8n-internal-key"
    n8n_handoff_webhook_url: str = ""

    def ensure_dirs(self) -> None:
        if self.database_url.startswith("sqlite:///"):
            db_path = Path(self.database_url.removeprefix("sqlite:///"))
            db_path.parent.mkdir(parents=True, exist_ok=True)
        Path(self.kb_data_dir).mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
