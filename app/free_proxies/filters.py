from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class ProxyQuery:
    country: str | None = None
    alive_only: bool = False
    max_ping_ms: int | None = None


def build_where_clause(query: ProxyQuery) -> tuple[str, list[object]]:
    conditions: list[str] = []
    params: list[object] = []

    if query.country:
        conditions.append("country = ?")
        params.append(query.country)

    if query.alive_only:
        conditions.append("status != 'DEAD'")
        conditions.append("measured_ping_ms IS NOT NULL")

    if query.max_ping_ms is not None:
        conditions.append("measured_ping_ms <= ?")
        params.append(query.max_ping_ms)

    where_sql = " AND ".join(conditions) if conditions else "1=1"
    return where_sql, params


def best_order_by_clause() -> str:
    return (
        "CASE WHEN measured_ping_ms IS NULL THEN 1 ELSE 0 END ASC, "
        "measured_ping_ms ASC, "
        "uptime DESC"
    )
