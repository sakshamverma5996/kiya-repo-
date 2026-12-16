from __future__ import annotations

import io
import uuid
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    from app.schemas.extraction_dto import (
        ExtractedCoverageItemDTO,
        ExtractedElementDTO,
        ExtractedPageDTO,
        ExtractionResultDTO,
    )

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _classify_paragraph(para: Any) -> tuple[str, dict[str, Any]]:
    style_name = str(getattr(getattr(para, "style", None), "name", "") or "")
    lower = style_name.lower()
    meta: dict[str, Any] = {"style": style_name} if style_name else {}
    if lower.startswith("heading") or lower == "title" or lower == "subtitle":
        level_part = lower.replace("heading", "").strip()
        if level_part.isdigit():
            meta["heading_level"] = int(level_part)
        return "heading", meta
    if "list" in lower or "bullet" in lower:
        return "list_item", meta
    return "paragraph", meta


def _extract_table_payload(
    table: Any,
) -> tuple[str, dict[str, Any], list[tuple[str, dict[str, Any]]]] | None:
    rows_text: list[list[str]] = []
    for row in table.rows:
        cells = [" ".join(cell.text.split()) for cell in row.cells]
        rows_text.append(cells)

    lines = [" | ".join(r) for r in rows_text if any(c for c in r)]
    if not lines:
        return None
    content = "\n".join(lines)
    col_count = max((len(r) for r in rows_text), default=0)
    table_id = str(uuid.uuid4())
    headers: dict[int, str] = {}
    if rows_text:
        for col_idx, val in enumerate(rows_text[0], start=1):
            if val:
                headers[col_idx] = val

    cell_items: list[tuple[str, dict[str, Any]]] = []
    for row_idx, r_vals in enumerate(rows_text, start=1):
        for col_idx, cell_text in enumerate(r_vals, start=1):
            if not cell_text:
                continue
            cell_items.append(
                (
                    cell_text,
                    {
                        "table_id": table_id,
                        "row_index": row_idx,
                        "column_index": col_idx,
                        "column_header": None if row_idx == 1 else headers.get(col_idx),
                    },
                )
            )

    return (
        content,
        {
            "table_id": table_id,
            "row_count": len(rows_text),
            "col_count": col_count,
            "rows": rows_text,
        },
        cell_items,
    )


def _iter_body_items(doc: Any) -> list[tuple[str, Any]]:
    """Return ('paragraph', Paragraph) / ('table', Table) items in reading order."""
    if hasattr(doc, "iter_inner_content"):
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        items: list[tuple[str, Any]] = []
        for item in doc.iter_inner_content():
            if isinstance(item, Paragraph):
                items.append(("paragraph", item))
            elif isinstance(item, Table):
                items.append(("table", item))
        return items

    items = [("paragraph", p) for p in doc.paragraphs]
    items.extend(("table", t) for t in doc.tables)
    return items


def extract_docx(
    workspace_id: str | UUID,
    document_id: str | UUID,
    data: bytes,
    *,
    chars_per_page: int = 3000,
) -> ExtractionResultDTO:
    """Extract headings, paragraphs, and tables from a DOCX archive in reading order."""
    try:
        from docx import Document
    except ImportError as exc:
        raise RuntimeError(
            "python-docx is not installed in the current environment"
        ) from exc

    from app.schemas.extraction_dto import (
        ExtractedCoverageItemDTO,
        ExtractedElementDTO,
        ExtractedPageDTO,
        ExtractionResultDTO,
    )

    ws_id_str = str(UUID(str(workspace_id)))
    doc_id_str = str(UUID(str(document_id)))
    chars_limit = max(500, int(chars_per_page))

    doc = Document(io.BytesIO(data))
    # Each entry: (primary_text_len, [(el_type, text, meta), ...]) so tables + their cells stay together
    raw_units: list[tuple[int, list[tuple[str, str, dict[str, Any]]]]] = []

    for kind, obj in _iter_body_items(doc):
        if kind == "paragraph":
            text = obj.text.strip()
            if not text:
                continue
            el_type, meta = _classify_paragraph(obj)
            raw_units.append((len(text), [(el_type, text, meta)]))
        elif kind == "table":
            parsed = _extract_table_payload(obj)
            if parsed is not None:
                text, meta, cell_items = parsed
                group: list[tuple[str, str, dict[str, Any]]] = [("table", text, meta)]
                for c_text, c_meta in cell_items:
                    group.append(("table_cell", c_text, c_meta))
                raw_units.append((len(text), group))

    if not raw_units:
        empty_page = ExtractedPageDTO(
            page_number=1,
            sheet_name=None,
            extraction_method="DOCLING",
            raw_text="",
            width=None,
            height=None,
            rendered_image_uri=None,
            ocr_confidence=None,
            elements=[],
            metadata={"parser": "python-docx"},
        )
        empty_cov = ExtractedCoverageItemDTO(
            page_number=1,
            sheet_name=None,
            status="SKIPPED",
            char_count=0,
            element_count=0,
            error_reason="DOCX contains no extractable text or tables",
        )
        return ExtractionResultDTO(
            schema_version="1.0.0",
            workspace_id=ws_id_str,
            document_id=doc_id_str,
            detected_mime_type=DOCX_MIME,
            detected_extension="docx",
            total_units=1,
            pages=[empty_page],
            coverage_items=[empty_cov],
            warnings=["DOCX contains no extractable text or tables"],
        )

    # Group items into logical pages (~chars_per_page) preserving reading order & element integrity
    pages_buckets: list[list[tuple[str, str, dict[str, Any]]]] = []
    current_bucket: list[tuple[str, str, dict[str, Any]]] = []
    current_chars = 0

    for item_len, unit_items in raw_units:
        if current_bucket and (current_chars + item_len > chars_limit):
            pages_buckets.append(current_bucket)
            current_bucket = []
            current_chars = 0
        current_bucket.extend(unit_items)
        current_chars += item_len

    if current_bucket:
        pages_buckets.append(current_bucket)

    pages_out: list[ExtractedPageDTO] = []
    coverage_out: list[ExtractedCoverageItemDTO] = []

    for page_idx, bucket in enumerate(pages_buckets, start=1):
        elements: list[ExtractedElementDTO] = []
        for el_idx, (el_type, content, meta) in enumerate(bucket):
            elements.append(
                ExtractedElementDTO(
                    element_id=str(uuid.uuid4()),
                    document_id=doc_id_str,
                    page_number=page_idx,
                    element_index=el_idx,
                    element_type=el_type,
                    content_text=content,
                    bbox=None,
                    spreadsheet_ref=None,
                    confidence=1.0,
                    metadata=meta,
                )
            )
        raw_text = "\n\n".join(
            el.content_text for el in elements if el.element_type != "table_cell"
        )
        pages_out.append(
            ExtractedPageDTO(
                page_number=page_idx,
                sheet_name=None,
                extraction_method="DOCLING",
                raw_text=raw_text,
                width=None,
                height=None,
                rendered_image_uri=None,
                ocr_confidence=None,
                elements=elements,
                metadata={"parser": "python-docx", "logical_page": True},
            )
        )
        coverage_out.append(
            ExtractedCoverageItemDTO(
                page_number=page_idx,
                sheet_name=None,
                status="INDEXED",
                char_count=len(raw_text),
                element_count=len(elements),
                error_reason=None,
            )
        )

    return ExtractionResultDTO(
        schema_version="1.0.0",
        workspace_id=ws_id_str,
        document_id=doc_id_str,
        detected_mime_type=DOCX_MIME,
        detected_extension="docx",
        total_units=len(pages_out),
        pages=pages_out,
        coverage_items=coverage_out,
        warnings=[],
    )
