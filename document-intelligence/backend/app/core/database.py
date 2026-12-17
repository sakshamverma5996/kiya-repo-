"""Database engines, session factories, and portable PostgreSQL/SQLite column types."""

from collections.abc import AsyncGenerator, Generator
import logging
from typing import Any
import uuid

from sqlalchemy import JSON, CHAR, Text, create_engine, event, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect, Engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.types import TypeDecorator

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class PortableUUID(TypeDecorator[uuid.UUID]):
    """UUID column backed by native PostgreSQL UUID and CHAR(36) on SQLite."""

    impl = CHAR(36)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.UUID(as_uuid=True))
        return dialect.type_descriptor(CHAR(36))

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        if value is None:
            return None
        parsed = value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
        if dialect.name == "postgresql":
            return parsed
        return str(parsed)

    def process_result_value(self, value: Any, dialect: Dialect) -> uuid.UUID | None:
        if value is None:
            return None
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class PortableJSONB(TypeDecorator[Any]):
    """JSONB on PostgreSQL and standard JSON on SQLite."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.JSONB(astext_type=Text()))
        return dialect.type_descriptor(JSON())


class PortableUUIDArray(TypeDecorator[list[uuid.UUID]]):
    """UUID[] on PostgreSQL and JSON string-UUID array on SQLite."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.ARRAY(postgresql.UUID(as_uuid=True)))
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        if value is None:
            return []
        uuids = [item if isinstance(item, uuid.UUID) else uuid.UUID(str(item)) for item in value]
        if dialect.name == "postgresql":
            return uuids
        return [str(item) for item in uuids]

    def process_result_value(self, value: Any, dialect: Dialect) -> list[uuid.UUID]:
        if not value:
            return []
        return [item if isinstance(item, uuid.UUID) else uuid.UUID(str(item)) for item in value]


class PortableVector(TypeDecorator[list[float]]):
    """pgvector VECTOR(dim) on PostgreSQL and JSON float list on SQLite."""

    impl = JSON
    cache_ok = True

    def __init__(self, dim: int = 768) -> None:
        super().__init__()
        self.dim = dim

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector

            return dialect.type_descriptor(Vector(self.dim))
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        if value is None:
            return None
        return [float(x) for x in value]

    def process_result_value(self, value: Any, dialect: Dialect) -> list[float] | None:
        if value is None:
            return None
        return [float(x) for x in value]


class PortableTSVector(TypeDecorator[str]):
    """PostgreSQL TSVECTOR column with TEXT fallback on SQLite."""

    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.TSVECTOR())
        return dialect.type_descriptor(Text())


_async_engine: AsyncEngine | None = None
_async_session_factory: async_sessionmaker[AsyncSession] | None = None
_sync_engine: Engine | None = None
_sync_session_factory: sessionmaker[Session] | None = None


def _is_sqlite_url(url: str) -> bool:
    return url.startswith("sqlite")


def _configure_sqlite_pragmas(sync_engine: Engine, url: str = "") -> None:
    is_memory = ":memory:" in url

    @event.listens_for(sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA busy_timeout=5000;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            if not is_memory:
                cursor.execute("PRAGMA journal_mode=WAL;")
        finally:
            cursor.close()


SQLITE_PAGES_FTS_DDL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts "
    "USING fts5(document_id UNINDEXED, page_number UNINDEXED, raw_text);"
)

SQLITE_PAGES_FTS_TRIGGERS = (
    """
    CREATE TRIGGER IF NOT EXISTS trg_pages_fts_insert
    AFTER INSERT ON pages
    BEGIN
        INSERT INTO pages_fts(document_id, page_number, raw_text)
        VALUES (NEW.document_id, NEW.page_number, COALESCE(NEW.raw_text, ''));
    END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_pages_fts_update
    AFTER UPDATE OF raw_text ON pages
    BEGIN
        DELETE FROM pages_fts
        WHERE document_id = OLD.document_id AND page_number = OLD.page_number;
        INSERT INTO pages_fts(document_id, page_number, raw_text)
        VALUES (NEW.document_id, NEW.page_number, COALESCE(NEW.raw_text, ''));
    END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_pages_fts_delete
    AFTER DELETE ON pages
    BEGIN
        DELETE FROM pages_fts
        WHERE document_id = OLD.document_id AND page_number = OLD.page_number;
    END;
    """,
)


def ensure_sqlite_pages_fts(sync_connection: Any) -> bool:
    """Create SQLite FTS5 virtual table and sync triggers when FTS5 is supported."""
    try:
        sync_connection.execute(text(SQLITE_PAGES_FTS_DDL))
        for trigger_sql in SQLITE_PAGES_FTS_TRIGGERS:
            sync_connection.execute(text(trigger_sql))
        return True
    except Exception as exc:
        logger.debug("SQLite FTS5 not available (%s); using LIKE search fallback.", type(exc).__name__)
        return False


def sync_sqlite_pages_fts(sync_connection: Any, document_id: uuid.UUID | str | None = None) -> bool:
    """Synchronize SQLite FTS5 rows from `pages` for one document or the entire database."""
    if not ensure_sqlite_pages_fts(sync_connection):
        return False
    if document_id is not None:
        doc_str = str(document_id)
        sync_connection.execute(
            text("DELETE FROM pages_fts WHERE document_id = :doc_id"),
            {"doc_id": doc_str},
        )
        sync_connection.execute(
            text(
                "INSERT INTO pages_fts(document_id, page_number, raw_text) "
                "SELECT document_id, page_number, COALESCE(raw_text, '') "
                "FROM pages WHERE document_id = :doc_id"
            ),
            {"doc_id": doc_str},
        )
    else:
        sync_connection.execute(text("DELETE FROM pages_fts"))
        sync_connection.execute(
            text(
                "INSERT INTO pages_fts(document_id, page_number, raw_text) "
                "SELECT document_id, page_number, COALESCE(raw_text, '') FROM pages"
            )
        )
    return True


async def async_sqlite_pages_fts_exists(session: AsyncSession) -> bool:
    """Return True if the active session is SQLite and `pages_fts` exists."""
    bind = session.get_bind()
    if bind is None or bind.dialect.name != "sqlite":
        return False
    result = await session.execute(
        text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pages_fts' LIMIT 1")
    )
    return result.scalar_one_or_none() is not None


def create_configured_async_engine(database_url: str | None = None) -> AsyncEngine:
    """Build an async SQLAlchemy engine configured for PostgreSQL or SQLite."""
    settings = get_settings()
    url = database_url or settings.effective_async_database_url
    kwargs: dict[str, Any] = {"echo": settings.DB_ECHO}
    if _is_sqlite_url(url):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in url:
            kwargs["poolclass"] = StaticPool
    else:
        kwargs["pool_size"] = settings.DB_POOL_SIZE
        kwargs["max_overflow"] = settings.DB_MAX_OVERFLOW
        kwargs["pool_pre_ping"] = True

    engine = create_async_engine(url, **kwargs)
    if _is_sqlite_url(url):
        _configure_sqlite_pragmas(engine.sync_engine, url=url)
    return engine


def create_configured_sync_engine(database_url: str | None = None) -> Engine:
    """Build a sync SQLAlchemy engine configured for PostgreSQL or SQLite."""
    settings = get_settings()
    url = database_url or settings.effective_sync_database_url
    kwargs: dict[str, Any] = {"echo": settings.DB_ECHO}
    if _is_sqlite_url(url):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in url:
            kwargs["poolclass"] = StaticPool
    else:
        kwargs["pool_size"] = settings.DB_POOL_SIZE
        kwargs["max_overflow"] = settings.DB_MAX_OVERFLOW
        kwargs["pool_pre_ping"] = True

    engine = create_engine(url, **kwargs)
    if _is_sqlite_url(url):
        _configure_sqlite_pragmas(engine, url=url)
    return engine


def get_async_engine() -> AsyncEngine:
    global _async_engine
    if _async_engine is None:
        _async_engine = create_configured_async_engine()
    return _async_engine


def get_async_session_factory() -> async_sessionmaker[AsyncSession]:
    global _async_session_factory
    if _async_session_factory is None:
        _async_session_factory = async_sessionmaker(
            bind=get_async_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _async_session_factory


def get_sync_engine() -> Engine:
    global _sync_engine
    if _sync_engine is None:
        _sync_engine = create_configured_sync_engine()
    return _sync_engine


def get_sync_session_factory() -> sessionmaker[Session]:
    global _sync_session_factory
    if _sync_session_factory is None:
        _sync_session_factory = sessionmaker(
            bind=get_sync_engine(),
            class_=Session,
            expire_on_commit=False,
            autoflush=False,
        )
    return _sync_session_factory


async def reset_db_engines() -> None:
    """Dispose cached engines and reset session factories (used in tests/shutdown)."""
    global _async_engine, _async_session_factory, _sync_engine, _sync_session_factory
    if _async_engine is not None:
        await _async_engine.dispose()
    if _sync_engine is not None:
        _sync_engine.dispose()
    _async_engine = None
    _async_session_factory = None
    _sync_engine = None
    _sync_session_factory = None


async def get_async_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an async database session."""
    session_factory = get_async_session_factory()
    async with session_factory() as session:
        yield session


def get_sync_db() -> Generator[Session, None, None]:
    """Context generator yielding a sync database session."""
    session_factory = get_sync_session_factory()
    with session_factory() as session:
        yield session


async def check_database_health() -> tuple[bool, str | None]:
    """Execute lightweight SELECT 1 check against the configured database."""
    try:
        engine = get_async_engine()
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True, None
    except Exception as exc:
        logger.warning("Database readiness check failed: %s", type(exc).__name__)
        return False, f"{type(exc).__name__}: {exc}"
