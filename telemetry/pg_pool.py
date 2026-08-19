"""
Shared psycopg3 connection pool — Personal Track Engineer.

Environment variables (all optional, defaults match docker-compose.yml):
    F1_PG_HOST       default: 127.0.0.1
    F1_PG_PORT       default: 5433
    F1_PG_USER       default: postgres
    F1_PG_PASSWORD   default: postgres
    F1_PG_DATABASE   default: telemetry
    F1_PG_POOL_MAX   default: 5
"""
from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from psycopg_pool import ConnectionPool

logger = logging.getLogger("telemetry.pg_pool")

_pool: Optional["ConnectionPool"] = None


def _conninfo() -> str:
    host = os.getenv("F1_PG_HOST", "127.0.0.1")
    port = int(os.getenv("F1_PG_PORT", "5433"))
    user = os.getenv("F1_PG_USER", "postgres")
    password = os.getenv("F1_PG_PASSWORD", "postgres")
    dbname = os.getenv("F1_PG_DATABASE", "telemetry")
    return f"host={host} port={port} user={user} password={password} dbname={dbname}"


def get_pool() -> "ConnectionPool":
    """Return the process-wide connection pool, creating it on first call."""
    global _pool
    if _pool is None:
        from psycopg_pool import ConnectionPool

        info = _conninfo()
        _pool = ConnectionPool(
            info,
            min_size=1,
            max_size=int(os.getenv("F1_PG_POOL_MAX", "5")),
            open=True,
        )
        safe = info.replace(os.getenv("F1_PG_PASSWORD", "postgres"), "***")
        logger.info("PostgreSQL connection pool created: %s", safe)
    return _pool


def close_pool() -> None:
    """Close the pool on application shutdown."""
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None
        logger.info("PostgreSQL connection pool closed")
