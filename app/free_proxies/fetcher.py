from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any
from urllib.request import Request, urlopen


@dataclass(slots=True)
class ProxyCandidate:
    host: str
    port: int
    secret: str
    country: str
    declared_ping_ms: int | None
    uptime: float


def _is_hex(value: str) -> bool:
    try:
        int(value, 16)
    except ValueError:
        return False
    return True


def _normalize_secret(raw: Any) -> str | None:
    if raw is None:
        return None

    secret = str(raw).strip().lower()
    if secret.startswith("0x"):
        secret = secret[2:]

    if len(secret) == 32 and _is_hex(secret):
        return secret

    if len(secret) == 34 and secret[:2] in {"dd", "ee"} and _is_hex(secret[2:]):
        return secret

    return None


def _normalize_country(raw: Any) -> str:
    if raw is None:
        return "UN"

    country = str(raw).strip().upper()
    if not country:
        return "UN"

    return country[:8]


def _parse_int(raw: Any) -> int | None:
    if raw is None:
        return None

    text = str(raw).strip().lower().replace("ms", "")
    text = text.replace(",", ".")

    try:
        value = float(text)
    except ValueError:
        return None

    if value < 0:
        return None
    return int(value)


def _parse_uptime(raw: Any) -> float:
    if raw is None:
        return 0.0

    text = str(raw).strip().lower().replace("%", "").replace(",", ".")
    try:
        value = float(text)
    except ValueError:
        return 0.0

    if value < 0:
        return 0.0
    return min(value, 100.0)


def _extract_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]

    if isinstance(payload, dict):
        for key in ("proxies", "items", "data", "list", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]

    return []


def _parse_candidate(item: dict[str, Any]) -> ProxyCandidate | None:
    host = str(item.get("host") or item.get("server") or item.get("ip") or "").strip()
    if not host:
        return None

    port = _parse_int(item.get("port"))
    if port is None or port <= 0 or port > 65535:
        return None

    secret = _normalize_secret(item.get("secret"))
    if not secret:
        return None

    declared_ping = None
    for key in ("ping", "latency", "delay", "response_time"):
        declared_ping = _parse_int(item.get(key))
        if declared_ping is not None:
            break

    uptime = 0.0
    for key in ("uptime", "up_time", "upTime"):
        if key in item:
            uptime = _parse_uptime(item.get(key))
            break

    country = _normalize_country(item.get("country") or item.get("cc") or item.get("country_code"))

    return ProxyCandidate(
        host=host,
        port=port,
        secret=secret,
        country=country,
        declared_ping_ms=declared_ping,
        uptime=uptime,
    )


def _download_json(url: str, timeout: int = 20) -> Any:
    request = Request(url, headers={"User-Agent": "TelegramProxyBot/1.0"})
    with urlopen(request, timeout=timeout) as response:
        data = response.read().decode("utf-8")
    return json.loads(data)


async def fetch_candidates(url: str) -> list[ProxyCandidate]:
    payload = await asyncio.to_thread(_download_json, url)
    items = _extract_items(payload)

    unique_keys: set[tuple[str, int, str]] = set()
    candidates: list[ProxyCandidate] = []

    for item in items:
        candidate = _parse_candidate(item)
        if candidate is None:
            continue

        dedupe_key = (candidate.host, candidate.port, candidate.secret)
        if dedupe_key in unique_keys:
            continue

        unique_keys.add(dedupe_key)
        candidates.append(candidate)

    return candidates
