"""Shared pytest fixtures and binary sample builders for Phase 1 QA suites."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Generator
import io
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from app.core.config import get_settings
from app.core.database import (
    get_sync_engine,
    reset_db_engines,
)
from app.main import create_app
from app.models import Base

TESTS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = TESTS_DIR.parent
PROJECT_ROOT = BACKEND_DIR.parent
SHARED_DIR = PROJECT_ROOT / "shared"


def build_sample_png_bytes(width: int = 240, height: int = 120) -> bytes:
    """Create a valid RGB PNG image in memory."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (width, height), color=(245, 248, 252))
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, width - 10, height - 10], outline=(30, 64, 175), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_sample_jpeg_bytes(width: int = 120, height: int = 80) -> bytes:
    """Create a valid JPEG image in memory."""
    from PIL import Image

    img = Image.new("RGB", (width, height), color=(220, 230, 240))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def build_sample_tiff_bytes(width: int = 120, height: int = 80) -> bytes:
    """Create a valid TIFF image in memory."""
    from PIL import Image

    img = Image.new("RGB", (width, height), color=(235, 240, 245))
    buf = io.BytesIO()
    img.save(buf, format="TIFF")
    return buf.getvalue()


def build_sample_pdf_bytes() -> bytes:
    """Create a 2-page digital PDF containing headings, paragraphs, list items, and a bordered table."""
    import pymupdf as fitz

    doc = fitz.open()
    try:
        # Page 1: Heading, paragraph, list item, and drawn table
        page1 = doc.new_page(width=612, height=792)
        page1.insert_text((50, 60), "Quarterly Financial Report", fontsize=18, fontname="helv")
        page1.insert_text(
            (50, 95),
            "Acme Corp generated $12.5M in Q1 2026 revenue across North America.",
            fontsize=11,
            fontname="helv",
        )
        page1.insert_text(
            (50, 120),
            "- Operating margin improved by 3.2% year over year.",
            fontsize=11,
            fontname="helv",
        )

        # Draw a crisp 3x3 bordered table so PyMuPDF find_tables() detects it reliably
        x_cols = [50, 210, 360, 510]
        y_rows = [160, 190, 220, 250]
        for y in y_rows:
            page1.draw_line((x_cols[0], y), (x_cols[-1], y))
        for x in x_cols:
            page1.draw_line((x, y_rows[0]), (x, y_rows[-1]))

        table_data = [
            ["Metric", "Q1 2026", "Q2 2026"],
            ["Revenue", "$12.5M", "$14.0M"],
            ["Expenses", "$8.0M", "$8.5M"],
        ]
        for r_idx, row in enumerate(table_data):
            for c_idx, cell_text in enumerate(row):
                page1.insert_text(
                    (x_cols[c_idx] + 8, y_rows[r_idx] + 20),
                    cell_text,
                    fontsize=10,
                    fontname="helv",
                )

        # Page 2: Second page with heading and paragraph
        page2 = doc.new_page(width=612, height=792)
        page2.insert_text((50, 60), "Operational Risk Summary", fontsize=17, fontname="helv")
        page2.insert_text(
            (50, 95),
            "Supply chain lead times averaged 14 days during Q1 2026 with 99.4% fulfillment.",
            fontsize=11,
            fontname="helv",
        )
        return doc.tobytes()
    finally:
        doc.close()


def build_mixed_digital_and_scanned_pdf_bytes() -> bytes:
    """Create a 2-page PDF: page 1 digital text, page 2 full-page scanned image (no native text)."""
    import pymupdf as fitz

    doc = fitz.open()
    try:
        p1 = doc.new_page(width=612, height=792)
        p1.insert_text((50, 60), "Executive Overview", fontsize=18, fontname="helv")
        p1.insert_text(
            (50, 95),
            "Total global headcount reached 420 full-time employees as of Q1 2026.",
            fontsize=11,
            fontname="helv",
        )

        p2 = doc.new_page(width=612, height=792)
        scan_png = build_sample_png_bytes(width=600, height=780)
        p2.insert_image(fitz.Rect(10, 10, 602, 782), stream=scan_png)
        return doc.tobytes()
    finally:
        doc.close()


def build_corrupt_pdf_bytes() -> bytes:
    """Create bytes with a PDF magic header followed by invalid binary data."""
    return b"%PDF-1.7\n%corrupted-stream-missing-xref-and-trailer\n\x00\xff\xfe\xfd"


def build_sample_xlsx_bytes() -> bytes:
    """Create a multi-sheet XLSX workbook with headers, numbers, and formulas."""
    import openpyxl

    wb = openpyxl.Workbook()
    ws_rev = wb.active
    ws_rev.title = "Revenue"
    ws_rev.append(["Quarter", "Revenue", "Cost", "Profit"])
    ws_rev.append(["Q1", 1000, 600, "=B2-C2"])
    ws_rev.append(["Q2", 1500, 800, "=B3-C3"])
    ws_rev.append(["Total", "=SUM(B2:B3)", "=SUM(C2:C3)", "=SUM(D2:D3)"])

    ws_meta = wb.create_sheet(title="Metadata")
    ws_meta.append(["Key", "Value"])
    ws_meta.append(["Currency", "USD"])
    ws_meta.append(["FiscalYear", 2026])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_sample_csv_bytes() -> bytes:
    """Create a UTF-8 comma-delimited CSV payload."""
    content = (
        "department,budget_usd,headcount\n"
        "Engineering,2400000,24\n"
        "Sales,1200000,12\n"
        "Operations,850000,9\n"
    )
    return content.encode("utf-8")


def build_sample_docx_bytes() -> bytes:
    """Create a DOCX archive with heading, paragraph, list item, and table."""
    from docx import Document

    doc = Document()
    doc.add_heading("Service Level Agreement", level=1)
    doc.add_paragraph("Monthly uptime commitment is 99.95% across production regions.")
    doc.add_paragraph("P1 incident response time target is 15 minutes.", style="List Bullet")

    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Severity"
    table.cell(0, 1).text = "Response Target"
    table.cell(1, 0).text = "P1"
    table.cell(1, 1).text = "15 minutes"

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def build_sample_multipage_txt_bytes() -> bytes:
    """Create a multi-paragraph UTF-8 text payload exceeding 3,000 chars for multi-page splitting."""
    paragraphs = [
        f"Section {idx}: " + ("Evidence-first document intelligence preserves exact provenance. " * 14)
        for idx in range(1, 7)
    ]
    paragraphs.append("- Verification gate requires page-level citation grounding.")
    return "\n\n".join(paragraphs).encode("utf-8")


def _configure_isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    db_path = tmp_path / "test_doc_intel.db"
    storage_dir = tmp_path / "storage"
    storage_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("DATABASE_URL_SYNC", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("POSTGRES_PASSWORD", "")
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_PATH", str(storage_dir))
    monkeypatch.setenv("EXECUTION_MODE", "inprocess")
    monkeypatch.setenv("INTEGRITY_MODE", "demo")
    monkeypatch.setenv("MAX_UPLOAD_FILE_MB", "10")
    get_settings.cache_clear()
    return {"db_path": db_path, "storage_dir": storage_dir}


@pytest.fixture
def isolated_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[dict[str, Path], None, None]:
    """Isolated temp SQLite DB + temp LOCAL_STORAGE_PATH for synchronous tests."""
    paths = _configure_isolated_env(tmp_path, monkeypatch)
    asyncio.run(reset_db_engines())

    sync_engine = get_sync_engine()
    Base.metadata.create_all(bind=sync_engine)
    try:
        yield paths
    finally:
        asyncio.run(reset_db_engines())
        get_settings.cache_clear()


@pytest.fixture
async def async_isolated_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[dict[str, Path], None]:
    """Isolated temp SQLite DB + temp LOCAL_STORAGE_PATH for async tests."""
    paths = _configure_isolated_env(tmp_path, monkeypatch)
    await reset_db_engines()

    sync_engine = get_sync_engine()
    Base.metadata.create_all(bind=sync_engine)
    try:
        yield paths
    finally:
        await reset_db_engines()
        get_settings.cache_clear()


@pytest.fixture
def app_instance(isolated_env: dict[str, Path]) -> FastAPI:
    """FastAPI app wired to isolated SQLite DB and local storage."""
    return create_app()


@pytest.fixture
def client(app_instance: FastAPI) -> Generator[TestClient, None, None]:
    """Synchronous FastAPI TestClient running lifespan and BackgroundTasks cleanly."""
    with TestClient(app_instance) as test_client:
        yield test_client


@pytest.fixture
async def async_client(
    async_isolated_env: dict[str, Path],
) -> AsyncGenerator[httpx.AsyncClient, None]:
    """Async httpx client bound to an isolated FastAPI app instance."""
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest.fixture
def sample_pdf_bytes() -> bytes:
    return build_sample_pdf_bytes()


@pytest.fixture
def mixed_pdf_bytes() -> bytes:
    return build_mixed_digital_and_scanned_pdf_bytes()


@pytest.fixture
def corrupt_pdf_bytes() -> bytes:
    return build_corrupt_pdf_bytes()


@pytest.fixture
def sample_xlsx_bytes() -> bytes:
    return build_sample_xlsx_bytes()


@pytest.fixture
def sample_csv_bytes() -> bytes:
    return build_sample_csv_bytes()


@pytest.fixture
def sample_docx_bytes() -> bytes:
    return build_sample_docx_bytes()


@pytest.fixture
def sample_txt_bytes() -> bytes:
    return build_sample_multipage_txt_bytes()


@pytest.fixture
def sample_png_bytes() -> bytes:
    return build_sample_png_bytes()
