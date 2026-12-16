from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from app.schemas.extraction_dto import (
        ExtractedCoverageItemDTO,
        ExtractedElementDTO,
        ExtractedPageDTO,
        ExtractionResultDTO,
    )

_LIST_LINE_RE = re.compile(r"^(?:[\-\*\u2022]|\d+[\.\)])\s+")


def _split_into_logical_pages(text: str, chars_per_page: int) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", normalized) if p.strip()]
    pages: list[str] = []
    current_parts: list[str] = []
    current_len = 0

    for para in paragraphs:
        if len(para) > chars_per_page:
            if current_parts:
                pages.append("\n\n".join(current_parts))
                current_parts = []
                current_len = 0
            # Split oversized single paragraph along line/word boundaries
            start = 0
            while start < len(para):
                end = min(start + chars_per_page, len(para))
                if end < len(para):
                    split_at = para.rfind("\n", start, end)
                    if split_at <= start:
                        split_at = para.rfind(" ", start, end)
                    if split_at > start:
                        end = split_at
                chunk = para[start:end].strip()
                if chunk:
                    pages.append(chunk)
                start = end
                while start < len(para) and para[start].isspace():
                    start += 1
            continue

        if current_parts and (current_len + len(para) + 2 > chars_per_page):
            pages.append("\n\n".join(current_parts))
            current_parts = []
            current_len = 0
        current_parts.append(para)
        current_len += len(para) + 2

    if current_parts:
        pages.append("\n\n".join(current_parts))

    return pages


def extract_text(
    workspace_id: str | UUID,
    document_id: str | UUID,
    data: bytes,
    *,
    chars_per_page: int = 3000,
) -> ExtractionResultDTO:
    """Extract UTF-8 plain text into logical pages (~3,000 chars per page)."""
    from app.schemas.extraction_dto import (
        ExtractedCoverageItemDTO,
        ExtractedElementDTO,
        ExtractedPageDTO,
        ExtractionResultDTO,
    )

    ws_id_str = str(UUID(str(workspace_id)))
    doc_id_str = str(UUID(str(document_id)))
    page_char_limit = max(200, int(chars_per_page))

    decoded = data.decode("utf-8-sig")
    logical_pages = _split_into_logical_pages(decoded, page_char_limit)

    if not logical_pages:
        empty_page = ExtractedPageDTO(
            page_number=1,
            sheet_name=None,
            extraction_method="CSV_TEXT",
            raw_text="",
            width=None,
            height=None,
            rendered_image_uri=None,
            ocr_confidence=None,
            elements=[],
            metadata={"logical_page": True},
        )
        empty_cov = ExtractedCoverageItemDTO(
            page_number=1,
            sheet_name=None,
            status="SKIPPED",
            char_count=0,
            element_count=0,
            error_reason="Text file contains no non-whitespace content",
        )
        return ExtractionResultDTO(
            schema_version="1.0.0",
            workspace_id=ws_id_str,
            document_id=doc_id_str,
            detected_mime_type="text/plain",
            detected_extension="txt",
            total_units=1,
            pages=[empty_page],
            coverage_items=[empty_cov],
            warnings=["Text file contains no non-whitespace content"],
        )

    pages_out: list[ExtractedPageDTO] = []
    coverage_out: list[ExtractedCoverageItemDTO] = []

    for page_num, page_text in enumerate(logical_pages, start=1):
        blocks = [b.strip() for b in re.split(r"\n{2,}", page_text) if b.strip()]
        elements: list[ExtractedElementDTO] = []
        for el_idx, block in enumerate(blocks):
            first_line = block.splitlines()[0].strip()
            el_type = "list_item" if _LIST_LINE_RE.match(first_line) else "paragraph"
            elements.append(
                ExtractedElementDTO(
                    element_id=str(uuid.uuid4()),
                    document_id=doc_id_str,
                    page_number=page_num,
                    element_index=el_idx,
                    element_type=el_type,
                    content_text=block,
                    bbox=None,
                    spreadsheet_ref=None,
                    confidence=1.0,
                    metadata={},
                )
            )

        pages_out.append(
            ExtractedPageDTO(
                page_number=page_num,
                sheet_name=None,
                extraction_method="CSV_TEXT",
                raw_text=page_text,
                width=None,
                height=None,
                rendered_image_uri=None,
                ocr_confidence=None,
                elements=elements,
                metadata={"logical_page": True, "chars_per_page_limit": page_char_limit},
            )
        )
        coverage_out.append(
            ExtractedCoverageItemDTO(
                page_number=page_num,
                sheet_name=None,
                status="INDEXED",
                char_count=len(page_text),
                element_count=len(elements),
                error_reason=None,
            )
        )

    return ExtractionResultDTO(
        schema_version="1.0.0",
        workspace_id=ws_id_str,
        document_id=doc_id_str,
        detected_mime_type="text/plain",
        detected_extension="txt",
        total_units=len(pages_out),
        pages=pages_out,
        coverage_items=coverage_out,
        warnings=[],
    )
