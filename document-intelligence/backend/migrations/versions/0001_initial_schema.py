"""Initial schema for all 14 core entities, pgvector, FTS, and provenance constraints.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-16 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_postgresql() -> bool:
    return op.get_context().dialect.name == "postgresql"


def _uuid_type() -> sa.types.TypeEngine:
    if _is_postgresql():
        return postgresql.UUID(as_uuid=True)
    return sa.CHAR(36)


def _jsonb_type() -> sa.types.TypeEngine:
    if _is_postgresql():
        return postgresql.JSONB(astext_type=sa.Text())
    return sa.JSON()


def _uuid_array_type() -> sa.types.TypeEngine:
    if _is_postgresql():
        return postgresql.ARRAY(postgresql.UUID(as_uuid=True))
    return sa.JSON()


def _vector_type(dim: int = 768) -> sa.types.TypeEngine:
    if _is_postgresql():
        from pgvector.sqlalchemy import Vector

        return Vector(dim)
    return sa.JSON()


def _tsvector_type() -> sa.types.TypeEngine:
    if _is_postgresql():
        return postgresql.TSVECTOR()
    return sa.Text()


def upgrade() -> None:
    is_pg = _is_postgresql()

    if is_pg:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    now_default = sa.text("NOW()") if is_pg else sa.text("CURRENT_TIMESTAMP")
    empty_json_default = sa.text("'{}'::jsonb") if is_pg else sa.text("'{}'")
    empty_uuid_array_default = sa.text("'{}'::uuid[]") if is_pg else sa.text("'[]'")
    false_default = sa.text("false") if is_pg else sa.text("0")

    # 1. workspaces
    op.create_table(
        "workspaces",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="ACTIVE"),
        sa.Column("config", _jsonb_type(), nullable=False, server_default=empty_json_default),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.PrimaryKeyConstraint("id", name="pk_workspaces"),
        sa.CheckConstraint("status IN ('ACTIVE', 'ARCHIVED')", name="ck_workspaces_status"),
    )

    # 2. documents
    op.create_table(
        "documents",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("filename", sa.String(length=512), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("file_extension", sa.String(length=16), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256_checksum", sa.String(length=64), nullable=False),
        sa.Column("is_duplicate", sa.Boolean(), nullable=False, server_default=false_default),
        sa.Column("storage_uri", sa.Text(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ingestion_status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("metadata", _jsonb_type(), nullable=False, server_default=empty_json_default),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
            name="fk_documents_workspace",
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_documents_workspace_id_id"),
        sa.CheckConstraint(
            "ingestion_status IN ('PENDING', 'PROCESSING', 'INDEXED', 'PARTIAL_SUCCESS', 'FAILED')",
            name="ck_documents_ingestion_status",
        ),
        sa.CheckConstraint("file_size_bytes >= 0", name="ck_documents_file_size_nonneg"),
        sa.CheckConstraint("page_count >= 0", name="ck_documents_page_count_nonneg"),
    )
    op.create_index(
        "ix_documents_workspace_created_at",
        "documents",
        ["workspace_id", sa.text("created_at DESC")] if is_pg else ["workspace_id", "created_at"],
    )
    op.create_index(
        "ix_documents_workspace_sha256",
        "documents",
        ["workspace_id", "sha256_checksum"],
    )
    op.create_index(
        "uq_documents_workspace_sha256_primary",
        "documents",
        ["workspace_id", "sha256_checksum"],
        unique=True,
        postgresql_where=sa.text("is_duplicate = false"),
        sqlite_where=sa.text("is_duplicate = 0"),
    )

    # 3. pages
    op.create_table(
        "pages",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("document_id", _uuid_type(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("sheet_name", sa.String(length=255), nullable=True),
        sa.Column("extraction_method", sa.String(length=32), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("width", sa.Float(), nullable=True),
        sa.Column("height", sa.Float(), nullable=True),
        sa.Column("rendered_image_uri", sa.Text(), nullable=True),
        sa.Column("ocr_confidence", sa.Float(), nullable=True),
        sa.Column("metadata", _jsonb_type(), nullable=False, server_default=empty_json_default),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.PrimaryKeyConstraint("id", name="pk_pages"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
            name="fk_pages_workspace",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_pages_ws_document",
        ),
        sa.UniqueConstraint("document_id", "page_number", name="uq_pages_document_page_number"),
        sa.UniqueConstraint(
            "workspace_id",
            "document_id",
            "id",
            "page_number",
            name="uq_pages_provenance",
        ),
        sa.CheckConstraint("page_number >= 1", name="ck_pages_page_number_ge_1"),
        sa.CheckConstraint(
            "extraction_method IN ('PYMUPDF', 'DOCLING', 'PADDLEOCR', 'OPENPYXL', 'CSV_TEXT', 'HYBRID')",
            name="ck_pages_extraction_method",
        ),
        sa.CheckConstraint(
            "ocr_confidence IS NULL OR (ocr_confidence >= 0.0 AND ocr_confidence <= 1.0)",
            name="ck_pages_ocr_confidence_range",
        ),
    )
    op.create_index("ix_pages_workspace_document", "pages", ["workspace_id", "document_id"])

    # 4. document_elements
    op.create_table(
        "document_elements",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("document_id", _uuid_type(), nullable=False),
        sa.Column("page_id", _uuid_type(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("element_index", sa.Integer(), nullable=False),
        sa.Column("element_type", sa.String(length=32), nullable=False),
        sa.Column("content_text", sa.Text(), nullable=False),
        sa.Column("bbox", _jsonb_type(), nullable=True),
        sa.Column("spreadsheet_ref", _jsonb_type(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("metadata", _jsonb_type(), nullable=False, server_default=empty_json_default),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.PrimaryKeyConstraint("id", name="pk_document_elements"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id", "page_id", "page_number"],
            ["pages.workspace_id", "pages.document_id", "pages.id", "pages.page_number"],
            ondelete="CASCADE",
            name="fk_elements_page_provenance",
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "document_id",
            "page_id",
            "page_number",
            "id",
            name="uq_elements_provenance",
        ),
        sa.CheckConstraint("page_number >= 1", name="ck_elements_page_number_ge_1"),
        sa.CheckConstraint("element_index >= 0", name="ck_elements_element_index_ge_0"),
        sa.CheckConstraint(
            "element_type IN ('heading', 'paragraph', 'table', 'table_cell', 'list_item', 'ocr_block', 'spreadsheet_row', 'caption')",
            name="ck_elements_element_type",
        ),
        sa.CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name="ck_elements_confidence_range",
        ),
    )
    op.create_index(
        "ix_elements_page_element_index", "document_elements", ["page_id", "element_index"]
    )
    op.create_index(
        "ix_elements_ws_doc_page_num",
        "document_elements",
        ["workspace_id", "document_id", "page_number"],
    )
    if is_pg:
        op.create_index(
            "ix_elements_spreadsheet_ref_gin",
            "document_elements",
            ["spreadsheet_ref"],
            postgresql_using="gin",
        )

    # 5. chunks
    op.create_table(
        "chunks",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("document_id", _uuid_type(), nullable=False),
        sa.Column("page_id", _uuid_type(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column(
            "element_ids",
            _uuid_array_type(),
            nullable=False,
            server_default=empty_uuid_array_default,
        ),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column(
            "fts_vector",
            _tsvector_type(),
            sa.Computed("to_tsvector('english', content)", persisted=True) if is_pg else None,
            nullable=True,
        ),
        sa.Column("metadata", _jsonb_type(), nullable=False, server_default=empty_json_default),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.PrimaryKeyConstraint("id", name="pk_chunks"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id", "page_id", "page_number"],
            ["pages.workspace_id", "pages.document_id", "pages.id", "pages.page_number"],
            ondelete="CASCADE",
            name="fk_chunks_page_provenance",
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_chunks_ws_id"),
        sa.CheckConstraint("page_number >= 1", name="ck_chunks_page_number_ge_1"),
        sa.CheckConstraint("chunk_index >= 0", name="ck_chunks_chunk_index_ge_0"),
        sa.CheckConstraint("token_count >= 0", name="ck_chunks_token_count_nonneg"),
    )
    op.create_index(
        "ix_chunks_ws_doc_page_num", "chunks", ["workspace_id", "document_id", "page_number"]
    )
    if is_pg:
        op.create_index(
            "ix_chunks_fts_vector_gin",
            "chunks",
            ["fts_vector"],
            postgresql_using="gin",
        )

    # 6. evidence_records (14-field Evidence Record Contract + page_id + created_at)
    op.create_table(
        "evidence_records",
        sa.Column("evidence_id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("document_id", _uuid_type(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("element_id", _uuid_type(), nullable=False),
        sa.Column("element_type", sa.String(length=32), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("predicate", sa.String(length=255), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("unit", sa.String(length=64), nullable=True),
        sa.Column("reporting_period", sa.String(length=128), nullable=True),
        sa.Column("exact_source_text", sa.Text(), nullable=False),
        sa.Column("extraction_confidence", sa.Float(), nullable=False),
        sa.Column("metadata", _jsonb_type(), nullable=False, server_default=empty_json_default),
        sa.Column("page_id", _uuid_type(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.PrimaryKeyConstraint("evidence_id", name="pk_evidence_records"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id", "page_id", "page_number", "element_id"],
            [
                "document_elements.workspace_id",
                "document_elements.document_id",
                "document_elements.page_id",
                "document_elements.page_number",
                "document_elements.id",
            ],
            ondelete="CASCADE",
            name="fk_evidence_element_provenance",
        ),
        sa.UniqueConstraint("workspace_id", "evidence_id", name="uq_evidence_ws_id"),
        sa.UniqueConstraint(
            "workspace_id",
            "document_id",
            "page_id",
            "page_number",
            "evidence_id",
            name="uq_evidence_provenance",
        ),
        sa.CheckConstraint("page_number >= 1", name="ck_evidence_page_number_ge_1"),
        sa.CheckConstraint(
            "element_type IN ('heading', 'paragraph', 'table', 'table_cell', 'list_item', 'ocr_block', 'spreadsheet_row', 'caption')",
            name="ck_evidence_element_type",
        ),
        sa.CheckConstraint(
            "extraction_confidence >= 0.0 AND extraction_confidence <= 1.0",
            name="ck_evidence_confidence_range",
        ),
    )
    op.create_index(
        "ix_evidence_ws_subject_predicate",
        "evidence_records",
        ["workspace_id", "subject", "predicate"],
    )
    op.create_index(
        "ix_evidence_ws_doc_page_num",
        "evidence_records",
        ["workspace_id", "document_id", "page_number"],
    )
    if is_pg:
        op.create_index(
            "ix_evidence_metadata_gin",
            "evidence_records",
            ["metadata"],
            postgresql_using="gin",
        )
        op.execute(
            "CREATE INDEX ix_evidence_fts_gin ON evidence_records "
            "USING gin (to_tsvector('english', subject || ' ' || predicate || ' ' || value || ' ' || exact_source_text))"
        )

    # 7. embeddings
    op.create_table(
        "embeddings",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("chunk_id", _uuid_type(), nullable=True),
        sa.Column("evidence_id", _uuid_type(), nullable=True),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("embedding", _vector_type(768), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.PrimaryKeyConstraint("id", name="pk_embeddings"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
            name="fk_embeddings_workspace",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "chunk_id"],
            ["chunks.workspace_id", "chunks.id"],
            ondelete="CASCADE",
            name="fk_embeddings_ws_chunk",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "evidence_id"],
            ["evidence_records.workspace_id", "evidence_records.evidence_id"],
            ondelete="CASCADE",
            name="fk_embeddings_ws_evidence",
        ),
        sa.CheckConstraint(
            "target_type IN ('CHUNK', 'EVIDENCE')", name="ck_embeddings_target_type"
        ),
        sa.CheckConstraint(
            "(chunk_id IS NOT NULL AND evidence_id IS NULL) OR (chunk_id IS NULL AND evidence_id IS NOT NULL)",
            name="ck_embeddings_exactly_one_target",
        ),
    )
    op.create_index("ix_embeddings_ws_target_type", "embeddings", ["workspace_id", "target_type"])
    if is_pg:
        op.execute(
            "CREATE INDEX ix_embeddings_embedding_hnsw ON embeddings "
            "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
        )

    # 8. processing_jobs
    op.create_table(
        "processing_jobs",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("document_id", _uuid_type(), nullable=True),
        sa.Column("job_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="QUEUED"),
        sa.Column("current_stage", sa.String(length=64), nullable=False, server_default="QUEUED"),
        sa.Column("progress_percent", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("total_units", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("processed_units", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_units", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("celery_task_id", sa.String(length=128), nullable=True),
        sa.Column("error_details", _jsonb_type(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.PrimaryKeyConstraint("id", name="pk_processing_jobs"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
            name="fk_jobs_workspace",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_jobs_ws_document",
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_processing_jobs_ws_id"),
        sa.CheckConstraint(
            "job_type IN ('INGESTION', 'SUMMARIZATION', 'CONFLICT_SCAN', 'EVALUATION')",
            name="ck_jobs_job_type",
        ),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'PARTIAL_SUCCESS', 'COMPLETED', 'FAILED', 'CANCELLED')",
            name="ck_jobs_status",
        ),
        sa.CheckConstraint(
            "current_stage IN ('QUEUED', 'UPLOADED', 'PARSING', 'OCR', 'EVIDENCE_EXTRACTION', 'INDEXING', 'SUMMARIZING', 'VERIFYING', 'DONE')",
            name="ck_jobs_current_stage",
        ),
        sa.CheckConstraint(
            "progress_percent >= 0.0 AND progress_percent <= 100.0",
            name="ck_jobs_progress_range",
        ),
        sa.CheckConstraint("total_units >= 0", name="ck_jobs_total_units_nonneg"),
        sa.CheckConstraint("processed_units >= 0", name="ck_jobs_processed_units_nonneg"),
        sa.CheckConstraint("failed_units >= 0", name="ck_jobs_failed_units_nonneg"),
    )
    op.create_index(
        "ix_processing_jobs_ws_created_at",
        "processing_jobs",
        ["workspace_id", sa.text("created_at DESC")] if is_pg else ["workspace_id", "created_at"],
    )
    op.create_index("ix_processing_jobs_status", "processing_jobs", ["status"])

    # 9. collection_summaries
    collection_summary_args: list[sa.SchemaItem] = [
        sa.PrimaryKeyConstraint("id", name="pk_collection_summaries"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
            name="fk_collection_summaries_workspace",
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_collection_summaries_ws_id"),
        sa.CheckConstraint(
            "verification_status IN ('PENDING', 'VERIFIED', 'PARTIAL', 'FAILED')",
            name="ck_collection_summaries_verification_status",
        ),
    ]
    if not is_pg:
        collection_summary_args.append(
            sa.ForeignKeyConstraint(
                ["job_id"],
                ["processing_jobs.id"],
                ondelete="SET NULL",
                name="fk_collection_summaries_job",
            )
        )

    op.create_table(
        "collection_summaries",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("job_id", _uuid_type(), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("summary_text", sa.Text(), nullable=False),
        sa.Column(
            "structured_payload", _jsonb_type(), nullable=False, server_default=empty_json_default
        ),
        sa.Column(
            "coverage_manifest", _jsonb_type(), nullable=False, server_default=empty_json_default
        ),
        sa.Column(
            "verification_status", sa.String(length=32), nullable=False, server_default="PENDING"
        ),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        *collection_summary_args,
    )
    if is_pg:
        op.execute(
            "ALTER TABLE collection_summaries "
            "ADD CONSTRAINT fk_collection_summaries_ws_job "
            "FOREIGN KEY (workspace_id, job_id) "
            "REFERENCES processing_jobs (workspace_id, id) "
            "ON DELETE SET NULL (job_id)"
        )
    else:
        op.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_collection_summaries_job_ws_insert
            BEFORE INSERT ON collection_summaries
            WHEN NEW.job_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM processing_jobs pj
                  WHERE pj.id = NEW.job_id AND pj.workspace_id = NEW.workspace_id
              )
            BEGIN
                SELECT RAISE(ABORT, 'collection_summary job_id workspace mismatch');
            END;
            """
        )
        op.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_collection_summaries_job_ws_update
            BEFORE UPDATE ON collection_summaries
            WHEN NEW.job_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM processing_jobs pj
                  WHERE pj.id = NEW.job_id AND pj.workspace_id = NEW.workspace_id
              )
            BEGIN
                SELECT RAISE(ABORT, 'collection_summary job_id workspace mismatch');
            END;
            """
        )

    # 10. document_summaries
    doc_summary_args: list[sa.SchemaItem] = [
        sa.PrimaryKeyConstraint("id", name="pk_document_summaries"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_doc_summaries_ws_document",
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_doc_summaries_ws_id"),
        sa.CheckConstraint("summary_level IN (1, 2)", name="ck_doc_summaries_level"),
        sa.CheckConstraint(
            "verification_status IN ('PENDING', 'VERIFIED', 'PARTIAL', 'FAILED')",
            name="ck_doc_summaries_verification_status",
        ),
    ]
    if not is_pg:
        doc_summary_args.append(
            sa.ForeignKeyConstraint(
                ["collection_summary_id"],
                ["collection_summaries.id"],
                ondelete="SET NULL",
                name="fk_doc_summaries_collection_summary",
            )
        )

    op.create_table(
        "document_summaries",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("document_id", _uuid_type(), nullable=False),
        sa.Column("collection_summary_id", _uuid_type(), nullable=True),
        sa.Column("summary_level", sa.Integer(), nullable=False),
        sa.Column("page_range_start", sa.Integer(), nullable=True),
        sa.Column("page_range_end", sa.Integer(), nullable=True),
        sa.Column("summary_text", sa.Text(), nullable=False),
        sa.Column(
            "structured_payload", _jsonb_type(), nullable=False, server_default=empty_json_default
        ),
        sa.Column(
            "coverage_stats", _jsonb_type(), nullable=False, server_default=empty_json_default
        ),
        sa.Column(
            "verification_status", sa.String(length=32), nullable=False, server_default="PENDING"
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        *doc_summary_args,
    )
    if is_pg:
        op.execute(
            "ALTER TABLE document_summaries "
            "ADD CONSTRAINT fk_doc_summaries_ws_collection_summary "
            "FOREIGN KEY (workspace_id, collection_summary_id) "
            "REFERENCES collection_summaries (workspace_id, id) "
            "ON DELETE SET NULL (collection_summary_id)"
        )
    else:
        op.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_doc_summaries_collection_ws_insert
            BEFORE INSERT ON document_summaries
            WHEN NEW.collection_summary_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM collection_summaries cs
                  WHERE cs.id = NEW.collection_summary_id AND cs.workspace_id = NEW.workspace_id
              )
            BEGIN
                SELECT RAISE(ABORT, 'collection_summary_id workspace mismatch');
            END;
            """
        )
        op.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_doc_summaries_collection_ws_update
            BEFORE UPDATE ON document_summaries
            WHEN NEW.collection_summary_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM collection_summaries cs
                  WHERE cs.id = NEW.collection_summary_id AND cs.workspace_id = NEW.workspace_id
              )
            BEGIN
                SELECT RAISE(ABORT, 'collection_summary_id workspace mismatch');
            END;
            """
        )

    # 11. claims
    op.create_table(
        "claims",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_id", _uuid_type(), nullable=False),
        sa.Column("collection_summary_id", _uuid_type(), nullable=True),
        sa.Column("document_summary_id", _uuid_type(), nullable=True),
        sa.Column("claim_index", sa.Integer(), nullable=False),
        sa.Column("claim_text", sa.Text(), nullable=False),
        sa.Column("verification_status", sa.String(length=32), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("verifier_notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.PrimaryKeyConstraint("id", name="pk_claims"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
            name="fk_claims_workspace",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "collection_summary_id"],
            ["collection_summaries.workspace_id", "collection_summaries.id"],
            ondelete="CASCADE",
            name="fk_claims_collection_summary",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_summary_id"],
            ["document_summaries.workspace_id", "document_summaries.id"],
            ondelete="CASCADE",
            name="fk_claims_document_summary",
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_claims_ws_id"),
        sa.CheckConstraint(
            "source_type IN ('COLLECTION_SUMMARY', 'DOCUMENT_SUMMARY', 'QA_ANSWER')",
            name="ck_claims_source_type",
        ),
        sa.CheckConstraint(
            "(source_type = 'COLLECTION_SUMMARY' AND collection_summary_id IS NOT NULL AND collection_summary_id = source_id AND document_summary_id IS NULL) "
            "OR (source_type = 'DOCUMENT_SUMMARY' AND document_summary_id IS NOT NULL AND document_summary_id = source_id AND collection_summary_id IS NULL) "
            "OR (source_type = 'QA_ANSWER' AND collection_summary_id IS NULL AND document_summary_id IS NULL)",
            name="ck_claims_polymorphic_parent",
        ),
        sa.CheckConstraint(
            "verification_status IN ('VERIFIED', 'PARTIALLY_SUPPORTED', 'UNSUPPORTED', 'CONFLICTING')",
            name="ck_claims_verification_status",
        ),
        sa.CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name="ck_claims_confidence_range",
        ),
    )
    op.create_index(
        "ix_claims_ws_source", "claims", ["workspace_id", "source_type", "source_id"]
    )

    # 12. citations
    citation_args: list[sa.SchemaItem] = [
        sa.PrimaryKeyConstraint("id", name="pk_citations"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "claim_id"],
            ["claims.workspace_id", "claims.id"],
            ondelete="CASCADE",
            name="fk_citations_ws_claim",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id", "page_id", "page_number"],
            ["pages.workspace_id", "pages.document_id", "pages.id", "pages.page_number"],
            ondelete="CASCADE",
            name="fk_citations_page_provenance",
        ),
        sa.CheckConstraint("page_number >= 1", name="ck_citations_page_number_ge_1"),
        sa.CheckConstraint(
            "support_score >= 0.0 AND support_score <= 1.0",
            name="ck_citations_support_score_range",
        ),
    ]
    if not is_pg:
        citation_args.extend(
            [
                sa.ForeignKeyConstraint(
                    ["element_id"],
                    ["document_elements.id"],
                    ondelete="SET NULL",
                    name="fk_citations_element",
                ),
                sa.ForeignKeyConstraint(
                    ["evidence_id"],
                    ["evidence_records.evidence_id"],
                    ondelete="SET NULL",
                    name="fk_citations_evidence",
                ),
            ]
        )

    op.create_table(
        "citations",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("claim_id", _uuid_type(), nullable=False),
        sa.Column("evidence_id", _uuid_type(), nullable=True),
        sa.Column("document_id", _uuid_type(), nullable=False),
        sa.Column("page_id", _uuid_type(), nullable=False),
        sa.Column("element_id", _uuid_type(), nullable=True),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("quoted_text", sa.Text(), nullable=False),
        sa.Column(
            "location_metadata", _jsonb_type(), nullable=False, server_default=empty_json_default
        ),
        sa.Column("support_score", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        *citation_args,
    )
    op.create_index("ix_citations_claim_id", "citations", ["claim_id"])
    op.create_index("ix_citations_document_page", "citations", ["document_id", "page_number"])
    if is_pg:
        op.execute(
            "ALTER TABLE citations "
            "ADD CONSTRAINT fk_citations_element_provenance "
            "FOREIGN KEY (workspace_id, document_id, page_id, page_number, element_id) "
            "REFERENCES document_elements (workspace_id, document_id, page_id, page_number, id) "
            "ON DELETE SET NULL (element_id)"
        )
        op.execute(
            "ALTER TABLE citations "
            "ADD CONSTRAINT fk_citations_evidence_provenance "
            "FOREIGN KEY (workspace_id, document_id, page_id, page_number, evidence_id) "
            "REFERENCES evidence_records (workspace_id, document_id, page_id, page_number, evidence_id) "
            "ON DELETE SET NULL (evidence_id)"
        )
    else:
        op.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_citations_element_provenance_insert
            BEFORE INSERT ON citations
            WHEN NEW.element_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM document_elements de
                  WHERE de.id = NEW.element_id
                    AND de.workspace_id = NEW.workspace_id
                    AND de.document_id = NEW.document_id
                    AND de.page_id = NEW.page_id
                    AND de.page_number = NEW.page_number
              )
            BEGIN
                SELECT RAISE(ABORT, 'citation element_id provenance mismatch');
            END;
            """
        )
        op.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_citations_element_provenance_update
            BEFORE UPDATE ON citations
            WHEN NEW.element_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM document_elements de
                  WHERE de.id = NEW.element_id
                    AND de.workspace_id = NEW.workspace_id
                    AND de.document_id = NEW.document_id
                    AND de.page_id = NEW.page_id
                    AND de.page_number = NEW.page_number
              )
            BEGIN
                SELECT RAISE(ABORT, 'citation element_id provenance mismatch');
            END;
            """
        )
        op.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_citations_evidence_provenance_insert
            BEFORE INSERT ON citations
            WHEN NEW.evidence_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM evidence_records er
                  WHERE er.evidence_id = NEW.evidence_id
                    AND er.workspace_id = NEW.workspace_id
                    AND er.document_id = NEW.document_id
                    AND er.page_id = NEW.page_id
                    AND er.page_number = NEW.page_number
              )
            BEGIN
                SELECT RAISE(ABORT, 'citation evidence_id provenance mismatch');
            END;
            """
        )
        op.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_citations_evidence_provenance_update
            BEFORE UPDATE ON citations
            WHEN NEW.evidence_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM evidence_records er
                  WHERE er.evidence_id = NEW.evidence_id
                    AND er.workspace_id = NEW.workspace_id
                    AND er.document_id = NEW.document_id
                    AND er.page_id = NEW.page_id
                    AND er.page_number = NEW.page_number
              )
            BEGIN
                SELECT RAISE(ABORT, 'citation evidence_id provenance mismatch');
            END;
            """
        )

    # 13. conflicts
    op.create_table(
        "conflicts",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("evidence_a_id", _uuid_type(), nullable=False),
        sa.Column("evidence_b_id", _uuid_type(), nullable=False),
        sa.Column("conflict_type", sa.String(length=64), nullable=False),
        sa.Column("detection_method", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("resolution_status", sa.String(length=32), nullable=False, server_default="OPEN"),
        sa.Column("metadata", _jsonb_type(), nullable=False, server_default=empty_json_default),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.PrimaryKeyConstraint("id", name="pk_conflicts"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
            name="fk_conflicts_workspace",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "evidence_a_id"],
            ["evidence_records.workspace_id", "evidence_records.evidence_id"],
            ondelete="CASCADE",
            name="fk_conflicts_evidence_a",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "evidence_b_id"],
            ["evidence_records.workspace_id", "evidence_records.evidence_id"],
            ondelete="CASCADE",
            name="fk_conflicts_evidence_b",
        ),
        sa.CheckConstraint("evidence_a_id <> evidence_b_id", name="ck_conflicts_distinct_evidence"),
        sa.CheckConstraint(
            "conflict_type IN ('NUMERIC_MISMATCH', 'TEMPORAL_MISMATCH', 'POLICY_CONTRADICTION', 'ENTITY_DISCREPANCY')",
            name="ck_conflicts_type",
        ),
        sa.CheckConstraint(
            "detection_method IN ('DETERMINISTIC', 'LLM_SEMANTIC', 'HYBRID')",
            name="ck_conflicts_detection_method",
        ),
        sa.CheckConstraint(
            "severity IN ('CRITICAL', 'HIGH', 'MEDIUM', 'LOW')",
            name="ck_conflicts_severity",
        ),
        sa.CheckConstraint(
            "resolution_status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED_EXPLAINED')",
            name="ck_conflicts_resolution_status",
        ),
    )
    op.create_index(
        "ix_conflicts_ws_severity_status",
        "conflicts",
        ["workspace_id", "severity", "resolution_status"],
    )

    # 14. coverage_records
    op.create_table(
        "coverage_records",
        sa.Column("id", _uuid_type(), nullable=False),
        sa.Column("workspace_id", _uuid_type(), nullable=False),
        sa.Column("document_id", _uuid_type(), nullable=False),
        sa.Column("page_id", _uuid_type(), nullable=True),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("sheet_name", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("elements_extracted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("evidence_extracted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_reason", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=now_default),
        sa.PrimaryKeyConstraint("id", name="pk_coverage_records"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_coverage_ws_document",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id", "page_id", "page_number"],
            ["pages.workspace_id", "pages.document_id", "pages.id", "pages.page_number"],
            ondelete="CASCADE",
            name="fk_coverage_page_provenance",
        ),
        sa.UniqueConstraint(
            "document_id", "page_number", name="uq_coverage_document_page_number"
        ),
        sa.CheckConstraint("page_number >= 1", name="ck_coverage_page_number_ge_1"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'INDEXED', 'OCR_APPLIED', 'SKIPPED', 'FAILED')",
            name="ck_coverage_status",
        ),
        sa.CheckConstraint("elements_extracted >= 0", name="ck_coverage_elements_nonneg"),
        sa.CheckConstraint("evidence_extracted >= 0", name="ck_coverage_evidence_nonneg"),
    )
    op.create_index("ix_coverage_ws_status", "coverage_records", ["workspace_id", "status"])


def downgrade() -> None:
    is_pg = _is_postgresql()

    op.drop_table("coverage_records")
    op.drop_table("conflicts")

    if not is_pg:
        op.execute("DROP TRIGGER IF EXISTS trg_citations_element_provenance_insert;")
        op.execute("DROP TRIGGER IF EXISTS trg_citations_element_provenance_update;")
        op.execute("DROP TRIGGER IF EXISTS trg_citations_evidence_provenance_insert;")
        op.execute("DROP TRIGGER IF EXISTS trg_citations_evidence_provenance_update;")
    op.drop_table("citations")

    op.drop_table("claims")

    if not is_pg:
        op.execute("DROP TRIGGER IF EXISTS trg_doc_summaries_collection_ws_insert;")
        op.execute("DROP TRIGGER IF EXISTS trg_doc_summaries_collection_ws_update;")
    op.drop_table("document_summaries")

    if not is_pg:
        op.execute("DROP TRIGGER IF EXISTS trg_collection_summaries_job_ws_insert;")
        op.execute("DROP TRIGGER IF EXISTS trg_collection_summaries_job_ws_update;")
    op.drop_table("collection_summaries")
    op.drop_table("processing_jobs")
    op.drop_table("embeddings")
    op.drop_table("evidence_records")
    op.drop_table("chunks")
    op.drop_table("document_elements")
    op.drop_table("pages")
    op.drop_table("documents")
    op.drop_table("workspaces")
