"""Unit and pipeline tests for storage, magic-byte routing, extractors, OCR fallback, and failure handling."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from app.core.database import get_sync_session_factory
from app.models.entities import Document, ProcessingJob, Workspace
from app.services.document.pipeline import DocumentProcessingPipeline
from app.services.document.router import UnsupportedFormatError, detect_document_format
from app.services.document.storage import (
    LocalStorageBackend,
    MinioS3StorageBackend,
    StorageConfigurationError,
    build_page_image_key,
    build_safe_storage_key,
)
from app.services.ocr.paddle_adapter import PADDLE_MISSING_REASON
from app.workers.ingestion_runner import run_document_ingestion
from tests.conftest import (
    build_corrupt_pdf_bytes,
    build_mixed_digital_and_scanned_pdf_bytes,
    build_sample_csv_bytes,
    build_sample_docx_bytes,
    build_sample_jpeg_bytes,
    build_sample_multipage_txt_bytes,
    build_sample_pdf_bytes,
    build_sample_png_bytes,
    build_sample_tiff_bytes,
    build_sample_xlsx_bytes,
)


def test_local_storage_roundtrip_and_traversal_rejection(tmp_path: Path) -> None:
    """LocalStorageBackend supports round-trip I/O and rejects path traversal attempts."""
    storage = LocalStorageBackend(tmp_path / "local_store")
    healthy, err = storage.health_check()
    assert healthy is True
    assert err is None

    ws_id = uuid4()
    doc_id = uuid4()
    key = build_safe_storage_key(ws_id, doc_id, "pdf")
    page_key = build_page_image_key(ws_id, doc_id, 1)
    payload = b"%PDF-1.7\nsample"

    uri = storage.save_bytes(key, payload, content_type="application/pdf")
    assert uri == f"local://{key}"
    assert storage.exists(uri) is True
    assert storage.read_bytes(uri) == payload

    page_uri = storage.save_bytes(page_key, b"\x89PNG\r\n\x1a\n", content_type="image/png")
    assert storage.exists(page_uri) is True

    storage.delete(uri)
    assert storage.exists(uri) is False
    with pytest.raises(FileNotFoundError):
        storage.read_bytes(uri)

    for bad_key in (
        "../secret.txt",
        "workspaces/../../etc/passwd",
        "/abs/path.pdf",
        "workspaces\\win\\path.pdf",
        "workspaces/a\x00b/file.pdf",
        "C:/escape.pdf",
        "",
        ".",
    ):
        with pytest.raises(ValueError):
            storage.save_bytes(bad_key, b"data")

    with pytest.raises(ValueError):
        storage.read_bytes("local://../outside.txt")
    with pytest.raises(ValueError):
        storage.read_bytes("s3://bucket/key")


def test_minio_storage_raises_explicit_error_when_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MinioS3StorageBackend must fail explicitly with StorageConfigurationError when unconfigured."""
    for var in ("MINIO_ENDPOINT", "MINIO_ACCESS_KEY", "MINIO_SECRET_KEY", "MINIO_BUCKET"):
        monkeypatch.delenv(var, raising=False)

    with pytest.raises(StorageConfigurationError) as exc_info:
        MinioS3StorageBackend()
    msg = str(exc_info.value)
    assert "MINIO_ENDPOINT" in msg
    assert "MINIO_ACCESS_KEY" in msg


def test_detect_document_format_supported_formats() -> None:
    """Verify magic-byte and container inspection for all supported formats."""
    cases = [
        (build_sample_pdf_bytes(), "report.pdf", "application/pdf", "application/pdf", "pdf"),
        (
            build_sample_xlsx_bytes(),
            "sheet.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "xlsx",
        ),
        (
            build_sample_docx_bytes(),
            "memo.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "docx",
        ),
        (build_sample_csv_bytes(), "data.csv", "text/csv", "text/csv", "csv"),
        (build_sample_multipage_txt_bytes(), "notes.txt", "text/plain", "text/plain", "txt"),
        (build_sample_png_bytes(), "scan.png", "image/png", "image/png", "png"),
        (build_sample_jpeg_bytes(), "photo.jpeg", "image/jpeg", "image/jpeg", "jpg"),
        (build_sample_tiff_bytes(), "scan.tiff", "image/tiff", "image/tiff", "tiff"),
        (b"MM\x00*\x00\x00\x00\x08", "bigendian.tif", "image/tiff", "image/tiff", "tiff"),
    ]
    for data, filename, claimed, expected_mime, expected_ext in cases:
        mime, ext = detect_document_format(data, filename=filename, claimed_mime=claimed)
        assert mime == expected_mime
        assert ext == expected_ext


def test_detect_document_format_rejects_empty_executables_and_mismatches() -> None:
    """Reject empty payloads, MZ/ELF binaries, and extension/MIME spoofing."""
    # Empty
    with pytest.raises(UnsupportedFormatError):
        detect_document_format(b"", filename="empty.pdf")

    # Executables disguised as PDF
    with pytest.raises(UnsupportedFormatError):
        detect_document_format(b"MZ\x90\x00\x03\x00\x00\x00", filename="malware.pdf")
    with pytest.raises(UnsupportedFormatError):
        detect_document_format(b"\x7fELF\x02\x01\x01\x00", filename="payload.txt")

    # Extension mismatch (PDF magic bytes with .docx filename)
    with pytest.raises(UnsupportedFormatError):
        detect_document_format(build_sample_pdf_bytes(), filename="spoofed.docx")

    # Extension mismatch (PNG magic bytes with .jpg filename)
    with pytest.raises(UnsupportedFormatError):
        detect_document_format(build_sample_png_bytes(), filename="wrong.jpg")

    # Claimed MIME mismatch
    with pytest.raises(UnsupportedFormatError):
        detect_document_format(
            build_sample_pdf_bytes(),
            filename="report.pdf",
            claimed_mime="image/png",
        )

    # Undelimited text claiming .csv
    with pytest.raises(UnsupportedFormatError):
        detect_document_format(b"Just a plain line without delimiters", filename="bad.csv")


def test_digital_pdf_extraction_provenance_and_rendered_png(
    tmp_path: Path,
    sample_pdf_bytes: bytes,
) -> None:
    """Digital PDF yields 1-indexed pages, pt bboxes, tables/cells, and PNG page renders."""
    storage = LocalStorageBackend(tmp_path / "pdf_store")
    pipeline = DocumentProcessingPipeline()
    ws_id = uuid4()
    doc_id = uuid4()

    result = pipeline.process_bytes(
        workspace_id=ws_id,
        document_id=doc_id,
        data=sample_pdf_bytes,
        filename="report.pdf",
        storage=storage,
    )

    assert result.total_units == 2
    assert [p.page_number for p in result.pages] == [1, 2]
    assert all(c.status == "INDEXED" for c in result.coverage_items)

    page1 = result.pages[0]
    assert page1.extraction_method == "PYMUPDF"
    assert page1.width == pytest.approx(612.0)
    assert page1.height == pytest.approx(792.0)
    assert page1.rendered_image_uri is not None
    rendered_bytes = storage.read_bytes(page1.rendered_image_uri)
    assert rendered_bytes.startswith(b"\x89PNG\r\n\x1a\n")

    assert len(page1.elements) > 0
    for el in page1.elements:
        assert el.document_id == doc_id
        assert el.page_number == 1
        assert el.bbox is not None
        assert el.bbox.unit == "pt"
        assert el.bbox.x1 >= el.bbox.x0
        assert el.bbox.y1 >= el.bbox.y0

    element_types = {el.element_type for el in page1.elements}
    assert "table" in element_types
    assert "table_cell" in element_types
    assert "Revenue" in page1.raw_text


def test_xlsx_extraction_sheets_cells_headers_and_formulas(
    sample_xlsx_bytes: bytes,
) -> None:
    """XLSX extraction preserves sheet_name, row/col indices, cell_range, headers, and formulas."""
    pipeline = DocumentProcessingPipeline()
    result = pipeline.process_bytes(
        workspace_id=uuid4(),
        document_id=uuid4(),
        data=sample_xlsx_bytes,
        filename="financials.xlsx",
    )

    assert result.total_units == 2
    assert [p.sheet_name for p in result.pages] == ["Revenue", "Metadata"]
    assert all(p.extraction_method == "OPENPYXL" for p in result.pages)
    assert all(c.status == "INDEXED" for c in result.coverage_items)

    rev_page = result.pages[0]
    cell_elements = [el for el in rev_page.elements if el.element_type == "table_cell"]
    assert len(cell_elements) > 0

    formula_cells = [
        el for el in cell_elements if el.spreadsheet_ref and el.spreadsheet_ref.formula
    ]
    assert len(formula_cells) >= 4
    formulas = {el.spreadsheet_ref.formula for el in formula_cells if el.spreadsheet_ref}
    assert "=B2-C2" in formulas
    assert "=SUM(B2:B3)" in formulas

    profit_q1 = next(
        el
        for el in cell_elements
        if el.spreadsheet_ref
        and el.spreadsheet_ref.row_index == 2
        and el.spreadsheet_ref.column_index == 4
    )
    assert profit_q1.spreadsheet_ref is not None
    assert profit_q1.spreadsheet_ref.sheet_name == "Revenue"
    assert profit_q1.spreadsheet_ref.cell_range == "Revenue!D2"
    assert profit_q1.spreadsheet_ref.column_header == "Profit"


def test_csv_docx_and_txt_extraction_provenance(
    sample_csv_bytes: bytes,
    sample_docx_bytes: bytes,
    sample_txt_bytes: bytes,
) -> None:
    """Verify CSV spreadsheet_ref, DOCX structure/tables, and multi-page TXT pagination."""
    pipeline = DocumentProcessingPipeline()
    ws_id = uuid4()

    csv_res = pipeline.process_bytes(
        workspace_id=ws_id,
        document_id=uuid4(),
        data=sample_csv_bytes,
        filename="headcount.csv",
    )
    assert csv_res.total_units == 1
    assert csv_res.pages[0].extraction_method == "CSV_TEXT"
    csv_cells = [el for el in csv_res.pages[0].elements if el.element_type == "table_cell"]
    eng_budget = next(
        el for el in csv_cells if el.content_text == "2400000"
    )
    assert eng_budget.spreadsheet_ref is not None
    assert eng_budget.spreadsheet_ref.sheet_name == "csv"
    assert eng_budget.spreadsheet_ref.row_index == 2
    assert eng_budget.spreadsheet_ref.column_index == 2
    assert eng_budget.spreadsheet_ref.cell_range == "csv!B2"
    assert eng_budget.spreadsheet_ref.column_header == "budget_usd"

    docx_res = pipeline.process_bytes(
        workspace_id=ws_id,
        document_id=uuid4(),
        data=sample_docx_bytes,
        filename="sla.docx",
    )
    assert docx_res.total_units >= 1
    assert docx_res.pages[0].extraction_method == "DOCLING"
    docx_types = {el.element_type for el in docx_res.pages[0].elements}
    assert {"heading", "paragraph", "list_item", "table", "table_cell"}.issubset(docx_types)

    txt_res = pipeline.process_bytes(
        workspace_id=ws_id,
        document_id=uuid4(),
        data=sample_txt_bytes,
        filename="notes.txt",
    )
    assert txt_res.total_units >= 2
    assert [p.page_number for p in txt_res.pages] == list(range(1, txt_res.total_units + 1))
    assert all(p.extraction_method == "CSV_TEXT" for p in txt_res.pages)
    assert all(c.status == "INDEXED" for c in txt_res.coverage_items)


def test_ocr_missing_reports_explicit_failed_coverage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sample_png_bytes: bytes,
    mixed_pdf_bytes: bytes,
) -> None:
    """PNG and scanned PDF pages must explicitly report FAILED coverage when PaddleOCR is missing."""
    monkeypatch.setattr("app.services.ocr.paddle_adapter.is_paddleocr_available", lambda: False)

    storage = LocalStorageBackend(tmp_path / "ocr_store")
    pipeline = DocumentProcessingPipeline()

    png_res = pipeline.process_bytes(
        workspace_id=uuid4(),
        document_id=uuid4(),
        data=sample_png_bytes,
        filename="scan.png",
        storage=storage,
    )
    assert png_res.total_units == 1
    assert png_res.pages[0].extraction_method == "PADDLEOCR"
    assert png_res.pages[0].rendered_image_uri is not None
    assert png_res.coverage_items[0].status == "FAILED"
    assert png_res.coverage_items[0].error_reason == PADDLE_MISSING_REASON
    assert PADDLE_MISSING_REASON in png_res.warnings

    mixed_res = pipeline.process_bytes(
        workspace_id=uuid4(),
        document_id=uuid4(),
        data=mixed_pdf_bytes,
        filename="mixed.pdf",
        storage=storage,
    )
    assert mixed_res.total_units == 2
    assert mixed_res.coverage_items[0].status == "INDEXED"
    assert mixed_res.coverage_items[1].status == "FAILED"
    assert mixed_res.coverage_items[1].error_reason == PADDLE_MISSING_REASON


def test_corrupt_pdf_fails_explicitly_without_crashing(
    isolated_env: dict[str, Path],
    corrupt_pdf_bytes: bytes,
) -> None:
    """Corrupt PDF fails cleanly in pipeline and marks Document + Job FAILED in ingestion_runner."""
    pipeline = DocumentProcessingPipeline()
    with pytest.raises(Exception):
        pipeline.process_bytes(
            workspace_id=uuid4(),
            document_id=uuid4(),
            data=corrupt_pdf_bytes,
            filename="corrupt.pdf",
        )

    storage = LocalStorageBackend(isolated_env["storage_dir"])
    session_factory = get_sync_session_factory()
    ws_id = uuid4()
    doc_id = uuid4()
    job_id = uuid4()
    key = build_safe_storage_key(ws_id, doc_id, "pdf")
    uri = storage.save_bytes(key, corrupt_pdf_bytes, content_type="application/pdf")

    with session_factory() as session:
        session.add(Workspace(id=ws_id, name="Corrupt WS", status="ACTIVE"))
        session.flush()
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws_id,
                filename="corrupt.pdf",
                mime_type="application/pdf",
                file_extension="pdf",
                file_size_bytes=len(corrupt_pdf_bytes),
                sha256_checksum=uuid4().hex + uuid4().hex,
                storage_uri=uri,
                page_count=0,
                ingestion_status="PENDING",
            )
        )
        session.flush()
        session.add(
            ProcessingJob(
                id=job_id,
                workspace_id=ws_id,
                document_id=doc_id,
                job_type="INGESTION",
                status="QUEUED",
                current_stage="UPLOADED",
            )
        )
        session.commit()

    run_document_ingestion(
        document_id=doc_id,
        job_id=job_id,
        session_factory=session_factory,
        storage=storage,
    )

    with session_factory() as session:
        doc = session.get(Document, doc_id)
        job = session.get(ProcessingJob, job_id)
        assert doc is not None and doc.ingestion_status == "FAILED"
        assert job is not None and job.status == "FAILED"
        assert job.current_stage == "DONE"
        assert job.error_details is not None
        assert "message" in job.error_details
