"""Windows desktop sidecar entrypoint for PyInstaller and local Electron startup."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys


def _resolve_bundle_root() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent


def _bootstrap_local_database() -> None:
    """Initialize SQLite schema via Alembic (or SQLAlchemy metadata fallback) before serving."""
    bundle_root = _resolve_bundle_root()
    alembic_ini = bundle_root / "alembic.ini"
    migrations_dir = bundle_root / "migrations"

    from app.core.config import get_settings
    from app.core.database import (
        ensure_sqlite_pages_fts,
        get_sync_engine,
        reset_db_engines,
    )

    settings = get_settings()
    if settings.LOCAL_STORAGE_PATH:
        Path(settings.LOCAL_STORAGE_PATH).mkdir(parents=True, exist_ok=True)
    if settings.DESKTOP_DATA_DIR:
        Path(settings.DESKTOP_DATA_DIR).mkdir(parents=True, exist_ok=True)

    migrated = False
    if alembic_ini.exists() and migrations_dir.exists():
        try:
            from alembic import command
            from alembic.config import Config

            cfg = Config(str(alembic_ini))
            cfg.set_main_option("script_location", str(migrations_dir))
            command.upgrade(cfg, "head")
            migrated = True
        except Exception:
            migrated = False

    if not migrated:
        from app.models import Base

        engine = get_sync_engine()
        Base.metadata.create_all(bind=engine)
        ensure_sqlite_pages_fts(engine)
    else:
        ensure_sqlite_pages_fts(get_sync_engine())

    import asyncio

    asyncio.run(reset_db_engines())


def main() -> None:
    parser = argparse.ArgumentParser(description="Document Intelligence Desktop Backend")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    _bootstrap_local_database()

    import app.workers.local_job_manager  # noqa: F401  # ensure PyInstaller bundles desktop worker
    import uvicorn
    from app.main import create_app

    uvicorn.run(
        create_app(),
        host=args.host,
        port=args.port,
        log_level="info",
        access_log=False,
    )


if __name__ == "__main__":
    main()
