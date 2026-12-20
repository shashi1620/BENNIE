import asyncio
import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator, Optional

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy import text

from backend.database.models import Base
from backend.core.config import settings

logger = logging.getLogger("bennie.database.postgres")

DEFAULT_PG_URL = os.getenv(
    "BENNIE_PG_URL",
    "postgresql+asyncpg://localhost:5432/bennie",
)

import threading

_ENGINE_LOCK = threading.RLock()
_ENGINES_BY_LOOP: dict[int, AsyncEngine] = {}
_FACTORIES_BY_LOOP: dict[int, async_sessionmaker[AsyncSession]] = {}


def get_pg_engine(url: Optional[str] = None) -> AsyncEngine:
    target_url = url or DEFAULT_PG_URL
    try:
        current_loop = asyncio.get_running_loop()
        loop_key = id(current_loop)
    except RuntimeError:
        current_loop = None
        loop_key = 0

    with _ENGINE_LOCK:
        if loop_key not in _ENGINES_BY_LOOP:
            logger.info(f"Initializing loop-scoped PostgreSQL engine on {target_url} (loop={loop_key})")
            engine = create_async_engine(
                target_url,
                echo=False,
                pool_size=settings.resource_db_pool_max_size,
                max_overflow=settings.resource_db_pool_max_size // 2,
                pool_timeout=float(settings.resource_db_pool_timeout),
                pool_pre_ping=True,
                pool_recycle=1800,
            )
            factory = async_sessionmaker(
                bind=engine,
                class_=AsyncSession,
                expire_on_commit=False,
                autoflush=False,
            )
            _ENGINES_BY_LOOP[loop_key] = engine
            _FACTORIES_BY_LOOP[loop_key] = factory

        return _ENGINES_BY_LOOP[loop_key]


def get_session_factory(url: Optional[str] = None) -> async_sessionmaker[AsyncSession]:
    target_url = url or DEFAULT_PG_URL
    try:
        current_loop = asyncio.get_running_loop()
        loop_key = id(current_loop)
    except RuntimeError:
        loop_key = 0

    with _ENGINE_LOCK:
        if loop_key not in _FACTORIES_BY_LOOP:
            get_pg_engine(target_url)
        return _FACTORIES_BY_LOOP[loop_key]


@asynccontextmanager
async def get_pg_session(url: Optional[str] = None) -> AsyncGenerator[AsyncSession, None]:
    """Async context manager providing transaction-managed database sessions."""
    factory = get_session_factory(url)
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def is_postgres_available(url: Optional[str] = None) -> bool:
    """Probes PostgreSQL health and readiness."""
    try:
        engine = get_pg_engine(url)
        async with engine.connect() as conn:
            res = await conn.execute(text("SELECT 1;"))
            return res.scalar() == 1
    except Exception as exc:
        logger.debug(f"PostgreSQL probe failed: {exc}")
        return False


async def init_pg_db(url: Optional[str] = None) -> None:
    """Creates all defined tables and constraints in PostgreSQL."""
    engine = get_pg_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("PostgreSQL database tables initialized successfully.")


async def close_pg_engine() -> None:
    """Closes all connections in the pool for the active loop, or all loops if called without a loop."""
    try:
        current_loop = asyncio.get_running_loop()
        loop_key = id(current_loop)
    except RuntimeError:
        loop_key = None

    to_dispose = []
    with _ENGINE_LOCK:
        if loop_key is not None and loop_key in _ENGINES_BY_LOOP:
            eng = _ENGINES_BY_LOOP.pop(loop_key, None)
            _FACTORIES_BY_LOOP.pop(loop_key, None)
            if eng is not None:
                to_dispose.append(eng)
        elif loop_key is None:
            to_dispose = list(_ENGINES_BY_LOOP.values())
            _ENGINES_BY_LOOP.clear()
            _FACTORIES_BY_LOOP.clear()

    for eng in to_dispose:
        try:
            await eng.dispose()
        except Exception:
            pass
    logger.info("PostgreSQL engine(s) disposed.")

