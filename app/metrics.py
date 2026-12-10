"""Observability, Prometheus metrics exposition, SLA tracking, and concurrency control."""

import asyncio
from collections import defaultdict
import threading
import time
from typing import Any

import psutil

from app.config import get_settings


class MetricsRegistry:
    """Thread-safe metrics collector exporting Prometheus text format and JSON summaries."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.messages_total: dict[tuple[str, str], int] = defaultdict(int)  # (platform, route_action)
        self.errors_total: dict[str, int] = defaultdict(int)
        self.sla_breaches_total: int = 0
        self.latency_samples_ms: list[float] = []
        self.stage_totals_ms: dict[str, float] = defaultdict(float)
        self.stage_counts: dict[str, int] = defaultdict(int)
        self.active_in_flight: int = 0
        self.started_at: float = time.time()

    def record_message(self, platform: str, route_action: str, total_ms: float, stages: dict[str, float]) -> None:
        sla_ms = get_settings().sla_target_seconds * 1000.0
        with self._lock:
            self.messages_total[(platform, route_action)] += 1
            self.latency_samples_ms.append(total_ms)
            if len(self.latency_samples_ms) > 2000:
                self.latency_samples_ms = self.latency_samples_ms[-1000:]
            if total_ms > sla_ms:
                self.sla_breaches_total += 1
            for k, v in stages.items():
                self.stage_totals_ms[k] += v
                self.stage_counts[k] += 1

    def record_error(self, stage: str) -> None:
        with self._lock:
            self.errors_total[stage] += 1

    def inc_in_flight(self, delta: int) -> None:
        with self._lock:
            self.active_in_flight = max(0, self.active_in_flight + delta)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            samples = sorted(self.latency_samples_ms)
            n = len(samples)
            p50 = samples[int(0.50 * (n - 1))] if n else 0.0
            p95 = samples[int(0.95 * (n - 1))] if n else 0.0
            avg = sum(samples) / n if n else 0.0
            by_platform = {}
            for (plat, action), count in self.messages_total.items():
                by_platform[f"{plat}:{action}"] = count
            stage_avg = {
                k: round(self.stage_totals_ms[k] / self.stage_counts[k], 2)
                for k in self.stage_totals_ms
                if self.stage_counts[k] > 0
            }
            return {
                "uptime_seconds": round(time.time() - self.started_at, 1),
                "total_messages": sum(self.messages_total.values()),
                "by_platform_action": by_platform,
                "errors": dict(self.errors_total),
                "sla_target_ms": get_settings().sla_target_seconds * 1000.0,
                "sla_breaches": self.sla_breaches_total,
                "active_in_flight": self.active_in_flight,
                "latency_ms": {
                    "avg": round(avg, 2),
                    "p50": round(p50, 2),
                    "p95": round(p95, 2),
                },
                "stage_avg_ms": stage_avg,
                "system": {
                    "cpu_percent": psutil.cpu_percent(interval=None),
                    "memory_percent": psutil.virtual_memory().percent,
                },
            }

    def export_prometheus(self) -> str:
        snap = self.snapshot()
        lines = [
            "# HELP cs_messages_total Total processed customer messages by platform and route action.",
            "# TYPE cs_messages_total counter",
        ]
        with self._lock:
            for (plat, action), count in self.messages_total.items():
                lines.append(f'cs_messages_total{{platform="{plat}",action="{action}"}} {count}')
            lines.extend([
                "# HELP cs_errors_total Total processing errors by stage.",
                "# TYPE cs_errors_total counter",
            ])
            for stage, count in self.errors_total.items():
                lines.append(f'cs_errors_total{{stage="{stage}"}} {count}')

        lines.extend([
            "# HELP cs_sla_breaches_total Messages exceeding SLA response latency target.",
            "# TYPE cs_sla_breaches_total counter",
            f"cs_sla_breaches_total {snap['sla_breaches']}",
            "# HELP cs_active_inflight Current concurrent inference requests.",
            "# TYPE cs_active_inflight gauge",
            f"cs_active_inflight {snap['active_in_flight']}",
            "# HELP cs_latency_p95_ms 95th percentile end-to-end processing latency in ms.",
            "# TYPE cs_latency_p95_ms gauge",
            f"cs_latency_p95_ms {snap['latency_ms']['p95']}",
            "# HELP cs_system_cpu_percent Host CPU utilization percentage.",
            "# TYPE cs_system_cpu_percent gauge",
            f"cs_system_cpu_percent {snap['system']['cpu_percent']}",
            "# HELP cs_system_memory_percent Host memory utilization percentage.",
            "# TYPE cs_system_memory_percent gauge",
            f"cs_system_memory_percent {snap['system']['memory_percent']}",
        ])
        return "\n".join(lines) + "\n"


metrics_registry = MetricsRegistry()


class ConcurrencyLimiter:
    """Protects local GPU/CPU inference workers from overload under burst traffic."""

    def __init__(self, max_concurrent: int | None = None) -> None:
        limit = max_concurrent or get_settings().max_concurrent_inference
        self._semaphore = asyncio.Semaphore(limit)
        self.limit = limit

    async def __aenter__(self):
        await self._semaphore.acquire()
        metrics_registry.inc_in_flight(1)
        return self

    async def __aexit__(self, exc_type, exc, tb):
        metrics_registry.inc_in_flight(-1)
        self._semaphore.release()


inference_limiter = ConcurrencyLimiter()
