"""SQLAlchemy 2.0 ORM definitions for all 14 core entities."""

from datetime import datetime
from typing import Any
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DDL,
    DateTime,
    FetchedValue,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import (
    PortableJSONB,
    PortableTSVector,
    PortableUUID,
    PortableUUIDArray,
    PortableVector,
    ensure_sqlite_pages_fts,
)
from app.models.base import Base, utc_now


class Workspace(Base):
    """Logical isolation boundary for a document collection, configuration, and outputs."""

    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text(), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="ACTIVE", server_default="ACTIVE"
    )
    config: Mapped[dict[str, Any]] = mapped_column(
        PortableJSONB(), nullable=False, default=dict, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    __table_args__ = (
        CheckConstraint("status IN ('ACTIVE', 'ARCHIVED')", name="ck_workspaces_status"),
    )

    documents: Mapped[list["Document"]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    processing_jobs: Mapped[list["ProcessingJob"]] = relationship(
        back_populates="workspace",
        foreign_keys="[ProcessingJob.workspace_id]",
        cascade="all, delete-orphan",
    )
    collection_summaries: Mapped[list["CollectionSummary"]] = relationship(
        back_populates="workspace",
        foreign_keys="[CollectionSummary.workspace_id]",
        cascade="all, delete-orphan",
    )
    claims: Mapped[list["Claim"]] = relationship(
        back_populates="workspace",
        foreign_keys="[Claim.workspace_id]",
        cascade="all, delete-orphan",
        overlaps="collection_summary,document_summary",
    )
    conflicts: Mapped[list["Conflict"]] = relationship(
        back_populates="workspace",
        foreign_keys="[Conflict.workspace_id]",
        cascade="all, delete-orphan",
    )


class Document(Base):
    """Uploaded source file with storage URI, checksum, and ingestion status."""

    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PortableUUID(),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_extension: Mapped[str] = mapped_column(String(16), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    is_duplicate: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=text("false")
    )
    storage_uri: Mapped[str] = mapped_column(Text(), nullable=False)
    page_count: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    ingestion_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="PENDING", server_default="PENDING"
    )
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        PortableJSONB(),
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_documents_workspace_id_id"),
        Index("ix_documents_workspace_created_at", "workspace_id", "created_at"),
        Index("ix_documents_workspace_sha256", "workspace_id", "sha256_checksum"),
        Index(
            "uq_documents_workspace_sha256_primary",
            "workspace_id",
            "sha256_checksum",
            unique=True,
            postgresql_where=text("is_duplicate = false"),
            sqlite_where=text("is_duplicate = 0"),
        ),
        CheckConstraint(
            "ingestion_status IN ('PENDING', 'PROCESSING', 'INDEXED', 'PARTIAL_SUCCESS', 'FAILED')",
            name="ck_documents_ingestion_status",
        ),
        CheckConstraint("file_size_bytes >= 0", name="ck_documents_file_size_nonneg"),
        CheckConstraint("page_count >= 0", name="ck_documents_page_count_nonneg"),
    )

    workspace: Mapped["Workspace"] = relationship(back_populates="documents")
    pages: Mapped[list["Page"]] = relationship(
        back_populates="document",
        foreign_keys="[Page.workspace_id, Page.document_id]",
        cascade="all, delete-orphan",
    )
    document_summaries: Mapped[list["DocumentSummary"]] = relationship(
        back_populates="document",
        foreign_keys="[DocumentSummary.workspace_id, DocumentSummary.document_id]",
        cascade="all, delete-orphan",
    )
    processing_jobs: Mapped[list["ProcessingJob"]] = relationship(
        back_populates="document",
        foreign_keys="[ProcessingJob.workspace_id, ProcessingJob.document_id]",
        cascade="all, delete-orphan",
        overlaps="processing_jobs,workspace",
    )
    coverage_records: Mapped[list["CoverageRecord"]] = relationship(
        back_populates="document",
        foreign_keys="[CoverageRecord.workspace_id, CoverageRecord.document_id]",
        cascade="all, delete-orphan",
    )
    ai_remote_files: Mapped[list["AIRemoteFile"]] = relationship(
        back_populates="document",
        foreign_keys="[AIRemoteFile.document_id]",
        cascade="all, delete-orphan",
    )


class Page(Base):
    """Normalized page or logical spreadsheet sheet with OCR metadata and rendered image URI."""

    __tablename__ = "pages"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    page_number: Mapped[int] = mapped_column(Integer(), nullable=False)
    sheet_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    extraction_method: Mapped[str] = mapped_column(String(32), nullable=False)
    raw_text: Mapped[str] = mapped_column(
        Text(), nullable=False, default="", server_default=""
    )
    width: Mapped[float | None] = mapped_column(Float(), nullable=True)
    height: Mapped[float | None] = mapped_column(Float(), nullable=True)
    rendered_image_uri: Mapped[str | None] = mapped_column(Text(), nullable=True)
    ocr_confidence: Mapped[float | None] = mapped_column(Float(), nullable=True)
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        PortableJSONB(),
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
            name="fk_pages_workspace",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_pages_ws_document",
        ),
        UniqueConstraint("document_id", "page_number", name="uq_pages_document_page_number"),
        UniqueConstraint(
            "workspace_id",
            "document_id",
            "id",
            "page_number",
            name="uq_pages_provenance",
        ),
        Index("ix_pages_workspace_document", "workspace_id", "document_id"),
        CheckConstraint("page_number >= 1", name="ck_pages_page_number_ge_1"),
        CheckConstraint(
            "extraction_method IN ('PYMUPDF', 'DOCLING', 'PADDLEOCR', 'OPENPYXL', 'CSV_TEXT', 'HYBRID')",
            name="ck_pages_extraction_method",
        ),
        CheckConstraint(
            "ocr_confidence IS NULL OR (ocr_confidence >= 0.0 AND ocr_confidence <= 1.0)",
            name="ck_pages_ocr_confidence_range",
        ),
    )

    document: Mapped["Document"] = relationship(
        back_populates="pages",
        foreign_keys="[Page.workspace_id, Page.document_id]",
    )
    elements: Mapped[list["DocumentElement"]] = relationship(
        back_populates="page",
        foreign_keys="[DocumentElement.workspace_id, DocumentElement.document_id, DocumentElement.page_id, DocumentElement.page_number]",
        cascade="all, delete-orphan",
        overlaps="document,pages",
    )
    chunks: Mapped[list["Chunk"]] = relationship(
        back_populates="page",
        foreign_keys="[Chunk.workspace_id, Chunk.document_id, Chunk.page_id, Chunk.page_number]",
        cascade="all, delete-orphan",
        overlaps="document,elements,pages",
    )
    coverage_record: Mapped["CoverageRecord | None"] = relationship(
        back_populates="page",
        foreign_keys="[CoverageRecord.workspace_id, CoverageRecord.document_id, CoverageRecord.page_id, CoverageRecord.page_number]",
        uselist=False,
        overlaps="coverage_records,document",
    )


class DocumentElement(Base):
    """Fine-grained structural element with spatial bounding box or spreadsheet reference."""

    __tablename__ = "document_elements"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    page_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    page_number: Mapped[int] = mapped_column(Integer(), nullable=False)
    element_index: Mapped[int] = mapped_column(Integer(), nullable=False)
    element_type: Mapped[str] = mapped_column(String(32), nullable=False)
    content_text: Mapped[str] = mapped_column(Text(), nullable=False)
    bbox: Mapped[dict[str, Any] | None] = mapped_column(PortableJSONB(), nullable=True)
    spreadsheet_ref: Mapped[dict[str, Any] | None] = mapped_column(
        PortableJSONB(), nullable=True
    )
    confidence: Mapped[float] = mapped_column(
        Float(), nullable=False, default=1.0, server_default="1.0"
    )
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        PortableJSONB(),
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id", "page_id", "page_number"],
            ["pages.workspace_id", "pages.document_id", "pages.id", "pages.page_number"],
            ondelete="CASCADE",
            name="fk_elements_page_provenance",
        ),
        UniqueConstraint(
            "workspace_id",
            "document_id",
            "page_id",
            "page_number",
            "id",
            name="uq_elements_provenance",
        ),
        Index("ix_elements_page_element_index", "page_id", "element_index"),
        Index("ix_elements_ws_doc_page_num", "workspace_id", "document_id", "page_number"),
        CheckConstraint("page_number >= 1", name="ck_elements_page_number_ge_1"),
        CheckConstraint("element_index >= 0", name="ck_elements_element_index_ge_0"),
        CheckConstraint(
            "element_type IN ('heading', 'paragraph', 'table', 'table_cell', 'list_item', 'ocr_block', 'spreadsheet_row', 'caption')",
            name="ck_elements_element_type",
        ),
        CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name="ck_elements_confidence_range",
        ),
    )

    page: Mapped["Page"] = relationship(
        back_populates="elements",
        foreign_keys="[DocumentElement.workspace_id, DocumentElement.document_id, DocumentElement.page_id, DocumentElement.page_number]",
        overlaps="document,pages",
    )
    evidence_records: Mapped[list["EvidenceRecord"]] = relationship(
        back_populates="element",
        foreign_keys="[EvidenceRecord.workspace_id, EvidenceRecord.document_id, EvidenceRecord.page_id, EvidenceRecord.page_number, EvidenceRecord.element_id]",
        cascade="all, delete-orphan",
        overlaps="elements,page",
    )


class Chunk(Base):
    """Retrieval-sized text window anchored to page and element IDs with FTS vector."""

    __tablename__ = "chunks"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    page_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    page_number: Mapped[int] = mapped_column(Integer(), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer(), nullable=False)
    element_ids: Mapped[list[uuid.UUID]] = mapped_column(
        PortableUUIDArray(), nullable=False, default=list, server_default=text("'{}'")
    )
    content: Mapped[str] = mapped_column(Text(), nullable=False)
    token_count: Mapped[int] = mapped_column(Integer(), nullable=False)
    fts_vector: Mapped[str | None] = mapped_column(
        PortableTSVector(), FetchedValue(), nullable=True
    )
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        PortableJSONB(),
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id", "page_id", "page_number"],
            ["pages.workspace_id", "pages.document_id", "pages.id", "pages.page_number"],
            ondelete="CASCADE",
            name="fk_chunks_page_provenance",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_chunks_ws_id"),
        Index("ix_chunks_ws_doc_page_num", "workspace_id", "document_id", "page_number"),
        CheckConstraint("page_number >= 1", name="ck_chunks_page_number_ge_1"),
        CheckConstraint("chunk_index >= 0", name="ck_chunks_chunk_index_ge_0"),
        CheckConstraint("token_count >= 0", name="ck_chunks_token_count_nonneg"),
    )

    page: Mapped["Page"] = relationship(
        back_populates="chunks",
        foreign_keys="[Chunk.workspace_id, Chunk.document_id, Chunk.page_id, Chunk.page_number]",
        overlaps="document,elements,pages",
    )
    embeddings: Mapped[list["Embedding"]] = relationship(
        back_populates="chunk",
        foreign_keys="[Embedding.workspace_id, Embedding.chunk_id]",
        cascade="all, delete-orphan",
    )


class EvidenceRecord(Base):
    """14-field structured Evidence Record preserving verbatim provenance."""

    __tablename__ = "evidence_records"

    evidence_id: Mapped[uuid.UUID] = mapped_column(
        PortableUUID(), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    page_number: Mapped[int] = mapped_column(Integer(), nullable=False)
    element_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    element_type: Mapped[str] = mapped_column(String(32), nullable=False)
    subject: Mapped[str] = mapped_column(Text(), nullable=False)
    predicate: Mapped[str] = mapped_column(String(255), nullable=False)
    value: Mapped[str] = mapped_column(Text(), nullable=False)
    unit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reporting_period: Mapped[str | None] = mapped_column(String(128), nullable=True)
    exact_source_text: Mapped[str] = mapped_column(Text(), nullable=False)
    extraction_confidence: Mapped[float] = mapped_column(Float(), nullable=False)
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        PortableJSONB(),
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    page_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        ForeignKeyConstraint(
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
        UniqueConstraint("workspace_id", "evidence_id", name="uq_evidence_ws_id"),
        UniqueConstraint(
            "workspace_id",
            "document_id",
            "page_id",
            "page_number",
            "evidence_id",
            name="uq_evidence_provenance",
        ),
        Index("ix_evidence_ws_subject_predicate", "workspace_id", "subject", "predicate"),
        Index("ix_evidence_ws_doc_page_num", "workspace_id", "document_id", "page_number"),
        CheckConstraint("page_number >= 1", name="ck_evidence_page_number_ge_1"),
        CheckConstraint(
            "element_type IN ('heading', 'paragraph', 'table', 'table_cell', 'list_item', 'ocr_block', 'spreadsheet_row', 'caption')",
            name="ck_evidence_element_type",
        ),
        CheckConstraint(
            "extraction_confidence >= 0.0 AND extraction_confidence <= 1.0",
            name="ck_evidence_confidence_range",
        ),
    )

    element: Mapped["DocumentElement"] = relationship(
        back_populates="evidence_records",
        foreign_keys="[EvidenceRecord.workspace_id, EvidenceRecord.document_id, EvidenceRecord.page_id, EvidenceRecord.page_number, EvidenceRecord.element_id]",
        overlaps="elements,page",
    )
    embeddings: Mapped[list["Embedding"]] = relationship(
        back_populates="evidence",
        foreign_keys="[Embedding.workspace_id, Embedding.evidence_id]",
        cascade="all, delete-orphan",
        overlaps="chunk,embeddings",
    )
    citations: Mapped[list["Citation"]] = relationship(
        back_populates="evidence",
        foreign_keys="[Citation.evidence_id]",
    )


class Embedding(Base):
    """Dense vector embedding anchored to either a chunk or an evidence record."""

    __tablename__ = "embeddings"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PortableUUID(),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    chunk_id: Mapped[uuid.UUID | None] = mapped_column(PortableUUID(), nullable=True)
    evidence_id: Mapped[uuid.UUID | None] = mapped_column(PortableUUID(), nullable=True)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    embedding: Mapped[list[float]] = mapped_column(PortableVector(768), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "chunk_id"],
            ["chunks.workspace_id", "chunks.id"],
            ondelete="CASCADE",
            name="fk_embeddings_ws_chunk",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "evidence_id"],
            ["evidence_records.workspace_id", "evidence_records.evidence_id"],
            ondelete="CASCADE",
            name="fk_embeddings_ws_evidence",
        ),
        Index("ix_embeddings_ws_target_type", "workspace_id", "target_type"),
        CheckConstraint("target_type IN ('CHUNK', 'EVIDENCE')", name="ck_embeddings_target_type"),
        CheckConstraint(
            "(chunk_id IS NOT NULL AND evidence_id IS NULL) OR (chunk_id IS NULL AND evidence_id IS NOT NULL)",
            name="ck_embeddings_exactly_one_target",
        ),
    )

    chunk: Mapped["Chunk | None"] = relationship(
        back_populates="embeddings",
        foreign_keys="[Embedding.workspace_id, Embedding.chunk_id]",
    )
    evidence: Mapped["EvidenceRecord | None"] = relationship(
        back_populates="embeddings",
        foreign_keys="[Embedding.workspace_id, Embedding.evidence_id]",
        overlaps="chunk,embeddings",
    )


class ProcessingJob(Base):
    """Asynchronous job lifecycle, stage telemetry, and failure tracking."""

    __tablename__ = "processing_jobs"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PortableUUID(),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(PortableUUID(), nullable=True)
    job_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="QUEUED", server_default="QUEUED"
    )
    current_stage: Mapped[str] = mapped_column(
        String(64), nullable=False, default="QUEUED", server_default="QUEUED"
    )
    progress_percent: Mapped[float] = mapped_column(
        Float(), nullable=False, default=0.0, server_default="0.0"
    )
    total_units: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    processed_units: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    failed_units: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    celery_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_details: Mapped[dict[str, Any] | None] = mapped_column(
        PortableJSONB(), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_jobs_ws_document",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_processing_jobs_ws_id"),
        Index("ix_processing_jobs_ws_created_at", "workspace_id", "created_at"),
        Index("ix_processing_jobs_status", "status"),
        CheckConstraint(
            "job_type IN ('INGESTION', 'SUMMARIZATION', 'CONFLICT_SCAN', 'EVALUATION')",
            name="ck_jobs_job_type",
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'PARTIAL_SUCCESS', 'COMPLETED', 'FAILED', 'CANCELLED')",
            name="ck_jobs_status",
        ),
        CheckConstraint(
            "current_stage IN ('QUEUED', 'UPLOADED', 'PARSING', 'OCR', 'EVIDENCE_EXTRACTION', 'INDEXING', 'SUMMARIZING', 'VERIFYING', 'DONE')",
            name="ck_jobs_current_stage",
        ),
        CheckConstraint(
            "progress_percent >= 0.0 AND progress_percent <= 100.0",
            name="ck_jobs_progress_range",
        ),
        CheckConstraint("total_units >= 0", name="ck_jobs_total_units_nonneg"),
        CheckConstraint("processed_units >= 0", name="ck_jobs_processed_units_nonneg"),
        CheckConstraint("failed_units >= 0", name="ck_jobs_failed_units_nonneg"),
    )

    workspace: Mapped["Workspace"] = relationship(
        back_populates="processing_jobs",
        foreign_keys="[ProcessingJob.workspace_id]",
    )
    document: Mapped["Document | None"] = relationship(
        back_populates="processing_jobs",
        foreign_keys="[ProcessingJob.workspace_id, ProcessingJob.document_id]",
        overlaps="processing_jobs,workspace",
    )
    collection_summaries: Mapped[list["CollectionSummary"]] = relationship(
        back_populates="job",
        foreign_keys="[CollectionSummary.job_id]",
    )


class CollectionSummary(Base):
    """Level 3 cross-document workspace summary with coverage manifest."""

    __tablename__ = "collection_summaries"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PortableUUID(),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        PortableUUID(),
        ForeignKey("processing_jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    summary_text: Mapped[str] = mapped_column(Text(), nullable=False)
    structured_payload: Mapped[dict[str, Any]] = mapped_column(
        PortableJSONB(), nullable=False, default=dict, server_default=text("'{}'")
    )
    coverage_manifest: Mapped[dict[str, Any]] = mapped_column(
        PortableJSONB(), nullable=False, default=dict, server_default=text("'{}'")
    )
    verification_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="PENDING", server_default="PENDING"
    )
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_collection_summaries_ws_id"),
        CheckConstraint(
            "verification_status IN ('PENDING', 'VERIFIED', 'PARTIAL', 'FAILED')",
            name="ck_collection_summaries_verification_status",
        ),
    )

    workspace: Mapped["Workspace"] = relationship(
        back_populates="collection_summaries",
        foreign_keys="[CollectionSummary.workspace_id]",
    )
    job: Mapped["ProcessingJob | None"] = relationship(
        back_populates="collection_summaries",
        foreign_keys="[CollectionSummary.job_id]",
    )
    document_summaries: Mapped[list["DocumentSummary"]] = relationship(
        back_populates="collection_summary",
        foreign_keys="[DocumentSummary.collection_summary_id]",
    )
    claims: Mapped[list["Claim"]] = relationship(
        back_populates="collection_summary",
        foreign_keys="[Claim.workspace_id, Claim.collection_summary_id]",
        cascade="all, delete-orphan",
        overlaps="claims,workspace",
    )


class DocumentSummary(Base):
    """Level 1 (page/section batch) and Level 2 (document) structured summaries."""

    __tablename__ = "document_summaries"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    collection_summary_id: Mapped[uuid.UUID | None] = mapped_column(
        PortableUUID(),
        ForeignKey("collection_summaries.id", ondelete="SET NULL"),
        nullable=True,
    )
    summary_level: Mapped[int] = mapped_column(Integer(), nullable=False)
    page_range_start: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    page_range_end: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    summary_text: Mapped[str] = mapped_column(Text(), nullable=False)
    structured_payload: Mapped[dict[str, Any]] = mapped_column(
        PortableJSONB(), nullable=False, default=dict, server_default=text("'{}'")
    )
    coverage_stats: Mapped[dict[str, Any]] = mapped_column(
        PortableJSONB(), nullable=False, default=dict, server_default=text("'{}'")
    )
    verification_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="PENDING", server_default="PENDING"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_doc_summaries_ws_document",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_doc_summaries_ws_id"),
        CheckConstraint("summary_level IN (1, 2)", name="ck_doc_summaries_level"),
        CheckConstraint(
            "verification_status IN ('PENDING', 'VERIFIED', 'PARTIAL', 'FAILED')",
            name="ck_doc_summaries_verification_status",
        ),
    )

    document: Mapped["Document"] = relationship(
        back_populates="document_summaries",
        foreign_keys="[DocumentSummary.workspace_id, DocumentSummary.document_id]",
    )
    collection_summary: Mapped["CollectionSummary | None"] = relationship(
        back_populates="document_summaries",
        foreign_keys="[DocumentSummary.collection_summary_id]",
    )
    claims: Mapped[list["Claim"]] = relationship(
        back_populates="document_summary",
        foreign_keys="[Claim.workspace_id, Claim.document_summary_id]",
        cascade="all, delete-orphan",
        overlaps="claims,workspace",
    )


class Claim(Base):
    """Atomic verifiable claim emitted in summaries or Q&A responses."""

    __tablename__ = "claims"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PortableUUID(),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    collection_summary_id: Mapped[uuid.UUID | None] = mapped_column(
        PortableUUID(), nullable=True
    )
    document_summary_id: Mapped[uuid.UUID | None] = mapped_column(
        PortableUUID(), nullable=True
    )
    claim_index: Mapped[int] = mapped_column(Integer(), nullable=False)
    claim_text: Mapped[str] = mapped_column(Text(), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[float] = mapped_column(
        Float(), nullable=False, default=0.0, server_default="0.0"
    )
    verifier_notes: Mapped[str | None] = mapped_column(Text(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "collection_summary_id"],
            ["collection_summaries.workspace_id", "collection_summaries.id"],
            ondelete="CASCADE",
            name="fk_claims_collection_summary",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_summary_id"],
            ["document_summaries.workspace_id", "document_summaries.id"],
            ondelete="CASCADE",
            name="fk_claims_document_summary",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_claims_ws_id"),
        Index("ix_claims_ws_source", "workspace_id", "source_type", "source_id"),
        CheckConstraint(
            "source_type IN ('COLLECTION_SUMMARY', 'DOCUMENT_SUMMARY', 'QA_ANSWER')",
            name="ck_claims_source_type",
        ),
        CheckConstraint(
            "(source_type = 'COLLECTION_SUMMARY' AND collection_summary_id IS NOT NULL AND collection_summary_id = source_id AND document_summary_id IS NULL) "
            "OR (source_type = 'DOCUMENT_SUMMARY' AND document_summary_id IS NOT NULL AND document_summary_id = source_id AND collection_summary_id IS NULL) "
            "OR (source_type = 'QA_ANSWER' AND collection_summary_id IS NULL AND document_summary_id IS NULL)",
            name="ck_claims_polymorphic_parent",
        ),
        CheckConstraint(
            "verification_status IN ('VERIFIED', 'PARTIALLY_SUPPORTED', 'UNSUPPORTED', 'CONFLICTING')",
            name="ck_claims_verification_status",
        ),
        CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name="ck_claims_confidence_range",
        ),
    )

    workspace: Mapped["Workspace"] = relationship(
        back_populates="claims",
        foreign_keys="[Claim.workspace_id]",
        overlaps="claims,collection_summary,document_summary",
    )
    collection_summary: Mapped["CollectionSummary | None"] = relationship(
        back_populates="claims",
        foreign_keys="[Claim.workspace_id, Claim.collection_summary_id]",
        overlaps="claims,workspace",
    )
    document_summary: Mapped["DocumentSummary | None"] = relationship(
        back_populates="claims",
        foreign_keys="[Claim.workspace_id, Claim.document_summary_id]",
        overlaps="claims,collection_summary,workspace",
    )
    citations: Mapped[list["Citation"]] = relationship(
        back_populates="claim",
        foreign_keys="[Citation.workspace_id, Citation.claim_id]",
        cascade="all, delete-orphan",
    )


class Citation(Base):
    """Grounded citation linking a claim to an exact document, page, element, and evidence record."""

    __tablename__ = "citations"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    claim_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    evidence_id: Mapped[uuid.UUID | None] = mapped_column(
        PortableUUID(),
        ForeignKey("evidence_records.evidence_id", ondelete="SET NULL"),
        nullable=True,
    )
    document_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    page_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    element_id: Mapped[uuid.UUID | None] = mapped_column(
        PortableUUID(),
        ForeignKey("document_elements.id", ondelete="SET NULL"),
        nullable=True,
    )
    page_number: Mapped[int] = mapped_column(Integer(), nullable=False)
    quoted_text: Mapped[str] = mapped_column(Text(), nullable=False)
    location_metadata: Mapped[dict[str, Any]] = mapped_column(
        PortableJSONB(), nullable=False, default=dict, server_default=text("'{}'")
    )
    support_score: Mapped[float] = mapped_column(
        Float(), nullable=False, default=1.0, server_default="1.0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "claim_id"],
            ["claims.workspace_id", "claims.id"],
            ondelete="CASCADE",
            name="fk_citations_ws_claim",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_id", "page_id", "page_number"],
            ["pages.workspace_id", "pages.document_id", "pages.id", "pages.page_number"],
            ondelete="CASCADE",
            name="fk_citations_page_provenance",
        ),
        Index("ix_citations_claim_id", "claim_id"),
        Index("ix_citations_document_page", "document_id", "page_number"),
        CheckConstraint("page_number >= 1", name="ck_citations_page_number_ge_1"),
        CheckConstraint(
            "support_score >= 0.0 AND support_score <= 1.0",
            name="ck_citations_support_score_range",
        ),
    )

    claim: Mapped["Claim"] = relationship(
        back_populates="citations",
        foreign_keys="[Citation.workspace_id, Citation.claim_id]",
    )
    page: Mapped["Page"] = relationship(
        foreign_keys="[Citation.workspace_id, Citation.document_id, Citation.page_id, Citation.page_number]",
        overlaps="citations,claim",
    )
    element: Mapped["DocumentElement | None"] = relationship(
        foreign_keys="[Citation.element_id]",
    )
    evidence: Mapped["EvidenceRecord | None"] = relationship(
        back_populates="citations",
        foreign_keys="[Citation.evidence_id]",
    )


class Conflict(Base):
    """Contradiction detected between two distinct evidence records preserving both sources."""

    __tablename__ = "conflicts"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PortableUUID(),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    evidence_a_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    evidence_b_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    conflict_type: Mapped[str] = mapped_column(String(64), nullable=False)
    detection_method: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[str] = mapped_column(Text(), nullable=False)
    resolution_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="OPEN", server_default="OPEN"
    )
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        PortableJSONB(),
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "evidence_a_id"],
            ["evidence_records.workspace_id", "evidence_records.evidence_id"],
            ondelete="CASCADE",
            name="fk_conflicts_evidence_a",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "evidence_b_id"],
            ["evidence_records.workspace_id", "evidence_records.evidence_id"],
            ondelete="CASCADE",
            name="fk_conflicts_evidence_b",
        ),
        Index("ix_conflicts_ws_severity_status", "workspace_id", "severity", "resolution_status"),
        CheckConstraint("evidence_a_id <> evidence_b_id", name="ck_conflicts_distinct_evidence"),
        CheckConstraint(
            "conflict_type IN ('NUMERIC_MISMATCH', 'TEMPORAL_MISMATCH', 'POLICY_CONTRADICTION', 'ENTITY_DISCREPANCY')",
            name="ck_conflicts_type",
        ),
        CheckConstraint(
            "detection_method IN ('DETERMINISTIC', 'LLM_SEMANTIC', 'HYBRID')",
            name="ck_conflicts_detection_method",
        ),
        CheckConstraint(
            "severity IN ('CRITICAL', 'HIGH', 'MEDIUM', 'LOW')",
            name="ck_conflicts_severity",
        ),
        CheckConstraint(
            "resolution_status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED_EXPLAINED')",
            name="ck_conflicts_resolution_status",
        ),
    )

    workspace: Mapped["Workspace"] = relationship(
        back_populates="conflicts",
        foreign_keys="[Conflict.workspace_id]",
    )
    evidence_a: Mapped["EvidenceRecord"] = relationship(
        foreign_keys="[Conflict.workspace_id, Conflict.evidence_a_id]",
        overlaps="conflicts,workspace",
    )
    evidence_b: Mapped["EvidenceRecord"] = relationship(
        foreign_keys="[Conflict.workspace_id, Conflict.evidence_b_id]",
        overlaps="conflicts,evidence_a,workspace",
    )


class CoverageRecord(Base):
    """Per-page / per-sheet processing accounting ensuring zero silent page drops."""

    __tablename__ = "coverage_records"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), nullable=False)
    page_id: Mapped[uuid.UUID | None] = mapped_column(PortableUUID(), nullable=True)
    page_number: Mapped[int] = mapped_column(Integer(), nullable=False)
    sheet_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    elements_extracted: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    evidence_extracted: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    error_reason: Mapped[str | None] = mapped_column(Text(), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_coverage_ws_document",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_id", "page_id", "page_number"],
            ["pages.workspace_id", "pages.document_id", "pages.id", "pages.page_number"],
            ondelete="CASCADE",
            name="fk_coverage_page_provenance",
        ),
        UniqueConstraint("document_id", "page_number", name="uq_coverage_document_page_number"),
        Index("ix_coverage_ws_status", "workspace_id", "status"),
        CheckConstraint("page_number >= 1", name="ck_coverage_page_number_ge_1"),
        CheckConstraint(
            "status IN ('PENDING', 'INDEXED', 'OCR_APPLIED', 'SKIPPED', 'FAILED')",
            name="ck_coverage_status",
        ),
        CheckConstraint("elements_extracted >= 0", name="ck_coverage_elements_nonneg"),
        CheckConstraint("evidence_extracted >= 0", name="ck_coverage_evidence_nonneg"),
    )

    document: Mapped["Document"] = relationship(
        back_populates="coverage_records",
        foreign_keys="[CoverageRecord.workspace_id, CoverageRecord.document_id]",
    )
    page: Mapped["Page | None"] = relationship(
        back_populates="coverage_record",
        foreign_keys="[CoverageRecord.workspace_id, CoverageRecord.document_id, CoverageRecord.page_id, CoverageRecord.page_number]",
        overlaps="coverage_records,document",
    )


# Dialect-specific provenance enforcement for nullable SET NULL composite references:
# - PostgreSQL 16 supports native composite FOREIGN KEY ... ON DELETE SET NULL (col).
# - SQLite enforces identical cross-workspace/document/page consistency via triggers.

_PG_COLLECTION_SUMMARY_JOB_COMPOSITE_FK = DDL(
    "ALTER TABLE collection_summaries "
    "ADD CONSTRAINT fk_collection_summaries_ws_job "
    "FOREIGN KEY (workspace_id, job_id) "
    "REFERENCES processing_jobs (workspace_id, id) "
    "ON DELETE SET NULL (job_id)"
)

_SQLITE_COLLECTION_SUMMARY_JOB_TRIGGER_INSERT = DDL(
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

_SQLITE_COLLECTION_SUMMARY_JOB_TRIGGER_UPDATE = DDL(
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

_PG_DOC_SUMMARY_COMPOSITE_FK = DDL(
    "ALTER TABLE document_summaries "
    "ADD CONSTRAINT fk_doc_summaries_ws_collection_summary "
    "FOREIGN KEY (workspace_id, collection_summary_id) "
    "REFERENCES collection_summaries (workspace_id, id) "
    "ON DELETE SET NULL (collection_summary_id)"
)

_PG_CITATIONS_ELEMENT_COMPOSITE_FK = DDL(
    "ALTER TABLE citations "
    "ADD CONSTRAINT fk_citations_element_provenance "
    "FOREIGN KEY (workspace_id, document_id, page_id, page_number, element_id) "
    "REFERENCES document_elements (workspace_id, document_id, page_id, page_number, id) "
    "ON DELETE SET NULL (element_id)"
)

_PG_CITATIONS_EVIDENCE_COMPOSITE_FK = DDL(
    "ALTER TABLE citations "
    "ADD CONSTRAINT fk_citations_evidence_provenance "
    "FOREIGN KEY (workspace_id, document_id, page_id, page_number, evidence_id) "
    "REFERENCES evidence_records (workspace_id, document_id, page_id, page_number, evidence_id) "
    "ON DELETE SET NULL (evidence_id)"
)

_SQLITE_DOC_SUMMARY_TRIGGER_INSERT = DDL(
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

_SQLITE_DOC_SUMMARY_TRIGGER_UPDATE = DDL(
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

_SQLITE_CITATIONS_ELEMENT_TRIGGER_INSERT = DDL(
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

_SQLITE_CITATIONS_ELEMENT_TRIGGER_UPDATE = DDL(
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

_SQLITE_CITATIONS_EVIDENCE_TRIGGER_INSERT = DDL(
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

_SQLITE_CITATIONS_EVIDENCE_TRIGGER_UPDATE = DDL(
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

event.listen(
    CollectionSummary.__table__,
    "after_create",
    _PG_COLLECTION_SUMMARY_JOB_COMPOSITE_FK.execute_if(dialect="postgresql"),
)
event.listen(
    CollectionSummary.__table__,
    "after_create",
    _SQLITE_COLLECTION_SUMMARY_JOB_TRIGGER_INSERT.execute_if(dialect="sqlite"),
)
event.listen(
    CollectionSummary.__table__,
    "after_create",
    _SQLITE_COLLECTION_SUMMARY_JOB_TRIGGER_UPDATE.execute_if(dialect="sqlite"),
)

event.listen(
    DocumentSummary.__table__,
    "after_create",
    _PG_DOC_SUMMARY_COMPOSITE_FK.execute_if(dialect="postgresql"),
)
event.listen(
    CollectionSummary.__table__,
    "after_create",
    _PG_COLLECTION_SUMMARY_JOB_COMPOSITE_FK.execute_if(dialect="postgresql"),
)
event.listen(
    CollectionSummary.__table__,
    "after_create",
    _SQLITE_COLLECTION_SUMMARY_JOB_TRIGGER_INSERT.execute_if(dialect="sqlite"),
)
event.listen(
    CollectionSummary.__table__,
    "after_create",
    _SQLITE_COLLECTION_SUMMARY_JOB_TRIGGER_UPDATE.execute_if(dialect="sqlite"),
)

event.listen(
    DocumentSummary.__table__,
    "after_create",
    _SQLITE_DOC_SUMMARY_TRIGGER_INSERT.execute_if(dialect="sqlite"),
)
event.listen(
    CollectionSummary.__table__,
    "after_create",
    _PG_COLLECTION_SUMMARY_JOB_COMPOSITE_FK.execute_if(dialect="postgresql"),
)
event.listen(
    CollectionSummary.__table__,
    "after_create",
    _SQLITE_COLLECTION_SUMMARY_JOB_TRIGGER_INSERT.execute_if(dialect="sqlite"),
)
event.listen(
    CollectionSummary.__table__,
    "after_create",
    _SQLITE_COLLECTION_SUMMARY_JOB_TRIGGER_UPDATE.execute_if(dialect="sqlite"),
)

event.listen(
    DocumentSummary.__table__,
    "after_create",
    _SQLITE_DOC_SUMMARY_TRIGGER_UPDATE.execute_if(dialect="sqlite"),
)

event.listen(
    Citation.__table__,
    "after_create",
    _PG_CITATIONS_ELEMENT_COMPOSITE_FK.execute_if(dialect="postgresql"),
)
event.listen(
    Citation.__table__,
    "after_create",
    _PG_CITATIONS_EVIDENCE_COMPOSITE_FK.execute_if(dialect="postgresql"),
)
event.listen(
    Citation.__table__,
    "after_create",
    _SQLITE_CITATIONS_ELEMENT_TRIGGER_INSERT.execute_if(dialect="sqlite"),
)
event.listen(
    Citation.__table__,
    "after_create",
    _SQLITE_CITATIONS_ELEMENT_TRIGGER_UPDATE.execute_if(dialect="sqlite"),
)
event.listen(
    Citation.__table__,
    "after_create",
    _SQLITE_CITATIONS_EVIDENCE_TRIGGER_INSERT.execute_if(dialect="sqlite"),
)
event.listen(
    Citation.__table__,
    "after_create",
    _SQLITE_CITATIONS_EVIDENCE_TRIGGER_UPDATE.execute_if(dialect="sqlite"),
)


class AIRemoteFile(Base):
    """Tracks files uploaded to xAI Files API for explicit retention and cleanup."""

    __tablename__ = "ai_remote_files"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PortableUUID(),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        PortableUUID(),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(
        String(32), nullable=False, default="grok", server_default="grok"
    )
    remote_file_id: Mapped[str] = mapped_column(String(255), nullable=False)
    upload_strategy: Mapped[str] = mapped_column(
        String(32), nullable=False, default="FILES_API", server_default="FILES_API"
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="ACTIVE", server_default="ACTIVE"
    )
    byte_size: Mapped[int] = mapped_column(
        BigInteger(), nullable=False, default=0, server_default="0"
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_ai_remote_files_remote_file_id", "remote_file_id"),
        Index("ix_ai_remote_files_doc_status", "document_id", "status"),
        CheckConstraint(
            "upload_strategy IN ('FILES_API', 'EXTRACTED_TEXT', 'VISION')",
            name="ck_ai_remote_files_upload_strategy",
        ),
        CheckConstraint(
            "status IN ('ACTIVE', 'DELETED', 'EXPIRED', 'DELETE_FAILED')",
            name="ck_ai_remote_files_status",
        ),
        CheckConstraint("byte_size >= 0", name="ck_ai_remote_files_byte_size_nonneg"),
    )

    document: Mapped["Document"] = relationship(
        back_populates="ai_remote_files",
        foreign_keys="[AIRemoteFile.document_id]",
    )


class AIUsageLog(Base):
    """Local telemetry log for Grok API requests, tokens, cache hits, latency, and cost."""

    __tablename__ = "ai_usage_logs"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        PortableUUID(),
        ForeignKey("workspaces.id", ondelete="SET NULL"),
        nullable=True,
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        PortableUUID(),
        ForeignKey("documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    provider: Mapped[str] = mapped_column(
        String(32), nullable=False, default="grok", server_default="grok"
    )
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    input_tokens: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    cached_tokens: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    output_tokens: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    reasoning_tokens: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    total_tokens: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    estimated_cost_usd: Mapped[float] = mapped_column(
        Float(), nullable=False, default=0.0, server_default="0.0"
    )
    latency_ms: Mapped[float] = mapped_column(
        Float(), nullable=False, default=0.0, server_default="0.0"
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="SUCCESS", server_default="SUCCESS"
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        Index("ix_ai_usage_logs_ws_created_at", "workspace_id", "created_at"),
        Index("ix_ai_usage_logs_doc_created_at", "document_id", "created_at"),
        CheckConstraint(
            "operation IN ('TEST_CONNECTION', 'SUMMARY', 'QA', 'MULTI_DOC_QA', 'COMPARE', 'CONTRADICTIONS', 'OCR_VISION')",
            name="ck_ai_usage_logs_operation",
        ),
        CheckConstraint(
            "status IN ('SUCCESS', 'ERROR')",
            name="ck_ai_usage_logs_status",
        ),
        CheckConstraint(
            "input_tokens >= 0 AND cached_tokens >= 0 AND output_tokens >= 0 AND reasoning_tokens >= 0 AND total_tokens >= 0",
            name="ck_ai_usage_logs_tokens_nonneg",
        ),
    )


class Conversation(Base):
    """Persisted single-document or multi-document Q&A thread."""

    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PortableUUID(),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    scope_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="DOCUMENT", server_default="DOCUMENT"
    )
    document_ids: Mapped[list[uuid.UUID]] = mapped_column(
        PortableUUIDArray(), nullable=False, default=list, server_default=text("'{}'")
    )
    title: Mapped[str] = mapped_column(
        String(255), nullable=False, default="New Conversation", server_default="New Conversation"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    __table_args__ = (
        Index("ix_conversations_ws_updated_at", "workspace_id", "updated_at"),
        CheckConstraint(
            "scope_type IN ('DOCUMENT', 'MULTI_DOCUMENT')",
            name="ck_conversations_scope_type",
        ),
    )

    messages: Mapped[list["ConversationMessage"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="ConversationMessage.created_at",
    )


class ConversationMessage(Base):
    """Individual user or assistant turn in a persisted Q&A conversation."""

    __tablename__ = "conversation_messages"

    id: Mapped[uuid.UUID] = mapped_column(PortableUUID(), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        PortableUUID(),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text(), nullable=False)
    insufficient_evidence: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=text("false")
    )
    citations: Mapped[list[dict[str, Any]]] = mapped_column(
        PortableJSONB(), nullable=False, default=list, server_default=text("'[]'")
    )
    usage: Mapped[dict[str, Any]] = mapped_column(
        PortableJSONB(), nullable=False, default=dict, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __table_args__ = (
        Index("ix_conversation_messages_conv_created_at", "conversation_id", "created_at"),
        CheckConstraint(
            "role IN ('user', 'assistant')",
            name="ck_conversation_messages_role",
        ),
    )

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")


class AppSetting(Base):
    """Non-secret local user preferences persisted in SQLite."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[Any] = mapped_column(
        PortableJSONB(), nullable=False, default=dict, server_default=text("'{}'")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


def _create_sqlite_pages_fts_after_table(
    _target: Any,
    connection: Any,
    **_kw: Any,
) -> None:
    if connection.dialect.name == "sqlite":
        ensure_sqlite_pages_fts(connection)


event.listen(Page.__table__, "after_create", _create_sqlite_pages_fts_after_table)
