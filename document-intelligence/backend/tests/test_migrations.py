"""Alembic migration tests for PostgreSQL 16 + pgvector DDL and SQLite round-trips."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import sqlite3

from alembic import command
from alembic.config import Config
import pytest

from app.core.config import get_settings
from tests.conftest import BACKEND_DIR

EXPECTED_CORE_TABLES = (
    "workspaces",
    "documents",
    "pages",
    "document_elements",
    "chunks",
    "evidence_records",
    "embeddings",
    "processing_jobs",
    "collection_summaries",
    "document_summaries",
    "claims",
    "citations",
    "conflicts",
    "coverage_records",
)

EXPECTED_PG_COMPOSITE_FKS = (
    "fk_pages_ws_document",
    "fk_elements_page_provenance",
    "fk_chunks_page_provenance",
    "fk_evidence_element_provenance",
    "fk_embeddings_ws_chunk",
    "fk_embeddings_ws_evidence",
    "fk_jobs_ws_document",
    "fk_doc_summaries_ws_collection_summary",
    "fk_claims_collection_summary",
    "fk_claims_document_summary",
    "fk_citations_ws_claim",
    "fk_citations_page_provenance",
    "fk_citations_element_provenance",
    "fk_citations_evidence_provenance",
    "fk_conflicts_evidence_a",
    "fk_conflicts_evidence_b",
    "fk_coverage_page_provenance",
)


def _make_alembic_config(stdout: io.StringIO | None = None) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"), stdout=stdout or io.StringIO())
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    return cfg


def test_alembic_upgrade_head_sql_postgresql_pgvector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify offline `alembic upgrade head --sql` emits PG16 + pgvector + FTS + composite FKs."""
    monkeypatch.setenv("DATABASE_URL_SYNC", "postgresql+psycopg://localhost/doc_intel")
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("POSTGRES_PASSWORD", "")
    get_settings.cache_clear()

    sql_buffer = io.StringIO()
    cfg = _make_alembic_config(stdout=sql_buffer)
    try:
        with contextlib.redirect_stdout(sql_buffer):
            command.upgrade(cfg, "head", sql=True)
    finally:
        get_settings.cache_clear()

    ddl = sql_buffer.getvalue()
    ddl_lower = ddl.lower()

    assert "CREATE EXTENSION IF NOT EXISTS vector" in ddl
    assert "USING hnsw" in ddl
    assert "GENERATED ALWAYS AS (to_tsvector" in ddl

    for table_name in EXPECTED_CORE_TABLES:
        assert f"create table {table_name}" in ddl_lower, f"Missing CREATE TABLE {table_name}"

    for fk_name in EXPECTED_PG_COMPOSITE_FKS:
        assert fk_name in ddl, f"Missing composite FK {fk_name}"


def test_alembic_sqlite_upgrade_downgrade_upgrade_roundtrip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify upgrade -> downgrade -> upgrade works cleanly on a fresh SQLite DB."""
    db_path = tmp_path / "alembic_roundtrip.db"
    monkeypatch.setenv("DATABASE_URL_SYNC", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("POSTGRES_PASSWORD", "")
    get_settings.cache_clear()

    cfg = _make_alembic_config()

    def _inspect_sqlite() -> tuple[set[str], set[str]]:
        conn = sqlite3.connect(db_path)
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            triggers = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger'"
                ).fetchall()
            }
            return tables, triggers
        finally:
            conn.close()

    try:
        command.upgrade(cfg, "head")
        tables_up1, triggers_up1 = _inspect_sqlite()
        for table_name in EXPECTED_CORE_TABLES:
            assert table_name in tables_up1, f"Missing table after first upgrade: {table_name}"
        assert "trg_doc_summaries_collection_ws_insert" in triggers_up1
        assert "trg_citations_element_provenance_insert" in triggers_up1
        assert "trg_citations_evidence_provenance_insert" in triggers_up1

        command.downgrade(cfg, "base")
        tables_down, triggers_down = _inspect_sqlite()
        for table_name in EXPECTED_CORE_TABLES:
            assert table_name not in tables_down, f"Table remained after downgrade: {table_name}"
        assert not triggers_down

        command.upgrade(cfg, "head")
        tables_up2, triggers_up2 = _inspect_sqlite()
        for table_name in EXPECTED_CORE_TABLES:
            assert table_name in tables_up2, f"Missing table after second upgrade: {table_name}"
        assert triggers_up2 == triggers_up1
    finally:
        get_settings.cache_clear()
