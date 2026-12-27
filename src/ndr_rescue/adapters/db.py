"""SQLAlchemy 2.x async engine and session factory (PgBouncer transaction-mode safe)."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

PoolMode = Literal["direct", "external"]


def normalize_asyncpg_url(url: str) -> str:
    """Ensure a PostgreSQL URL uses the postgresql+asyncpg dialect scheme."""
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
    if url.startswith("postgresql://") and "+asyncpg" not in url:
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url


def create_db_engine(
    database_url: str,
    pool_mode: PoolMode = "direct",
    *,
    echo: bool = False,
) -> AsyncEngine:
    """Create a pooler-safe async SQLAlchemy engine.

    - Uses ``statement_cache_size=0`` and ``prepared_statement_cache_size=0``
      so Neon ``-pooler`` / PgBouncer transaction mode never hits
      ``DuplicatePreparedStatementError``.
    - Uses ``NullPool`` when externally pooled; bounded ``pool_size=3, max_overflow=2``
      when connected directly (safe for free-tier connection limits).
    """
    url = normalize_asyncpg_url(database_url)
    connect_args = {
        "statement_cache_size": 0,
        "prepared_statement_cache_size": 0,
    }
    if pool_mode == "external":
        return create_async_engine(
            url,
            echo=echo,
            poolclass=NullPool,
            connect_args=connect_args,
        )
    return create_async_engine(
        url,
        echo=echo,
        pool_size=3,
        max_overflow=2,
        pool_pre_ping=True,
        connect_args=connect_args,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Build an async session factory with expire_on_commit disabled."""
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@asynccontextmanager
async def short_tx(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Open a short transaction that must never span external HTTP calls."""
    async with session_factory() as session:
        async with session.begin():
            yield session


async def check_db_ready(engine: AsyncEngine) -> bool:
    """Return True when the database answers a lightweight SELECT 1 probe."""
    try:
        async with engine.connect() as conn:
            result = await conn.execute(text("SELECT 1"))
            return result.scalar_one() == 1
    except Exception:
        return False
