from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

from app.free_proxies.checker import ProxyCheckResult, ProxyCheckTarget
from app.free_proxies.fetcher import ProxyCandidate
from app.free_proxies.filters import ProxyQuery, best_order_by_clause, build_where_clause


@dataclass(slots=True)
class StoredProxy:
    proxy_id: int
    host: str
    port: int
    secret: str
    country: str
    declared_ping_ms: int | None
    measured_ping_ms: int | None
    uptime: float
    status: str
    last_checked_at: str | None


class ProxyStorage:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    async def init(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS proxies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    host TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    secret TEXT NOT NULL,
                    country TEXT NOT NULL DEFAULT 'UN',
                    declared_ping_ms INTEGER,
                    measured_ping_ms INTEGER,
                    uptime REAL NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'SUSPICIOUS',
                    last_checked_at TEXT,
                    last_seen_at TEXT NOT NULL,
                    UNIQUE(host, port, secret)
                )
                """
            )

            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_proxies_country ON proxies(country)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_proxies_measured_ping ON proxies(measured_ping_ms)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_proxies_status ON proxies(status)"
            )
            await db.commit()

    async def upsert_candidates(self, candidates: list[ProxyCandidate]) -> int:
        if not candidates:
            return 0

        now = datetime.now(timezone.utc).isoformat()
        rows = [
            (
                item.host,
                item.port,
                item.secret,
                item.country,
                item.declared_ping_ms,
                item.uptime,
                now,
            )
            for item in candidates
        ]

        async with aiosqlite.connect(self.db_path) as db:
            await db.executemany(
                """
                INSERT INTO proxies (
                    host,
                    port,
                    secret,
                    country,
                    declared_ping_ms,
                    uptime,
                    last_seen_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(host, port, secret) DO UPDATE SET
                    country = excluded.country,
                    declared_ping_ms = excluded.declared_ping_ms,
                    uptime = excluded.uptime,
                    last_seen_at = excluded.last_seen_at
                """,
                rows,
            )
            await db.commit()

        return len(candidates)

    async def get_check_targets(self) -> list[ProxyCheckTarget]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                SELECT id, host, port, declared_ping_ms
                FROM proxies
                ORDER BY id ASC
                """
            )
            rows = await cursor.fetchall()

        return [
            ProxyCheckTarget(
                proxy_id=row["id"],
                host=row["host"],
                port=row["port"],
                declared_ping_ms=row["declared_ping_ms"],
            )
            for row in rows
        ]

    async def apply_check_results(self, results: list[ProxyCheckResult]) -> None:
        if not results:
            return

        rows = [
            (
                item.measured_ping_ms,
                item.status,
                item.last_checked_at,
                item.proxy_id,
            )
            for item in results
        ]

        async with aiosqlite.connect(self.db_path) as db:
            await db.executemany(
                """
                UPDATE proxies
                SET measured_ping_ms = ?,
                    status = ?,
                    last_checked_at = ?
                WHERE id = ?
                """,
                rows,
            )
            await db.commit()

    async def get_best(self, limit: int = 10, max_ping_ms: int | None = None) -> list[StoredProxy]:
        query = ProxyQuery(alive_only=True, max_ping_ms=max_ping_ms)
        where_sql, params = build_where_clause(query)

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                f"""
                SELECT id, host, port, secret, country, declared_ping_ms, measured_ping_ms,
                       uptime, status, last_checked_at
                FROM proxies
                WHERE {where_sql}
                ORDER BY {best_order_by_clause()}
                LIMIT ?
                """,
                [*params, limit],
            )
            rows = await cursor.fetchall()

        return [self._row_to_model(row) for row in rows]

    async def get_country_counts(self) -> list[tuple[str, int]]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                SELECT country, COUNT(*) AS total
                FROM proxies
                GROUP BY country
                ORDER BY total DESC, country ASC
                """
            )
            rows = await cursor.fetchall()

        return [(row["country"], row["total"]) for row in rows]

    async def get_page(
        self,
        query: ProxyQuery,
        page: int,
        page_size: int,
    ) -> tuple[list[StoredProxy], int]:
        where_sql, params = build_where_clause(query)
        offset = max(page, 0) * page_size

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row

            count_cursor = await db.execute(
                f"SELECT COUNT(*) AS total FROM proxies WHERE {where_sql}",
                params,
            )
            count_row = await count_cursor.fetchone()
            total = int(count_row["total"] if count_row else 0)

            cursor = await db.execute(
                f"""
                SELECT id, host, port, secret, country, declared_ping_ms, measured_ping_ms,
                       uptime, status, last_checked_at
                FROM proxies
                WHERE {where_sql}
                ORDER BY {best_order_by_clause()}
                LIMIT ? OFFSET ?
                """,
                [*params, page_size, offset],
            )
            rows = await cursor.fetchall()

        return [self._row_to_model(row) for row in rows], total

    async def get_proxy(self, proxy_id: int) -> StoredProxy | None:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                SELECT id, host, port, secret, country, declared_ping_ms, measured_ping_ms,
                       uptime, status, last_checked_at
                FROM proxies
                WHERE id = ?
                """,
                (proxy_id,),
            )
            row = await cursor.fetchone()

        if row is None:
            return None
        return self._row_to_model(row)

    @staticmethod
    def _row_to_model(row: aiosqlite.Row) -> StoredProxy:
        return StoredProxy(
            proxy_id=row["id"],
            host=row["host"],
            port=row["port"],
            secret=row["secret"],
            country=row["country"],
            declared_ping_ms=row["declared_ping_ms"],
            measured_ping_ms=row["measured_ping_ms"],
            uptime=float(row["uptime"] or 0),
            status=row["status"],
            last_checked_at=row["last_checked_at"],
        )
