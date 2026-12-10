"""Unified message format conversion layer and extensible platform adapter registry."""

from abc import ABC, abstractmethod
from typing import Any, Mapping

from app.db.schemas import UnifiedInboundMessage, UnifiedOutboundMessage


class PlatformAdapter(ABC):
    """Base contract for every social messaging platform integration."""

    platform_name: str

    @abstractmethod
    def verify_signature(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        """Verify webhook authenticity (HMAC / token)."""

    @abstractmethod
    def parse_inbound(self, payload: dict[str, Any]) -> list[UnifiedInboundMessage]:
        """Convert raw platform webhook payload into unified inbound messages."""

    @abstractmethod
    def format_outbound(self, message: UnifiedOutboundMessage) -> dict[str, Any]:
        """Convert unified outbound message into platform-specific API payload."""

    @abstractmethod
    async def send_message(self, message: UnifiedOutboundMessage) -> dict[str, Any]:
        """Dispatch outbound message to platform API (or return formatted payload in dry-run)."""


class AdapterRegistry:
    """Registry allowing new social platforms to plug in without modifying core routing."""

    def __init__(self) -> None:
        self._adapters: dict[str, PlatformAdapter] = {}

    def register(self, adapter: PlatformAdapter) -> None:
        self._adapters[adapter.platform_name.lower()] = adapter

    def get(self, platform: str) -> PlatformAdapter:
        key = platform.lower()
        if key not in self._adapters:
            raise KeyError(f"Unsupported platform '{platform}'. Registered: {list(self._adapters.keys())}")
        return self._adapters[key]

    def list_platforms(self) -> list[str]:
        return sorted(self._adapters.keys())


adapter_registry = AdapterRegistry()
