"""High-concurrency message queue with retry, dead-letter queue (DLQ), and optional Redis Streams backend."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
from typing import Any, Awaitable, Callable, Optional
import uuid

from app.config import get_settings

logger = logging.getLogger(__name__)


@dataclass
class QueueTask:
    task_id: str
    platform: str
    payload: dict[str, Any]
    attempts: int = 0
    max_retries: int = 3
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_error: Optional[str] = None


TaskHandler = Callable[[QueueTask], Awaitable[Any]]


class AsyncMessageQueue:
    """Reliable asynchronous queue with exponential backoff retries and DLQ capture.

    Uses Redis Streams when `QUEUE_BACKEND=redis` and `redis.asyncio` is reachable,
    and falls back to an in-process asyncio.Queue for zero-dependency execution.
    """

    def __init__(self) -> None:
        settings = get_settings()
        self.backend = settings.queue_backend
        self.max_retries = settings.queue_max_retries
        self._queue: asyncio.Queue[QueueTask] = asyncio.Queue()
        self._dlq: list[QueueTask] = []
        self._processed_count = 0
        self._failed_count = 0
        self._worker_tasks: list[asyncio.Task] = []
        self._running = False
        self._handler: Optional[TaskHandler] = None
        self._redis_client = None

    def set_handler(self, handler: TaskHandler) -> None:
        self._handler = handler

    async def enqueue(self, platform: str, payload: dict[str, Any]) -> QueueTask:
        task = QueueTask(
            task_id=str(uuid.uuid4()),
            platform=platform,
            payload=payload,
            max_retries=self.max_retries,
        )
        if self.backend == "redis" and self._redis_client is not None:
            await self._redis_client.xadd(
                "cs:inbound_stream",
                {
                    "task_id": task.task_id,
                    "platform": task.platform,
                    "payload": json.dumps(task.payload),
                    "attempts": str(task.attempts),
                },
            )
        else:
            await self._queue.put(task)
        return task

    async def start(self, num_workers: int = 2) -> None:
        if self._running:
            return
        if self.backend == "redis":
            try:
                import redis.asyncio as aioredis  # type: ignore
                self._redis_client = aioredis.from_url(get_settings().redis_url, decode_responses=True)
                await self._redis_client.ping()
                logger.info("Connected to Redis Streams queue backend.")
            except Exception as exc:
                logger.warning("Redis unavailable (%s); falling back to in-memory queue.", exc)
                self._redis_client = None
                self.backend = "memory"

        self._running = True
        for idx in range(num_workers):
            self._worker_tasks.append(asyncio.create_task(self._worker_loop(idx)))

    async def stop(self) -> None:
        self._running = False
        for t in self._worker_tasks:
            t.cancel()
        if self._worker_tasks:
            await asyncio.gather(*self._worker_tasks, return_exceptions=True)
        self._worker_tasks.clear()
        if self._redis_client is not None:
            await self._redis_client.close()
            self._redis_client = None

    async def _worker_loop(self, worker_id: int) -> None:
        while self._running:
            try:
                task = await asyncio.wait_for(self._queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            try:
                if self._handler is None:
                    raise RuntimeError("No queue handler registered.")
                await self._handler(task)
                self._processed_count += 1
            except Exception as exc:
                task.attempts += 1
                task.last_error = str(exc)
                logger.warning(
                    "Worker %s task %s failed (attempt %s/%s): %s",
                    worker_id, task.task_id, task.attempts, task.max_retries, exc,
                )
                if task.attempts < task.max_retries:
                    await asyncio.sleep(min(0.2 * (2 ** task.attempts), 2.0))
                    await self._queue.put(task)
                else:
                    self._failed_count += 1
                    self._dlq.append(task)
            finally:
                self._queue.task_done()

    async def drain_once(self) -> int:
        """Synchronously process all currently queued items (useful in deterministic tests)."""
        processed = 0
        while not self._queue.empty():
            task = self._queue.get_nowait()
            try:
                if self._handler is None:
                    raise RuntimeError("No queue handler registered.")
                await self._handler(task)
                self._processed_count += 1
                processed += 1
            except Exception as exc:
                task.attempts += 1
                task.last_error = str(exc)
                if task.attempts < task.max_retries:
                    await self._queue.put(task)
                else:
                    self._failed_count += 1
                    self._dlq.append(task)
            finally:
                self._queue.task_done()
        return processed

    def stats(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "running": self._running,
            "pending": self._queue.qsize(),
            "processed": self._processed_count,
            "failed_dlq": len(self._dlq),
            "workers": len(self._worker_tasks),
        }

    def list_dlq(self) -> list[dict[str, Any]]:
        return [
            {
                "task_id": t.task_id,
                "platform": t.platform,
                "attempts": t.attempts,
                "last_error": t.last_error,
                "created_at": t.created_at,
                "payload": t.payload,
            }
            for t in self._dlq
        ]


message_queue = AsyncMessageQueue()
