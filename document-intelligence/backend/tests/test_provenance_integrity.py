"""Negative DB provenance integrity and cascade tests covering Codex F0-2 & F0-3."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4
import warnings

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, SAWarning
from sqlalchemy.orm import Session

from app.core.database import get_sync_session_factory
from app.models.entities import (
    Citation,
    Claim,
    CollectionSummary,
    Conflict,
    Document,
    DocumentElement,
    DocumentSummary,
    EvidenceRecord,
    Page,
    ProcessingJob,
    Workspace,
)


def _seed_workspace_graph(session: Session, label: str) -> dict[str, Any]:
    """Create a complete valid Workspace -> Document -> Page -> Element -> Evidence graph."""
    ws = Workspace(id=uuid4(), name=f"WS-{label}", status="ACTIVE")
    doc = Document(
        id=uuid4(),
        workspace_id=ws.id,
        filename=f"{label}.pdf",
        mime_type="application/pdf",
        file_extension="pdf",
        file_size_bytes=1024,
        sha256_checksum=uuid4().hex + uuid4().hex,
        storage_uri=f"local://workspaces/{ws.id}/documents/orig.pdf",
        page_count=2,
        ingestion_status="INDEXED",
    )
    page1 = Page(
        id=uuid4(),
        workspace_id=ws.id,
        document_id=doc.id,
        page_number=1,
        extraction_method="PYMUPDF",
        raw_text=f"Page 1 text {label}",
    )
    page2 = Page(
        id=uuid4(),
        workspace_id=ws.id,
        document_id=doc.id,
        page_number=2,
        extraction_method="PYMUPDF",
        raw_text=f"Page 2 text {label}",
    )
    elem1 = DocumentElement(
        id=uuid4(),
        workspace_id=ws.id,
        document_id=doc.id,
        page_id=page1.id,
        page_number=1,
        element_index=0,
        element_type="paragraph",
        content_text=f"Revenue was $10M in {label}.",
    )
    elem2 = DocumentElement(
        id=uuid4(),
        workspace_id=ws.id,
        document_id=doc.id,
        page_id=page2.id,
        page_number=2,
        element_index=0,
        element_type="paragraph",
        content_text=f"Revenue was $12M in {label}.",
    )
    ev1 = EvidenceRecord(
        evidence_id=uuid4(),
        workspace_id=ws.id,
        document_id=doc.id,
        page_id=page1.id,
        page_number=1,
        element_id=elem1.id,
        element_type="paragraph",
        subject=f"Entity-{label}",
        predicate="revenue",
        value="10M",
        unit="USD",
        reporting_period="Q1 2026",
        exact_source_text=elem1.content_text,
        extraction_confidence=0.95,
    )
    ev2 = EvidenceRecord(
        evidence_id=uuid4(),
        workspace_id=ws.id,
        document_id=doc.id,
        page_id=page2.id,
        page_number=2,
        element_id=elem2.id,
        element_type="paragraph",
        subject=f"Entity-{label}",
        predicate="revenue",
        value="12M",
        unit="USD",
        reporting_period="Q1 2026",
        exact_source_text=elem2.content_text,
        extraction_confidence=0.92,
    )
    session.add(ws)
    session.flush()
    session.add(doc)
    session.flush()
    session.add_all([page1, page2])
    session.flush()
    session.add_all([elem1, elem2])
    session.flush()
    session.add_all([ev1, ev2])
    session.commit()
    return {
        "ws": ws,
        "doc": doc,
        "page1": page1,
        "page2": page2,
        "elem1": elem1,
        "elem2": elem2,
        "ev1": ev1,
        "ev2": ev2,
    }


def test_page_workspace_mismatch_rejected(isolated_env: dict[str, Path]) -> None:
    """Page with workspace_id != Document.workspace_id must raise IntegrityError."""
    session_factory = get_sync_session_factory()
    with session_factory() as session:
        graph_a = _seed_workspace_graph(session, "A")
        ws_b = Workspace(id=uuid4(), name="WS-B", status="ACTIVE")
        session.add(ws_b)
        session.commit()

        bad_page = Page(
            id=uuid4(),
            workspace_id=ws_b.id,
            document_id=graph_a["doc"].id,
            page_number=3,
            extraction_method="PYMUPDF",
            raw_text="cross-workspace page",
        )
        session.add(bad_page)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_document_element_page_number_mismatch_rejected(
    isolated_env: dict[str, Path],
) -> None:
    """DocumentElement with page_number != Page.page_number must raise IntegrityError."""
    session_factory = get_sync_session_factory()
    with session_factory() as session:
        graph_a = _seed_workspace_graph(session, "A")
        bad_elem = DocumentElement(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            document_id=graph_a["doc"].id,
            page_id=graph_a["page1"].id,
            page_number=2,  # page1 has page_number=1
            element_index=1,
            element_type="paragraph",
            content_text="Mismatched page number",
        )
        session.add(bad_elem)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_evidence_record_cross_document_or_page_element_rejected(
    isolated_env: dict[str, Path],
) -> None:
    """EvidenceRecord referencing an element_id from another document/page must fail."""
    session_factory = get_sync_session_factory()
    with session_factory() as session:
        graph_a = _seed_workspace_graph(session, "A")
        graph_b = _seed_workspace_graph(session, "B")

        # Cross-page within same document
        bad_ev_page = EvidenceRecord(
            evidence_id=uuid4(),
            workspace_id=graph_a["ws"].id,
            document_id=graph_a["doc"].id,
            page_id=graph_a["page2"].id,
            page_number=2,
            element_id=graph_a["elem1"].id,  # belongs to page1
            element_type="paragraph",
            subject="Acme",
            predicate="revenue",
            value="10M",
            exact_source_text="Revenue was $10M.",
            extraction_confidence=0.9,
        )
        session.add(bad_ev_page)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # Cross-document / cross-workspace element
        bad_ev_doc = EvidenceRecord(
            evidence_id=uuid4(),
            workspace_id=graph_a["ws"].id,
            document_id=graph_a["doc"].id,
            page_id=graph_a["page1"].id,
            page_number=1,
            element_id=graph_b["elem1"].id,  # belongs to doc B
            element_type="paragraph",
            subject="Acme",
            predicate="revenue",
            value="10M",
            exact_source_text="Revenue was $10M.",
            extraction_confidence=0.9,
        )
        session.add(bad_ev_doc)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_citation_cross_document_provenance_mismatch_rejected(
    isolated_env: dict[str, Path],
) -> None:
    """Citation with mismatched page_id vs document_id/element_id/evidence_id must fail."""
    session_factory = get_sync_session_factory()
    with session_factory() as session:
        graph_a = _seed_workspace_graph(session, "A")
        graph_b = _seed_workspace_graph(session, "B")

        doc_a2 = Document(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            filename="A2.pdf",
            mime_type="application/pdf",
            file_extension="pdf",
            file_size_bytes=512,
            sha256_checksum=uuid4().hex + uuid4().hex,
            storage_uri=f"local://workspaces/{graph_a['ws'].id}/documents/a2.pdf",
            page_count=1,
            ingestion_status="INDEXED",
        )
        page_a2 = Page(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            document_id=doc_a2.id,
            page_number=1,
            extraction_method="PYMUPDF",
            raw_text="Doc A2 page 1",
        )
        elem_a2 = DocumentElement(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            document_id=doc_a2.id,
            page_id=page_a2.id,
            page_number=1,
            element_index=0,
            element_type="paragraph",
            content_text="Doc A2 paragraph.",
        )
        ev_a2 = EvidenceRecord(
            evidence_id=uuid4(),
            workspace_id=graph_a["ws"].id,
            document_id=doc_a2.id,
            page_id=page_a2.id,
            page_number=1,
            element_id=elem_a2.id,
            element_type="paragraph",
            subject="A2",
            predicate="status",
            value="active",
            exact_source_text="Doc A2 paragraph.",
            extraction_confidence=0.9,
        )
        claim_a = Claim(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            source_type="QA_ANSWER",
            source_id=uuid4(),
            claim_index=0,
            claim_text="Acme revenue was $10M.",
            verification_status="VERIFIED",
            confidence=0.95,
        )
        session.add(doc_a2)
        session.flush()
        session.add(page_a2)
        session.flush()
        session.add(elem_a2)
        session.flush()
        session.add_all([ev_a2, claim_a])
        session.commit()

        # 1. page_id from Doc A alongside document_id from Doc A2 -> fk_citations_page_provenance
        cit_bad_doc = Citation(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            claim_id=claim_a.id,
            document_id=doc_a2.id,
            page_id=graph_a["page1"].id,
            page_number=1,
            quoted_text="Revenue was $10M.",
        )
        session.add(cit_bad_doc)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # 2. page_id/document_id from Doc A alongside element_id from Doc A2 -> trigger
        cit_bad_elem = Citation(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            claim_id=claim_a.id,
            document_id=graph_a["doc"].id,
            page_id=graph_a["page1"].id,
            page_number=1,
            element_id=elem_a2.id,
            quoted_text="Doc A2 paragraph.",
        )
        session.add(cit_bad_elem)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # 3. page_id/document_id from Doc A alongside evidence_id from Doc B -> trigger
        cit_bad_ev = Citation(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            claim_id=claim_a.id,
            document_id=graph_a["doc"].id,
            page_id=graph_a["page1"].id,
            page_number=1,
            element_id=graph_a["elem1"].id,
            evidence_id=graph_b["ev1"].evidence_id,
            quoted_text="Revenue was $10M.",
        )
        session.add(cit_bad_ev)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_conflict_self_reference_and_cross_workspace_rejected(
    isolated_env: dict[str, Path],
) -> None:
    """Conflict with evidence_a_id == evidence_b_id or cross-workspace evidence must fail."""
    session_factory = get_sync_session_factory()
    with session_factory() as session:
        graph_a = _seed_workspace_graph(session, "A")
        graph_b = _seed_workspace_graph(session, "B")

        # Self-conflict
        self_conflict = Conflict(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            evidence_a_id=graph_a["ev1"].evidence_id,
            evidence_b_id=graph_a["ev1"].evidence_id,
            conflict_type="NUMERIC_MISMATCH",
            detection_method="DETERMINISTIC",
            severity="HIGH",
            description="Self-conflict should fail check constraint",
        )
        session.add(self_conflict)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # Cross-workspace evidence_b
        cross_ws_conflict = Conflict(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            evidence_a_id=graph_a["ev1"].evidence_id,
            evidence_b_id=graph_b["ev1"].evidence_id,
            conflict_type="NUMERIC_MISMATCH",
            detection_method="DETERMINISTIC",
            severity="HIGH",
            description="Cross-workspace evidence should fail composite FK",
        )
        session.add(cross_ws_conflict)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_claim_polymorphic_parent_null_fk_rejected_f03(
    isolated_env: dict[str, Path],
) -> None:
    """Codex F0-3: COLLECTION_SUMMARY/DOCUMENT_SUMMARY with NULL parent FK must raise IntegrityError."""
    session_factory = get_sync_session_factory()
    with session_factory() as session:
        graph_a = _seed_workspace_graph(session, "A")
        cs_a = CollectionSummary(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            title="Collection Summary A",
            summary_text="Summary text",
            model_name="gemini-2.5-flash",
        )
        session.add(cs_a)
        session.commit()

        session.add(
            Claim(
                id=uuid4(),
                workspace_id=graph_a["ws"].id,
                source_type="COLLECTION_SUMMARY",
                source_id=cs_a.id,
                collection_summary_id=None,
                document_summary_id=None,
                claim_index=0,
                claim_text="Missing collection_summary_id",
                verification_status="VERIFIED",
                confidence=0.9,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        ds_a = DocumentSummary(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            document_id=graph_a["doc"].id,
            collection_summary_id=cs_a.id,
            summary_level=2,
            summary_text="Doc summary A",
        )
        session.add(ds_a)
        session.commit()

        session.add(
            Claim(
                id=uuid4(),
                workspace_id=graph_a["ws"].id,
                source_type="DOCUMENT_SUMMARY",
                source_id=ds_a.id,
                collection_summary_id=None,
                document_summary_id=None,
                claim_index=0,
                claim_text="Missing document_summary_id",
                verification_status="VERIFIED",
                confidence=0.9,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_claim_polymorphic_parent_mismatch_rejected_f03(
    isolated_env: dict[str, Path],
) -> None:
    """Codex F0-3: Claim source_type must match collection_summary_id/document_summary_id/source_id."""
    session_factory = get_sync_session_factory()
    with session_factory() as session:
        graph_a = _seed_workspace_graph(session, "A")
        graph_b = _seed_workspace_graph(session, "B")

        cs_a = CollectionSummary(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            title="Collection Summary A",
            summary_text="Summary text",
            model_name="gemini-2.5-flash",
        )
        cs_b = CollectionSummary(
            id=uuid4(),
            workspace_id=graph_b["ws"].id,
            title="Collection Summary B",
            summary_text="Summary text B",
            model_name="gemini-2.5-flash",
        )
        ds_a = DocumentSummary(
            id=uuid4(),
            workspace_id=graph_a["ws"].id,
            document_id=graph_a["doc"].id,
            collection_summary_id=cs_a.id,
            summary_level=2,
            summary_text="Doc summary A",
        )
        session.add_all([cs_a, cs_b])
        session.flush()
        session.add(ds_a)
        session.commit()

        # 1. COLLECTION_SUMMARY with collection_summary_id != source_id
        session.add(
            Claim(
                id=uuid4(),
                workspace_id=graph_a["ws"].id,
                source_type="COLLECTION_SUMMARY",
                source_id=uuid4(),
                collection_summary_id=cs_a.id,
                document_summary_id=None,
                claim_index=0,
                claim_text="Mismatched source_id",
                verification_status="VERIFIED",
                confidence=0.9,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # 3. COLLECTION_SUMMARY referencing another workspace's CollectionSummary
        session.add(
            Claim(
                id=uuid4(),
                workspace_id=graph_a["ws"].id,
                source_type="COLLECTION_SUMMARY",
                source_id=cs_b.id,
                collection_summary_id=cs_b.id,
                document_summary_id=None,
                claim_index=0,
                claim_text="Cross-workspace summary",
                verification_status="VERIFIED",
                confidence=0.9,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # 4. DOCUMENT_SUMMARY with collection_summary_id set
        session.add(
            Claim(
                id=uuid4(),
                workspace_id=graph_a["ws"].id,
                source_type="DOCUMENT_SUMMARY",
                source_id=ds_a.id,
                collection_summary_id=cs_a.id,
                document_summary_id=ds_a.id,
                claim_index=0,
                claim_text="Both parent FKs populated",
                verification_status="VERIFIED",
                confidence=0.9,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # 5. QA_ANSWER with non-null document_summary_id
        session.add(
            Claim(
                id=uuid4(),
                workspace_id=graph_a["ws"].id,
                source_type="QA_ANSWER",
                source_id=uuid4(),
                collection_summary_id=None,
                document_summary_id=ds_a.id,
                claim_index=0,
                claim_text="QA answer with document_summary_id",
                verification_status="VERIFIED",
                confidence=0.9,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # 6. DocumentSummary referencing CollectionSummary in another workspace (trigger check)
        session.add(
            DocumentSummary(
                id=uuid4(),
                workspace_id=graph_a["ws"].id,
                document_id=graph_a["doc"].id,
                collection_summary_id=cs_b.id,
                summary_level=1,
                summary_text="Cross-workspace collection link",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_summary_and_workspace_cascade_deletions(
    isolated_env: dict[str, Path],
) -> None:
    """Verify cascade deletions for CollectionSummary, DocumentSummary, and Workspace (QA_ANSWER)."""
    session_factory = get_sync_session_factory()
    with session_factory() as session:
        graph = _seed_workspace_graph(session, "CASCADE")
        ws_id = graph["ws"].id
        doc_id = graph["doc"].id
        page1_id = graph["page1"].id
        elem1_id = graph["elem1"].id
        ev1_id = graph["ev1"].evidence_id

        cs = CollectionSummary(
            id=uuid4(),
            workspace_id=ws_id,
            title="Cascade Collection",
            summary_text="Collection summary",
            model_name="gemini-2.5-flash",
        )
        ds = DocumentSummary(
            id=uuid4(),
            workspace_id=ws_id,
            document_id=doc_id,
            collection_summary_id=cs.id,
            summary_level=2,
            summary_text="Document summary",
        )
        claim_cs = Claim(
            id=uuid4(),
            workspace_id=ws_id,
            source_type="COLLECTION_SUMMARY",
            source_id=cs.id,
            collection_summary_id=cs.id,
            document_summary_id=None,
            claim_index=0,
            claim_text="Claim from collection summary",
            verification_status="VERIFIED",
            confidence=0.95,
        )
        claim_ds = Claim(
            id=uuid4(),
            workspace_id=ws_id,
            source_type="DOCUMENT_SUMMARY",
            source_id=ds.id,
            collection_summary_id=None,
            document_summary_id=ds.id,
            claim_index=0,
            claim_text="Claim from document summary",
            verification_status="VERIFIED",
            confidence=0.95,
        )
        claim_qa = Claim(
            id=uuid4(),
            workspace_id=ws_id,
            source_type="QA_ANSWER",
            source_id=uuid4(),
            collection_summary_id=None,
            document_summary_id=None,
            claim_index=0,
            claim_text="Claim from QA answer",
            verification_status="VERIFIED",
            confidence=0.95,
        )
        cit_cs = Citation(
            id=uuid4(),
            workspace_id=ws_id,
            claim_id=claim_cs.id,
            evidence_id=ev1_id,
            document_id=doc_id,
            page_id=page1_id,
            element_id=elem1_id,
            page_number=1,
            quoted_text="Revenue was $10M",
        )
        cit_ds = Citation(
            id=uuid4(),
            workspace_id=ws_id,
            claim_id=claim_ds.id,
            evidence_id=ev1_id,
            document_id=doc_id,
            page_id=page1_id,
            element_id=elem1_id,
            page_number=1,
            quoted_text="Revenue was $10M",
        )
        cit_qa = Citation(
            id=uuid4(),
            workspace_id=ws_id,
            claim_id=claim_qa.id,
            evidence_id=ev1_id,
            document_id=doc_id,
            page_id=page1_id,
            element_id=elem1_id,
            page_number=1,
            quoted_text="Revenue was $10M",
        )
        session.add(cs)
        session.flush()
        session.add(ds)
        session.flush()
        session.add_all([claim_cs, claim_ds, claim_qa])
        session.flush()
        session.add_all([cit_cs, cit_ds, cit_qa])
        session.commit()

        cs_id = cs.id
        ds_id = ds.id
        claim_cs_id = claim_cs.id
        claim_ds_id = claim_ds.id
        claim_qa_id = claim_qa.id
        cit_cs_id = cit_cs.id
        cit_ds_id = cit_ds.id
        cit_qa_id = cit_qa.id

        # 1. Deleting CollectionSummary cascades its Claim & Citation, sets ds.collection_summary_id = NULL
        session.execute(delete(CollectionSummary).where(CollectionSummary.id == cs_id))
        session.commit()
        session.expire_all()

        assert session.get(Claim, claim_cs_id) is None
        assert session.get(Citation, cit_cs_id) is None
        ds_after = session.get(DocumentSummary, ds_id)
        assert ds_after is not None
        assert ds_after.collection_summary_id is None
        assert session.get(Claim, claim_ds_id) is not None
        assert session.get(Claim, claim_qa_id) is not None

        # 2. Deleting DocumentSummary cascades its Claim & Citation
        session.execute(delete(DocumentSummary).where(DocumentSummary.id == ds_id))
        session.commit()
        session.expire_all()

        assert session.get(Claim, claim_ds_id) is None
        assert session.get(Citation, cit_ds_id) is None
        assert session.get(Claim, claim_qa_id) is not None

        # 3. Deleting Workspace cascades QA_ANSWER Claim & Citation and all owned entities
        session.execute(delete(Workspace).where(Workspace.id == ws_id))
        session.commit()
        session.expire_all()

        assert session.get(Claim, claim_qa_id) is None
        assert session.get(Citation, cit_qa_id) is None
        assert session.scalar(select(Document).where(Document.workspace_id == ws_id)) is None
        assert session.scalar(select(EvidenceRecord).where(EvidenceRecord.workspace_id == ws_id)) is None


def test_collection_summary_cross_workspace_job_rejected_f02(
    isolated_env: dict[str, Path],
) -> None:
    """Codex F0-2: CollectionSummary in workspace A referencing ProcessingJob in workspace B fails."""
    session_factory = get_sync_session_factory()
    with session_factory() as session:
        ws_a = Workspace(id=uuid4(), name="WS-A", status="ACTIVE")
        ws_b = Workspace(id=uuid4(), name="WS-B", status="ACTIVE")
        job_a = ProcessingJob(
            id=uuid4(),
            workspace_id=ws_a.id,
            document_id=None,
            job_type="SUMMARIZATION",
            status="QUEUED",
            current_stage="QUEUED",
        )
        job_b = ProcessingJob(
            id=uuid4(),
            workspace_id=ws_b.id,
            document_id=None,
            job_type="SUMMARIZATION",
            status="QUEUED",
            current_stage="QUEUED",
        )
        session.add_all([ws_a, ws_b, job_a, job_b])
        session.commit()

        bad_cs = CollectionSummary(
            id=uuid4(),
            workspace_id=ws_a.id,
            job_id=job_b.id,
            title="Cross-Workspace Job Summary",
            summary_text="Should be rejected by trg_collection_summaries_job_ws_insert",
            model_name="gemini-2.5-flash",
        )
        session.add(bad_cs)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        valid_cs = CollectionSummary(
            id=uuid4(),
            workspace_id=ws_a.id,
            job_id=job_a.id,
            title="Valid Job Summary",
            summary_text="Same workspace job",
            model_name="gemini-2.5-flash",
        )
        session.add(valid_cs)
        session.commit()

        valid_cs.job_id = job_b.id
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_single_commit_orm_relationships_without_intermediate_flush_or_warnings(
    isolated_env: dict[str, Path],
) -> None:
    """Single session.commit() across all 9 provenance-linked models emits zero SAWarnings."""
    session_factory = get_sync_session_factory()
    ws_id = uuid4()
    doc_id = uuid4()
    page_id = uuid4()
    elem_id = uuid4()
    ev_id = uuid4()
    job_id = uuid4()
    cs_id = uuid4()
    claim_id = uuid4()
    cit_id = uuid4()

    with warnings.catch_warnings(record=True) as recorded_warnings:
        warnings.simplefilter("always", SAWarning)

        with session_factory() as session:
            ws = Workspace(id=ws_id, name="Single Commit WS", status="ACTIVE")
            doc = Document(
                id=doc_id,
                workspace_id=ws_id,
                filename="single_commit.pdf",
                mime_type="application/pdf",
                file_extension="pdf",
                file_size_bytes=512,
                sha256_checksum=uuid4().hex + uuid4().hex,
                storage_uri=f"local://workspaces/{ws_id}/documents/{doc_id}/original.pdf",
                page_count=1,
                ingestion_status="INDEXED",
            )
            page = Page(
                id=page_id,
                workspace_id=ws_id,
                document_id=doc_id,
                page_number=1,
                extraction_method="PYMUPDF",
                raw_text="Revenue reached $15M in Q1 2026.",
            )
            elem = DocumentElement(
                id=elem_id,
                workspace_id=ws_id,
                document_id=doc_id,
                page_id=page_id,
                page_number=1,
                element_index=0,
                element_type="paragraph",
                content_text="Revenue reached $15M in Q1 2026.",
            )
            ev = EvidenceRecord(
                evidence_id=ev_id,
                workspace_id=ws_id,
                document_id=doc_id,
                page_id=page_id,
                page_number=1,
                element_id=elem_id,
                element_type="paragraph",
                subject="Acme Corp",
                predicate="revenue",
                value="15M",
                unit="USD",
                reporting_period="Q1 2026",
                exact_source_text="Revenue reached $15M in Q1 2026.",
                extraction_confidence=0.98,
            )
            job = ProcessingJob(
                id=job_id,
                workspace_id=ws_id,
                document_id=doc_id,
                job_type="SUMMARIZATION",
                status="COMPLETED",
                current_stage="DONE",
                progress_percent=100.0,
                total_units=1,
                processed_units=1,
                failed_units=0,
            )
            cs = CollectionSummary(
                id=cs_id,
                workspace_id=ws_id,
                job_id=job_id,
                title="Single Commit Collection Summary",
                summary_text="Acme Corp revenue reached $15M in Q1 2026.",
                model_name="gemini-2.5-flash",
            )
            claim = Claim(
                id=claim_id,
                workspace_id=ws_id,
                source_type="COLLECTION_SUMMARY",
                source_id=cs_id,
                collection_summary_id=cs_id,
                document_summary_id=None,
                claim_index=0,
                claim_text="Acme Corp revenue reached $15M in Q1 2026.",
                verification_status="VERIFIED",
                confidence=0.98,
            )
            citation = Citation(
                id=cit_id,
                workspace_id=ws_id,
                claim_id=claim_id,
                evidence_id=ev_id,
                document_id=doc_id,
                page_id=page_id,
                element_id=elem_id,
                page_number=1,
                quoted_text="Revenue reached $15M in Q1 2026.",
                support_score=0.98,
            )

            # Deliberately add children before parents in a single flush/commit
            session.add_all([citation, claim, cs, job, ev, elem, page, doc, ws])
            session.commit()

        sa_warnings = [w for w in recorded_warnings if issubclass(w.category, SAWarning)]
        assert sa_warnings == [], f"Unexpected SAWarnings: {[str(w.message) for w in sa_warnings]}"

    with session_factory() as verify_session:
        assert verify_session.get(Workspace, ws_id) is not None
        assert verify_session.get(Document, doc_id) is not None
        assert verify_session.get(Page, page_id) is not None
        assert verify_session.get(DocumentElement, elem_id) is not None
        assert verify_session.get(EvidenceRecord, ev_id) is not None
        assert verify_session.get(ProcessingJob, job_id) is not None
        assert verify_session.get(CollectionSummary, cs_id) is not None
        assert verify_session.get(Claim, claim_id) is not None
        assert verify_session.get(Citation, cit_id) is not None
