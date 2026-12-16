"""Live PostgreSQL 16 + pgvector and Redis + Celery infrastructure verification tests.

These tests target isolated live infrastructure (PostgreSQL `doc_intel_verify` and Redis)
when `PG_VERIFY_SYNC_URL` and `PG_VERIFY_ASYNC_URL` are provided, keeping the fast SQLite
test layer cleanly separated.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_sync_session_factory, reset_db_engines
from app.main import create_app
from app.models.entities import (
    Citation,
    Claim,
    CollectionSummary,
    Conflict,
    CoverageRecord,
    Document,
    DocumentElement,
    DocumentSummary,
    Embedding,
    EvidenceRecord,
    Page,
    ProcessingJob,
    Workspace,
)
from tests.conftest import build_sample_pdf_bytes

PG_SYNC_URL = os.getenv("PG_VERIFY_SYNC_URL", "").strip()
PG_ASYNC_URL = os.getenv("PG_VERIFY_ASYNC_URL", "").strip()
REDIS_VERIFY_URL = os.getenv("REDIS_VERIFY_URL", "redis://127.0.0.1:6379/0").strip()
CELERY_VERIFY_BACKEND_URL = os.getenv(
    "CELERY_VERIFY_BACKEND_URL", "redis://127.0.0.1:6379/1"
).strip()

pytestmark = pytest.mark.skipif(
    not (PG_SYNC_URL and PG_ASYNC_URL),
    reason="Live PostgreSQL verification env vars (PG_VERIFY_SYNC_URL / PG_VERIFY_ASYNC_URL) not set.",
)


@pytest.fixture
def pg_live_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Path | str]:
    """Configure app & Alembic to use the isolated live PostgreSQL DB and temp storage."""
    storage_dir = tmp_path / "pg_storage"
    storage_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("DATABASE_URL", PG_ASYNC_URL)
    monkeypatch.setenv("DATABASE_URL_SYNC", PG_SYNC_URL)
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_PATH", str(storage_dir))
    monkeypatch.setenv("EXECUTION_MODE", "inprocess")
    monkeypatch.setenv("INTEGRITY_MODE", "demo")
    monkeypatch.setenv("CELERY_BROKER_URL", REDIS_VERIFY_URL)
    monkeypatch.setenv("CELERY_RESULT_BACKEND", CELERY_VERIFY_BACKEND_URL)
    get_settings.cache_clear()
    asyncio.run(reset_db_engines())

    # Truncate workspace root table before each test so isolated DB starts clean without dropping tables.
    engine = create_engine(PG_SYNC_URL, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE workspaces CASCADE;"))
    engine.dispose()

    try:
        yield {
            "storage_dir": storage_dir,
            "pg_sync_url": PG_SYNC_URL,
            "pg_async_url": PG_ASYNC_URL,
        }
    finally:
        asyncio.run(reset_db_engines())
        get_settings.cache_clear()


def test_pg_version_pgvector_indexes_and_cosine_query(pg_live_env: dict[str, Path | str]) -> None:
    """Verify PostgreSQL 16, pgvector extension, HNSW/GIN indexes, and vector similarity query."""
    with get_sync_session_factory()() as session:
        version_str = session.execute(text("SELECT version();")).scalar_one()
        assert "PostgreSQL 16." in version_str

        exts = {
            row[0]: row[1]
            for row in session.execute(
                text(
                    "SELECT extname, extversion FROM pg_extension "
                    "WHERE extname IN ('vector', 'pgcrypto');"
                )
            ).all()
        }
        assert "vector" in exts and "pgcrypto" in exts

        tables = {
            row[0]
            for row in session.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public';")
            ).all()
        }
        expected_14 = {
            "workspaces",
            "documents",
            "pages",
            "document_elements",
            "chunks",
            "evidence_records",
            "embeddings",
            "document_summaries",
            "collection_summaries",
            "claims",
            "citations",
            "conflicts",
            "processing_jobs",
            "coverage_records",
        }
        assert expected_14.issubset(tables)

        indexes = {
            row[0]
            for row in session.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public';")
            ).all()
        }
        assert "ix_embeddings_embedding_hnsw" in indexes
        assert "ix_chunks_fts_vector_gin" in indexes
        assert "uq_documents_workspace_sha256_primary" in indexes

        # Exercise a live 768-d pgvector insert & cosine distance query on embeddings
        ws = Workspace(id=uuid4(), name="PGVector Test WS")
        doc = Document(
            id=uuid4(),
            workspace_id=ws.id,
            filename="vec.txt",
            mime_type="text/plain",
            file_extension="txt",
            file_size_bytes=12,
            sha256_checksum="a" * 64,
            storage_uri="local://vec.txt",
            page_count=1,
            ingestion_status="INDEXED",
        )
        page = Page(
            id=uuid4(),
            workspace_id=ws.id,
            document_id=doc.id,
            page_number=1,
            extraction_method="CSV_TEXT",
            raw_text="pgvector test",
        )
        elem = DocumentElement(
            id=uuid4(),
            workspace_id=ws.id,
            document_id=doc.id,
            page_id=page.id,
            page_number=1,
            element_index=0,
            element_type="paragraph",
            content_text="pgvector test",
        )
        ev = EvidenceRecord(
            evidence_id=uuid4(),
            workspace_id=ws.id,
            document_id=doc.id,
            page_id=page.id,
            page_number=1,
            element_id=elem.id,
            element_type="paragraph",
            subject="pgvector",
            predicate="status",
            value="active",
            exact_source_text="pgvector test",
            extraction_confidence=0.99,
            metadata_={},
        )
        vec = [1.0] + [0.0] * 767
        emb = Embedding(
            id=uuid4(),
            workspace_id=ws.id,
            target_type="EVIDENCE",
            evidence_id=ev.evidence_id,
            model_name="test-768",
            embedding=vec,
        )
        session.add_all([ws, doc, page, elem, ev, emb])
        session.commit()

        dist = session.execute(
            text(
                "SELECT embedding <=> CAST(:q AS vector) FROM embeddings WHERE id = :id;"
            ),
            {"q": "[" + ",".join(["1.0"] + ["0.0"] * 767) + "]", "id": emb.id},
        ).scalar_one()
        assert float(dist) == pytest.approx(0.0, abs=1e-6)


def test_pg_provenance_fks_claim_parent_and_cascades(
    pg_live_env: dict[str, Path | str],
) -> None:
    """Verify F0-2 composite FKs, F0-3 claim parent constraints, and cascades on live PostgreSQL."""
    sf = get_sync_session_factory()
    with sf() as session:
        ws1 = Workspace(id=uuid4(), name="PG WS 1")
        ws2 = Workspace(id=uuid4(), name="PG WS 2")
        doc1 = Document(
            id=uuid4(),
            workspace_id=ws1.id,
            filename="doc1.pdf",
            mime_type="application/pdf",
            file_extension="pdf",
            file_size_bytes=100,
            sha256_checksum="1" * 64,
            storage_uri="local://doc1.pdf",
            page_count=1,
            ingestion_status="INDEXED",
        )
        doc2 = Document(
            id=uuid4(),
            workspace_id=ws2.id,
            filename="doc2.pdf",
            mime_type="application/pdf",
            file_extension="pdf",
            file_size_bytes=100,
            sha256_checksum="2" * 64,
            storage_uri="local://doc2.pdf",
            page_count=1,
            ingestion_status="INDEXED",
        )
        page1 = Page(
            id=uuid4(),
            workspace_id=ws1.id,
            document_id=doc1.id,
            page_number=1,
            extraction_method="PYMUPDF",
            raw_text="Page 1 text",
        )
        elem1 = DocumentElement(
            id=uuid4(),
            workspace_id=ws1.id,
            document_id=doc1.id,
            page_id=page1.id,
            page_number=1,
            element_index=0,
            element_type="paragraph",
            content_text="Revenue was $12.5M.",
        )
        ev1 = EvidenceRecord(
            evidence_id=uuid4(),
            workspace_id=ws1.id,
            document_id=doc1.id,
            page_id=page1.id,
            page_number=1,
            element_id=elem1.id,
            element_type="paragraph",
            subject="Revenue",
            predicate="amount",
            value="12.5",
            exact_source_text="Revenue was $12.5M.",
            extraction_confidence=0.95,
            metadata_={},
        )
        ev2 = EvidenceRecord(
            evidence_id=uuid4(),
            workspace_id=ws1.id,
            document_id=doc1.id,
            page_id=page1.id,
            page_number=1,
            element_id=elem1.id,
            element_type="paragraph",
            subject="Revenue",
            predicate="amount",
            value="14.0",
            exact_source_text="Revenue was $14.0M.",
            extraction_confidence=0.92,
            metadata_={},
        )
        job2 = ProcessingJob(
            id=uuid4(),
            workspace_id=ws2.id,
            document_id=doc2.id,
            job_type="SUMMARIZATION",
            status="QUEUED",
            current_stage="QUEUED",
        )
        cs1 = CollectionSummary(
            id=uuid4(),
            workspace_id=ws1.id,
            title="WS1 Summary",
            summary_text="Summary text",
            model_name="gemini-2.5-flash",
        )
        ds1 = DocumentSummary(
            id=uuid4(),
            workspace_id=ws1.id,
            document_id=doc1.id,
            collection_summary_id=cs1.id,
            summary_level=2,
            summary_text="Doc summary",
        )
        claim_cs = Claim(
            id=uuid4(),
            workspace_id=ws1.id,
            source_type="COLLECTION_SUMMARY",
            source_id=cs1.id,
            collection_summary_id=cs1.id,
            claim_index=0,
            claim_text="Revenue was $12.5M.",
            verification_status="VERIFIED",
            confidence=0.95,
        )
        claim_qa = Claim(
            id=uuid4(),
            workspace_id=ws1.id,
            source_type="QA_ANSWER",
            source_id=uuid4(),
            claim_index=0,
            claim_text="QA claim",
            verification_status="VERIFIED",
            confidence=0.90,
        )
        citation = Citation(
            id=uuid4(),
            workspace_id=ws1.id,
            claim_id=claim_cs.id,
            evidence_id=ev1.evidence_id,
            document_id=doc1.id,
            page_id=page1.id,
            element_id=elem1.id,
            page_number=1,
            quoted_text="Revenue was $12.5M.",
            location_metadata={},
            support_score=0.95,
        )
        session.add_all(
            [ws1, ws2, doc1, doc2, page1, elem1, ev1, ev2, job2, cs1, ds1, claim_cs, claim_qa, citation]
        )
        session.commit()

        # F0-2 negative checks on PostgreSQL
        session.add(
            Page(
                id=uuid4(),
                workspace_id=ws2.id,
                document_id=doc1.id,
                page_number=2,
                extraction_method="PYMUPDF",
                raw_text="cross ws",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        session.add(
            DocumentElement(
                id=uuid4(),
                workspace_id=ws1.id,
                document_id=doc1.id,
                page_id=page1.id,
                page_number=99,
                element_index=1,
                element_type="paragraph",
                content_text="bad page_number",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        session.add(
            CollectionSummary(
                id=uuid4(),
                workspace_id=ws1.id,
                job_id=job2.id,
                title="Cross-WS Job",
                summary_text="bad",
                model_name="gemini-2.5-flash",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        session.add(
            Conflict(
                id=uuid4(),
                workspace_id=ws1.id,
                evidence_a_id=ev1.evidence_id,
                evidence_b_id=ev1.evidence_id,
                conflict_type="NUMERIC_MISMATCH",
                detection_method="DETERMINISTIC",
                severity="HIGH",
                description="self conflict",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # F0-3 negative checks on PostgreSQL (NULL parent & mismatched source_type)
        session.add(
            Claim(
                id=uuid4(),
                workspace_id=ws1.id,
                source_type="COLLECTION_SUMMARY",
                source_id=cs1.id,
                collection_summary_id=None,
                claim_index=1,
                claim_text="null fk bypass",
                verification_status="VERIFIED",
                confidence=0.9,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        session.add(
            Claim(
                id=uuid4(),
                workspace_id=ws1.id,
                source_type="QA_ANSWER",
                source_id=cs1.id,
                collection_summary_id=cs1.id,
                claim_index=2,
                claim_text="qa with summary fk",
                verification_status="VERIFIED",
                confidence=0.9,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # PostgreSQL partial ON DELETE SET NULL (evidence_id) without deleting citation
        ev1_row = session.get(EvidenceRecord, ev1.evidence_id)
        session.delete(ev1_row)
        session.commit()
        session.expire_all()
        cit_after = session.get(Citation, citation.id)
        assert cit_after is not None
        assert cit_after.evidence_id is None
        assert cit_after.claim_id == claim_cs.id

        # Cascade deletion of Workspace -> Documents, Pages, Claims (including QA_ANSWER), Citations
        ws1_row = session.get(Workspace, ws1.id)
        session.delete(ws1_row)
        session.commit()
        assert session.get(Claim, claim_qa.id) is None
        assert session.get(Citation, citation.id) is None
        assert session.get(Document, doc1.id) is None


def test_pg_e2e_api_upload_dedup_rollback_and_coverage(
    pg_live_env: dict[str, Path | str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Execute end-to-end FastAPI PDF upload, dedup, rollback cleanup, and coverage against live PostgreSQL."""
    from sqlalchemy.ext.asyncio import AsyncSession

    app = create_app()
    pdf_bytes = build_sample_pdf_bytes()
    storage_dir = Path(pg_live_env["storage_dir"])

    with TestClient(app) as client:
        ready = client.get("/api/v1/ready")
        assert ready.status_code == 200
        assert ready.json()["status"] == "ready"
        assert ready.json()["checks"]["database"]["status"] == "ok"

        ws = client.post("/api/v1/workspaces", json={"name": "PG Live E2E WS"})
        assert ws.status_code == 201
        ws_id = ws.json()["id"]

        # Simulated commit failure cleans up storage on live PostgreSQL flow
        orig_commit = AsyncSession.commit
        armed = {"fail": True}

        async def fail_once(self: AsyncSession) -> None:
            if armed["fail"]:
                armed["fail"] = False
                raise IntegrityError("pg rollback test", None, Exception("dup"))
            await orig_commit(self)

        monkeypatch.setattr(AsyncSession, "commit", fail_once)
        r_rollback = client.post(
            "/api/v1/documents/upload",
            data={"workspace_id": ws_id},
            files=[("files", ("rollback.pdf", pdf_bytes, "application/pdf"))],
        )
        assert r_rollback.status_code == 409
        assert [p for p in storage_dir.rglob("*") if p.is_file()] == []

        # Live PDF upload -> 202 PENDING -> background ingestion -> COMPLETED
        up = client.post(
            "/api/v1/documents/upload",
            data={"workspace_id": ws_id},
            files=[("files", ("quarterly.pdf", pdf_bytes, "application/pdf"))],
        )
        assert up.status_code == 202
        item = up.json()["documents"][0]
        assert item["ingestion_status"] == "PENDING"
        doc_id = item["document_id"]
        job_id = item["job_id"]

        # Duplicate rejection (409) & allow_duplicate=true (202)
        dup_409 = client.post(
            "/api/v1/documents/upload",
            data={"workspace_id": ws_id},
            files=[("files", ("quarterly.pdf", pdf_bytes, "application/pdf"))],
        )
        assert dup_409.status_code == 409

        dup_202 = client.post(
            "/api/v1/documents/upload",
            data={"workspace_id": ws_id, "allow_duplicate": "true"},
            files=[("files", ("quarterly_copy.pdf", pdf_bytes, "application/pdf"))],
        )
        assert dup_202.status_code == 202

        job_res = client.get(f"/api/v1/jobs/{job_id}")
        assert job_res.status_code == 200
        assert job_res.json()["status"] == "COMPLETED"
        assert job_res.json()["total_units"] == 2
        assert job_res.json()["processed_units"] == 2

        doc_res = client.get(f"/api/v1/documents/{doc_id}")
        assert doc_res.status_code == 200
        doc_body = doc_res.json()
        assert doc_body["ingestion_status"] == "INDEXED"
        assert doc_body["page_count"] == 2
        assert len(doc_body["pages"]) == 2
        assert doc_body["pages"][0]["rendered_image_url"] == f"/api/v1/documents/{doc_id}/pages/1/image"

        img_res = client.get(doc_body["pages"][0]["rendered_image_url"])
        assert img_res.status_code == 200 and img_res.content.startswith(b"\x89PNG\r\n\x1a\n")

        cov_res = client.get(f"/api/v1/workspaces/{ws_id}/coverage")
        assert cov_res.status_code == 200
        cov = cov_res.json()
        assert cov["total_documents"] == 2
        assert cov["total_pages"] == 4
        assert cov["indexed_pages"] == 4
        assert cov["coverage_percentage"] == 100.0


def test_redis_and_live_celery_worker_dispatch_execution_and_failure(
    pg_live_env: dict[str, Path | str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify live Redis PING, real Celery worker startup, task registration, execution, and failure handling."""
    import importlib
    import redis

    celery_mod = importlib.import_module("app.workers.celery_app")

    # 1. Verify Redis connectivity
    r_client = redis.Redis.from_url(REDIS_VERIFY_URL)
    assert r_client.ping() is True
    r_client.flushdb()

    # Ensure in-process celery_app object points to the host-mapped Redis URLs
    assert celery_mod.celery_app is not None
    celery_mod.celery_app.conf.broker_url = REDIS_VERIFY_URL
    celery_mod.celery_app.conf.result_backend = CELERY_VERIFY_BACKEND_URL

    # 2. Start a real Celery worker subprocess (--pool=solo for Windows)
    worker_env = os.environ.copy()
    worker_env["DATABASE_URL_SYNC"] = str(pg_live_env["pg_sync_url"])
    worker_env["DATABASE_URL"] = str(pg_live_env["pg_async_url"])
    worker_env["STORAGE_BACKEND"] = "local"
    worker_env["LOCAL_STORAGE_PATH"] = str(pg_live_env["storage_dir"])
    worker_env["CELERY_BROKER_URL"] = REDIS_VERIFY_URL
    worker_env["CELERY_RESULT_BACKEND"] = CELERY_VERIFY_BACKEND_URL
    worker_env["EXECUTION_MODE"] = "celery"
    worker_env["INGESTION_BATCH_PAGES"] = "25"

    backend_dir = Path(__file__).resolve().parent.parent
    worker_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "celery",
            "-A",
            "app.workers.celery_app",
            "worker",
            "--pool=solo",
            "--loglevel=info",
            "-n",
            f"verify_worker_{uuid4().hex[:6]}@localhost",
        ],
        cwd=str(backend_dir),
        env=worker_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    try:
        # 3. Wait for live worker readiness and verify task registration
        registered_tasks: list[str] = []
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if worker_proc.poll() is not None:
                out = worker_proc.stdout.read() if worker_proc.stdout else ""
                pytest.fail(f"Celery worker exited prematurely ({worker_proc.returncode}): {out}")
            reg = celery_mod.celery_app.control.inspect(timeout=1.5).registered()
            if reg:
                registered_tasks = [t for tasks in reg.values() for t in tasks]
                if "document_intelligence.ingest_document" in registered_tasks:
                    break
            time.sleep(1.0)

        assert "document_intelligence.ingest_document" in registered_tasks

        # 4. Real upload with EXECUTION_MODE=celery -> Redis -> live Celery worker -> PostgreSQL
        monkeypatch.setenv("EXECUTION_MODE", "celery")
        get_settings.cache_clear()

        app = create_app()
        pdf_bytes = build_sample_pdf_bytes()
        with TestClient(app) as client:
            ws_id = client.post("/api/v1/workspaces", json={"name": "Celery PG Live WS"}).json()["id"]
            up = client.post(
                "/api/v1/documents/upload",
                data={"workspace_id": ws_id},
                files=[("files", ("celery_live.pdf", pdf_bytes, "application/pdf"))],
            )
            assert up.status_code == 202
            item = up.json()["documents"][0]
            job_id = item["job_id"]
            doc_id = item["document_id"]

            # Poll GET /api/v1/jobs/{id} until live Celery worker completes
            job_body: dict[str, object] = {}
            poll_deadline = time.monotonic() + 30.0
            while time.monotonic() < poll_deadline:
                jr = client.get(f"/api/v1/jobs/{job_id}")
                assert jr.status_code == 200
                job_body = jr.json()
                if job_body["status"] in {"COMPLETED", "PARTIAL_SUCCESS", "FAILED"}:
                    break
                time.sleep(0.5)

            assert job_body["status"] == "COMPLETED"
            assert job_body["total_units"] == 2
            assert job_body["processed_units"] == 2

            doc_body = client.get(f"/api/v1/documents/{doc_id}").json()
            assert doc_body["ingestion_status"] == "INDEXED"
            assert doc_body["page_count"] == 2

            # 4b. Live Phase 2A verification: 60-page multi-batch PDF, duplicate delivery, and mid-batch resume
            import pymupdf as fitz
            from app.services.document.storage import LocalStorageBackend, build_safe_storage_key

            large_pdf_doc = fitz.open()
            for p_num in range(1, 61):
                p = large_pdf_doc.new_page()
                p.insert_text((72, 72), f"Live PG Multi-Batch Page {p_num}", fontsize=11)
            large_pdf_bytes = large_pdf_doc.tobytes()
            large_pdf_doc.close()

            up_large = client.post(
                "/api/v1/documents/upload",
                data={"workspace_id": ws_id},
                files=[("files", ("large_60p.pdf", large_pdf_bytes, "application/pdf"))],
            )
            assert up_large.status_code == 202
            large_item = up_large.json()["documents"][0]
            large_job_id = large_item["job_id"]
            large_doc_id = large_item["document_id"]

            large_deadline = time.monotonic() + 45.0
            large_job_body: dict[str, object] = {}
            while time.monotonic() < large_deadline:
                ljr = client.get(f"/api/v1/jobs/{large_job_id}")
                assert ljr.status_code == 200
                large_job_body = ljr.json()
                if large_job_body["status"] in {"COMPLETED", "PARTIAL_SUCCESS", "FAILED"}:
                    break
                time.sleep(0.5)

            assert large_job_body["status"] == "COMPLETED"
            assert large_job_body["total_units"] == 60
            assert large_job_body["processed_units"] == 60

            # Duplicate live Celery delivery must stay idempotent with zero duplicate rows
            dup_res = celery_mod.ingest_document_task.delay(
                large_doc_id, large_job_id, force_ocr=False
            )
            dup_res.get(timeout=20)
            with get_sync_session_factory()() as session:
                pg_pages = session.scalar(
                    select(func.count()).select_from(Page).where(Page.document_id == UUID(large_doc_id))
                )
                pg_covs = session.scalar(
                    select(func.count())
                    .select_from(CoverageRecord)
                    .where(CoverageRecord.document_id == UUID(large_doc_id))
                )
                assert pg_pages == 60
                assert pg_covs == 60

            # Seed partial 25/60 state simulating crash mid-batch and resume via live Celery worker
            resume_doc_id = uuid4()
            resume_job_id = uuid4()
            live_storage = LocalStorageBackend(pg_live_env["storage_dir"])
            resume_uri = live_storage.save_bytes(
                build_safe_storage_key(ws_id, resume_doc_id, "pdf"),
                large_pdf_bytes,
                content_type="application/pdf",
            )
            with get_sync_session_factory()() as session:
                session.add(
                    Document(
                        id=resume_doc_id,
                        workspace_id=UUID(ws_id),
                        filename="resume_60p_live.pdf",
                        mime_type="application/pdf",
                        file_extension="pdf",
                        file_size_bytes=len(large_pdf_bytes),
                        sha256_checksum=uuid4().hex + uuid4().hex,
                        storage_uri=resume_uri,
                        page_count=60,
                        ingestion_status="PROCESSING",
                    )
                )
                session.flush()
                session.add(
                    ProcessingJob(
                        id=resume_job_id,
                        workspace_id=UUID(ws_id),
                        document_id=resume_doc_id,
                        job_type="INGESTION",
                        status="RUNNING",
                        current_stage="PARSING",
                        total_units=60,
                        processed_units=25,
                    )
                )
                for p_idx in range(1, 26):
                    p_id = uuid4()
                    session.add(
                        Page(
                            id=p_id,
                            workspace_id=UUID(ws_id),
                            document_id=resume_doc_id,
                            page_number=p_idx,
                            extraction_method="PYMUPDF",
                            raw_text=f"Seeded prior batch page {p_idx}",
                        )
                    )
                    session.flush()
                    session.add(
                        CoverageRecord(
                            id=uuid4(),
                            workspace_id=UUID(ws_id),
                            document_id=resume_doc_id,
                            page_id=p_id,
                            page_number=p_idx,
                            status="INDEXED",
                            elements_extracted=1,
                            evidence_extracted=0,
                        )
                    )
                session.commit()

            resume_res = celery_mod.ingest_document_task.delay(
                str(resume_doc_id), str(resume_job_id), force_ocr=False
            )
            resume_res.get(timeout=45)
            with get_sync_session_factory()() as session:
                r_job = session.get(ProcessingJob, resume_job_id)
                r_doc = session.get(Document, resume_doc_id)
                r_pages = list(
                    session.scalars(select(Page).where(Page.document_id == resume_doc_id)).all()
                )
                assert r_job is not None and r_job.status == "COMPLETED"
                assert r_doc is not None and r_doc.ingestion_status == "INDEXED"
                assert len(r_pages) == 60
                assert any(
                    p.page_number == 1 and p.raw_text == "Seeded prior batch page 1"
                    for p in r_pages
                )

        # 5. Task failure handling through Redis + live worker (missing storage object -> FAILED persisted)
        with get_sync_session_factory()() as session:
            missing_doc = Document(
                id=uuid4(),
                workspace_id=UUID(ws_id),
                filename="missing.pdf",
                mime_type="application/pdf",
                file_extension="pdf",
                file_size_bytes=42,
                sha256_checksum="f" * 64,
                storage_uri="local://workspaces/missing/original.pdf",
                page_count=0,
                ingestion_status="PENDING",
            )
            missing_job = ProcessingJob(
                id=uuid4(),
                workspace_id=UUID(ws_id),
                document_id=missing_doc.id,
                job_type="INGESTION",
                status="QUEUED",
                current_stage="UPLOADED",
            )
            session.add_all([missing_doc, missing_job])
            session.commit()
            missing_doc_id = missing_doc.id
            missing_job_id = missing_job.id

        res_missing = celery_mod.ingest_document_task.delay(
            str(missing_doc_id), str(missing_job_id), force_ocr=False
        )
        res_missing.get(timeout=20)

        with get_sync_session_factory()() as session:
            persisted_job = session.get(ProcessingJob, missing_job_id)
            persisted_doc = session.get(Document, missing_doc_id)
            assert persisted_job is not None and persisted_job.status == "FAILED"
            assert persisted_job.error_details is not None
            assert persisted_job.error_details.get("error_type") == "FileNotFoundError"
            assert persisted_doc is not None and persisted_doc.ingestion_status == "FAILED"

        # Unhandled exception failure in worker (nonexistent job UUID -> Celery FAILURE state)
        res_nonexistent = celery_mod.ingest_document_task.delay(
            str(uuid4()), str(uuid4()), force_ocr=False
        )
        with pytest.raises(ValueError):
            res_nonexistent.get(timeout=20)
        assert res_nonexistent.state == "FAILURE"
    finally:
        worker_proc.terminate()
        try:
            worker_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            worker_proc.kill()
            worker_proc.wait(timeout=5)
        if worker_proc.stdout is not None:
            worker_proc.stdout.close()
