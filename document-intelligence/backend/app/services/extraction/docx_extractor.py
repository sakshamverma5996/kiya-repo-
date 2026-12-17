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


def _has_numbering_xml(para: Any) -> bool:
    p_elm = getattr(para, "_p", None)
    if p_elm is None:
        return False
    p_pr = getattr(p_elm, "pPr", None)
    if p_pr is None:
        return False
    return getattr(p_pr, "numPr", None) is not None


def _extract_textbox_texts(para: Any) -> list[str]:
    """Extract paragraph text inside Word text boxes (w:txbxContent) so none is dropped."""
    p_elm = getattr(para, "_p", None)
    if p_elm is None or not hasattr(p_elm, "xpath"):
        return []
    try:
        txbx_nodes = p_elm.xpath(".//*[local-name()='txbxContent']//*[local-name()='p']")
    except Exception:
        return []
    texts: list[str] = []
    for p_node in txbx_nodes:
        try:
            t_nodes = p_node.xpath(".//*[local-name()='t']/text()")
        except Exception:
            continue
        joined = "".join(str(t) for t in t_nodes).strip()
        if joined:
            texts.append(joined)
    return texts


def _classify_paragraph(para: Any) -> tuple[str, dict[str, Any]]:
    style_name = str(getattr(getattr(para, "style", None), "name", "") or "")
    lower = style_name.lower()
    meta: dict[str, Any] = {"style": style_name} if style_name else {}
    if lower.startswith("heading") or lower == "title" or lower == "subtitle":
        level_part = lower.replace("heading", "").strip()
        if level_part.isdigit():
            meta["heading_level"] = int(level_part)
        elif lower == "title":
            meta["heading_level"] = 1
        elif lower == "subtitle":
            meta["heading_level"] = 2
        return "heading", meta
    if "list" in lower or "bullet" in lower or _has_numbering_xml(para):
        return "list_item", meta
    return "paragraph", meta


def _extract_table_payload(
    table: Any,
    *,
    section_heading: str | None = None,
    section_part: str | None = None,
) -> list[tuple[str, dict[str, Any], list[tuple[str, dict[str, Any]]]]]:
    payloads: list[tuple[str, dict[str, Any], list[tuple[str, dict[str, Any]]]]] = []
    rows_text: list[list[str]] = []
    nested_tables: list[Any] = []
    for row in table.rows:
        cells: list[str] = []
        seen_tcs: set[int] = set()
        for cell in row.cells:
            cell_text = " ".join(cell.text.split())
            cells.append(cell_text)
            tc_id = id(getattr(cell, "_tc", cell))
            if tc_id not in seen_tcs:
                seen_tcs.add(tc_id)
                for nested in getattr(cell, "tables", ()) or ():
                    nested_tables.append(nested)
        rows_text.append(cells)

    lines = [" | ".join(r) for r in rows_text if any(c for c in r)]
    if lines:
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
                c_meta: dict[str, Any] = {
                    "table_id": table_id,
                    "row_index": row_idx,
                    "column_index": col_idx,
                    "column_header": None if row_idx == 1 else headers.get(col_idx),
                }
                if section_heading:
                    c_meta["section_heading"] = section_heading
                if section_part:
                    c_meta["section_part"] = section_part
                cell_items.append((cell_text, c_meta))

        t_meta: dict[str, Any] = {
            "table_id": table_id,
            "row_count": len(rows_text),
            "col_count": col_count,
            "rows": rows_text,
        }
        if section_heading:
            t_meta["section_heading"] = section_heading
        if section_part:
            t_meta["section_part"] = section_part
        payloads.append((content, t_meta, cell_items))

    for nested in nested_tables:
        payloads.extend(
            _extract_table_payload(
                nested,
                section_heading=section_heading,
                section_part=section_part,
            )
        )
    return payloads


def _iter_section_header_footer_items(
    doc: Any, part_name: str
) -> list[tuple[str, Any]]:
    """Collect unique non-empty header or footer paragraphs/tables across document sections."""
    items: list[tuple[str, Any]] = []
    seen_texts: set[str] = set()
    for section in getattr(doc, "sections", ()) or ():
        candidates = (
            getattr(section, part_name, None),
            getattr(section, f"first_page_{part_name}", None),
            getattr(section, f"even_page_{part_name}", None),
        )
        for container in candidates:
            if container is None or getattr(container, "is_linked_to_previous", False):
                continue
            for p in getattr(container, "paragraphs", ()) or ():
                txt = p.text.strip()
                if txt and txt not in seen_texts:
                    seen_texts.add(txt)
                    items.append(("paragraph", p))
            for t in getattr(container, "tables", ()) or ():
                items.append(("table", t))
    return items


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
    current_heading: str | None = None

    def _append_items(items: list[tuple[str, Any]], *, section_part: str | None = None) -> None:
        nonlocal current_heading
        for kind, obj in items:
            if kind == "paragraph":
                text = obj.text.strip()
                if text:
                    el_type, meta = _classify_paragraph(obj)
                    if section_part:
                        meta["section_part"] = section_part
                    if el_type == "heading":
                        current_heading = text
                    elif current_heading:
                        meta["section_heading"] = current_heading
                    raw_units.append((len(text), [(el_type, text, meta)]))
                for tb_text in _extract_textbox_texts(obj):
                    tb_meta: dict[str, Any] = {"textbox": True}
                    if section_part:
                        tb_meta["section_part"] = section_part
                    if current_heading:
                        tb_meta["section_heading"] = current_heading
                    raw_units.append((len(tb_text), [("paragraph", tb_text, tb_meta)]))
            elif kind == "table":
                for text, meta, cell_items in _extract_table_payload(
                    obj, section_heading=current_heading, section_part=section_part
                ):
                    group: list[tuple[str, str, dict[str, Any]]] = [("table", text, meta)]
                    for c_text, c_meta in cell_items:
                        group.append(("table_cell", c_text, c_meta))
                    raw_units.append((len(text), group))

    _append_items(_iter_section_header_footer_items(doc, "header"), section_part="header")
    _append_items(_iter_body_items(doc))
    _append_items(_iter_section_header_footer_items(doc, "footer"), section_part="footer")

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
