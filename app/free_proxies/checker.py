from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable

ProgressCallback = Callable[[int, int], Awaitable[None] | None]


@dataclass(slots=True)
class ProxyCheckTarget:
    proxy_id: int
    host: str
    port: int
    declared_ping_ms: int | None


@dataclass(slots=True)
class ProxyCheckResult:
    proxy_id: int
    measured_ping_ms: int | None
    status: str
    last_checked_at: str


async def _maybe_await(value: Awaitable[None] | None) -> None:
    if value is None:
        return
    if inspect.isawaitable(value):
        await value


def classify_status(measured_ping_ms: int | None, declared_ping_ms: int | None) -> str:
    if measured_ping_ms is None:
        return "DEAD"

    if declared_ping_ms is None or declared_ping_ms <= 0:
        return "OK"

    threshold = max(120, int(declared_ping_ms * 1.8))
    if measured_ping_ms <= threshold:
        return "OK"
    return "SUSPICIOUS"


async def measure_tcp_latency(host: str, port: int, timeout: float = 3.0) -> int | None:
    started = time.perf_counter()
    try:
        connect_task = asyncio.open_connection(host=host, port=port)
        reader, writer = await asyncio.wait_for(connect_task, timeout=timeout)
        writer.close()
        await writer.wait_closed()
    except Exception:
        return None

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return max(elapsed_ms, 1)


async def check_targets(
    targets: list[ProxyCheckTarget],
    timeout: float = 3.0,
    concurrency: int = 200,
    progress_callback: ProgressCallback | None = None,
) -> list[ProxyCheckResult]:
    if not targets:
        return []

    semaphore = asyncio.Semaphore(concurrency)
    checked_at = datetime.now(timezone.utc).isoformat()

    async def worker(target: ProxyCheckTarget) -> ProxyCheckResult:
        async with semaphore:
            measured = await measure_tcp_latency(target.host, target.port, timeout=timeout)
            status = classify_status(measured, target.declared_ping_ms)
            return ProxyCheckResult(
                proxy_id=target.proxy_id,
                measured_ping_ms=measured,
                status=status,
                last_checked_at=checked_at,
            )

    tasks = [asyncio.create_task(worker(target)) for target in targets]

    results: list[ProxyCheckResult] = []
    total = len(tasks)
    done = 0

    for task in asyncio.as_completed(tasks):
        result = await task
        results.append(result)
        done += 1

        if progress_callback is not None:
            await _maybe_await(progress_callback(done, total))

    return results
