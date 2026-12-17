from __future__ import annotations

import gc
import os
import re
import statistics
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.services.document.storage import StorageBackend, build_page_image_key
from app.services.ocr.paddle_adapter import PaddleOCRAdapter

if TYPE_CHECKING:
    from app.schemas.extraction_dto import (
        ExtractedCoverageItemDTO,
        ExtractedElementDTO,
        ExtractedPageDTO,
        ExtractionResultDTO,
    )

_LIST_ITEM_RE = re.compile(r"^(?:[\u2022\-\*\u25aa\u25cf]|\(?\d+[\.\)]|\(?[a-zA-Z][\.\)])\s+")


class IngestionCancelledError(RuntimeError):
    """Raised when cooperative cancellation is signalled between extraction batches."""


def _read_ingestion_limits(
    batch_pages: int | None,
    max_pages: int | None,
) -> tuple[int, int]:
    settings_obj = None
    try:
        from app.core import config as config_mod

        settings_obj = getattr(config_mod, "settings", None)
        if settings_obj is None and hasattr(config_mod, "get_settings"):
            settings_obj = config_mod.get_settings()
    except Exception:
        settings_obj = None

    def _resolve_int(arg: int | None, key: str, default: int) -> int:
        if arg is not None:
            return max(1, int(arg))
        if settings_obj is not None:
            for attr in (key.lower(), key.upper()):
                if hasattr(settings_obj, attr):
                    val = getattr(settings_obj, attr)
                    if val is not None:
                        return max(1, int(val))
        env_val = os.getenv(key.upper())
        if env_val is not None:
            return max(1, int(env_val))
        return default

    return (
        _resolve_int(batch_pages, "INGESTION_BATCH_PAGES", 25),
        _resolve_int(max_pages, "MAX_WORKSPACE_PAGES", 5000),
    )


def _compute_image_coverage(
    page: Any,
    text_dict: dict[str, Any],
    page_width: float,
    page_height: float,
) -> float:
    page_area = max(page_width * page_height, 1.0)
    rects: list[tuple[float, float, float, float]] = []

    try:
        for info in page.get_image_info(xrefs=False):
            bbox = info.get("bbox")
            if bbox and len(bbox) == 4:
                rects.append((float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])))
    except Exception:
        pass

    if not rects:
        for block in text_dict.get("blocks", []):
            if block.get("type") == 1 and block.get("bbox"):
                b = block["bbox"]
                rects.append((float(b[0]), float(b[1]), float(b[2]), float(b[3])))

    if not rects:
        return 0.0

    # Clamp each bbox to page bounds and sum bounded area (capped at 1.0)
    total_img_area = 0.0
    for x0, y0, x1, y1 in rects:
        cx0 = max(0.0, min(page_width, x0))
        cy0 = max(0.0, min(page_height, y0))
        cx1 = max(0.0, min(page_width, x1))
        cy1 = max(0.0, min(page_height, y1))
        if cx1 > cx0 and cy1 > cy0:
            total_img_area += (cx1 - cx0) * (cy1 - cy0)

    return min(1.0, total_img_area / page_area)


def _bbox_inside_any(
    bbox: tuple[float, float, float, float],
    containers: list[tuple[float, float, float, float]],
    tolerance: float = 2.0,
) -> bool:
    x0, y0, x1, y1 = bbox
    cx = (x0 + x1) / 2.0
    cy = (y0 + y1) / 2.0
    for tx0, ty0, tx1, ty1 in containers:
        if (tx0 - tolerance) <= cx <= (tx1 + tolerance) and (ty0 - tolerance) <= cy <= (
            ty1 + tolerance
        ):
            return True
    return False


def _estimate_body_font_size(blocks: list[dict[str, Any]]) -> float:
    sizes: list[float] = []
    for block in blocks:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                text = str(span.get("text", "")).strip()
                size = span.get("size")
                if text and isinstance(size, (int, float)) and size > 0:
                    sizes.append(float(size))
    if not sizes:
        return 11.0
    return float(statistics.median(sizes))


def _classify_text_block(
    text: str,
    max_font_size: float,
    is_bold: bool,
    body_font_size: float,
) -> str:
    first_line = text.splitlines()[0].strip() if text else ""
    if _LIST_ITEM_RE.match(first_line):
        return "list_item"
    if max_font_size >= body_font_size * 1.18:
        return "heading"
    if is_bold and len(text) <= 140 and "\n" not in text and max_font_size >= body_font_size:
        return "heading"
    return "paragraph"


def _extract_tables(
    page: Any,
) -> list[
    tuple[
        tuple[float, float, float, float],
        str,
        dict[str, Any],
        list[tuple[str, tuple[float, float, float, float] | None, dict[str, Any]]],
    ]
]:
    extracted: list[
        tuple[
            tuple[float, float, float, float],
            str,
            dict[str, Any],
            list[tuple[str, tuple[float, float, float, float] | None, dict[str, Any]]],
        ]
    ] = []
    if not hasattr(page, "find_tables"):
        return extracted
    try:
        table_finder = page.find_tables()
        tables = getattr(table_finder, "tables", None) or []
        for tbl in tables:
            bbox = tuple(float(v) for v in tbl.bbox)
            rows = tbl.extract() or []
            cleaned_rows: list[list[str]] = []
            for row in rows:
                cleaned_rows.append([str(cell or "").strip().replace("\n", " ") for cell in row])
            text_lines = [" | ".join(r) for r in cleaned_rows if any(c for c in r)]
            table_text = "\n".join(text_lines).strip()
            if not table_text:
                continue

            table_id = str(uuid.uuid4())
            headers: dict[int, str] = {}
            if cleaned_rows:
                for col_idx, cell_val in enumerate(cleaned_rows[0], start=1):
                    if cell_val:
                        headers[col_idx] = cell_val

            tbl_row_objs = getattr(tbl, "rows", None) or []
            cell_items: list[
                tuple[str, tuple[float, float, float, float] | None, dict[str, Any]]
            ] = []
            for row_idx, row_vals in enumerate(cleaned_rows, start=1):
                row_cell_rects = (
                    getattr(tbl_row_objs[row_idx - 1], "cells", None)
                    if row_idx - 1 < len(tbl_row_objs)
                    else None
                )
                for col_idx, cell_text in enumerate(row_vals, start=1):
                    if not cell_text:
                        continue
                    cell_bbox: tuple[float, float, float, float] | None = bbox
                    if row_cell_rects and col_idx - 1 < len(row_cell_rects):
                        raw_rect = row_cell_rects[col_idx - 1]
                        if raw_rect and len(raw_rect) == 4:
                            cell_bbox = (
                                float(raw_rect[0]),
                                float(raw_rect[1]),
                                float(raw_rect[2]),
                                float(raw_rect[3]),
                            )
                    cell_items.append(
                        (
                            cell_text,
                            cell_bbox,
                            {
                                "table_id": table_id,
                                "row_index": row_idx,
                                "column_index": col_idx,
                                "column_header": None if row_idx == 1 else headers.get(col_idx),
                            },
                        )
                    )

            extracted.append(
                (
                    bbox,
                    table_text,
                    {
                        "table_id": table_id,
                        "row_count": len(cleaned_rows),
                        "col_count": max((len(r) for r in cleaned_rows), default=0),
                        "rows": cleaned_rows,
                    },
                    cell_items,
                )
            )
    except Exception:
        return []
    return extracted


def extract_pdf(
    workspace_id: str | UUID,
    document_id: str | UUID,
    data: bytes | None = None,
    *,
    file_path: Path | None = None,
    force_ocr: bool = False,
    storage: StorageBackend | None = None,
    batch_pages: int | None = None,
    max_pages: int | None = None,
    ocr_adapter: PaddleOCRAdapter | None = None,
    skip_pages: set[int] | None = None,
    progress_callback: Callable[[int, int, int], None] | None = None,
    batch_callback: Callable[
        [int, int, int, list[ExtractedPageDTO], list[ExtractedCoverageItemDTO], list[str]],
        None,
    ]
    | None = None,
    cancel_check: Callable[[], bool] | None = None,
    vision_ocr_fn: Callable[[bytes, int], tuple[str, float]] | None = None,
) -> ExtractionResultDTO:
    """Extract 1-indexed pages, pt bboxes, tables, previews, and scanned-page OCR from a PDF."""
    if data is None and file_path is None:
        raise ValueError("Either data or file_path must be provided to extract_pdf")

    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz
        except ImportError as exc:
            raise RuntimeError(
                "PyMuPDF (pymupdf/fitz) is not installed in the current environment"
            ) from exc

    from app.schemas.extraction_dto import (
        BoundingBoxDTO,
        ExtractedCoverageItemDTO,
        ExtractedElementDTO,
        ExtractedPageDTO,
        ExtractionResultDTO,
    )

    ws_id_str = str(UUID(str(workspace_id)))
    doc_id_str = str(UUID(str(document_id)))
    batch_size, effective_max_pages = _read_ingestion_limits(batch_pages, max_pages)
    adapter = ocr_adapter or PaddleOCRAdapter()
    skipped_page_set = set(skip_pages) if skip_pages else set()

    pages_out: list[ExtractedPageDTO] = []
    coverage_out: list[ExtractedCoverageItemDTO] = []
    warnings: list[str] = []

    doc = fitz.open(str(file_path)) if file_path is not None else fitz.open(stream=data, filetype="pdf")
    try:
        total_pages = len(doc)
        if total_pages == 0:
            warnings.append("PDF document contains 0 pages")
            return ExtractionResultDTO(
                schema_version="1.0.0",
                workspace_id=ws_id_str,
                document_id=doc_id_str,
                detected_mime_type="application/pdf",
                detected_extension="pdf",
                total_units=0,
                pages=[],
                coverage_items=[],
                warnings=warnings,
            )

        if total_pages > effective_max_pages:
            warnings.append(
                f"Document page count ({total_pages}) exceeds max page bound ({effective_max_pages}); "
                "pages past the limit are explicitly marked FAILED."
            )

        processed_count = 0
        failed_count = 0

        for batch_start in range(0, total_pages, batch_size):
            if cancel_check is not None and cancel_check():
                raise IngestionCancelledError(
                    f"PDF extraction cancelled before batch starting at page {batch_start + 1}"
                )
            batch_end = min(batch_start + batch_size, total_pages)
            batch_pages_out: list[ExtractedPageDTO] = []
            batch_cov_out: list[ExtractedCoverageItemDTO] = []
            batch_warnings: list[str] = []

            for page_idx in range(batch_start, batch_end):
                page_number = page_idx + 1
                if page_number in skipped_page_set:
                    processed_count += 1
                    continue

                if page_number > effective_max_pages:
                    err = (
                        f"Page {page_number} exceeds max page bound ({effective_max_pages})"
                    )
                    batch_pages_out.append(
                        ExtractedPageDTO(
                            page_number=page_number,
                            sheet_name=None,
                            extraction_method="PYMUPDF",
                            raw_text="",
                            width=None,
                            height=None,
                            rendered_image_uri=None,
                            ocr_confidence=None,
                            elements=[],
                            metadata={"error": err},
                        )
                    )
                    batch_cov_out.append(
                        ExtractedCoverageItemDTO(
                            page_number=page_number,
                            sheet_name=None,
                            status="FAILED",
                            char_count=0,
                            element_count=0,
                            error_reason=err,
                        )
                    )
                    failed_count += 1
                    continue

                try:
                    page = doc[page_idx]
                    width = float(page.rect.width)
                    height = float(page.rect.height)

                    rendered_uri: str | None = None
                    preview_png_bytes: bytes | None = None
                    if storage is not None:
                        pix = page.get_pixmap(dpi=150)
                        preview_png_bytes = pix.tobytes("png")
                        rendered_uri = storage.save_bytes(
                            build_page_image_key(ws_id_str, doc_id_str, page_number),
                            preview_png_bytes,
                            content_type="image/png",
                        )

                    text_dict = page.get_text("dict", sort=True)
                    native_raw = page.get_text("text") or ""
                    native_char_count = len(native_raw.strip())
                    image_coverage = _compute_image_coverage(
                        page, text_dict, width, height
                    )
                    is_scanned = native_char_count < 50 and image_coverage >= 0.70

                    if force_ocr or is_scanned:
                        ocr_png = preview_png_bytes
                        if ocr_png is None:
                            ocr_pix = page.get_pixmap(dpi=200)
                            ocr_png = ocr_pix.tobytes("png")
                        ocr_kwargs: dict[str, Any] = {
                            "image_bytes": ocr_png,
                            "document_id": doc_id_str,
                            "page_number": page_number,
                            "rendered_image_uri": rendered_uri,
                            "width": width,
                            "height": height,
                        }
                        if vision_ocr_fn is not None:
                            ocr_kwargs["vision_ocr_fn"] = vision_ocr_fn
                        ocr_page, ocr_cov = adapter.ocr_image_bytes(**ocr_kwargs)
                        ocr_page.metadata.update(
                            {
                                "native_char_count": native_char_count,
                                "image_coverage": round(image_coverage, 4),
                                "force_ocr": force_ocr,
                            }
                        )
                        batch_pages_out.append(ocr_page)
                        batch_cov_out.append(ocr_cov)
                        if ocr_cov.status == "FAILED":
                            failed_count += 1
                            if ocr_cov.error_reason:
                                batch_warnings.append(
                                    f"Page {page_number}: {ocr_cov.error_reason}"
                                )
                        else:
                            processed_count += 1
                        continue

                    # Digital page extraction
                    tables = _extract_tables(page)
                    table_rects = [tbl[0] for tbl in tables]
                    raw_blocks = text_dict.get("blocks", [])
                    body_font_size = _estimate_body_font_size(raw_blocks)

                    candidates: list[
                        tuple[
                            float,
                            float,
                            str,
                            str,
                            tuple[float, float, float, float] | None,
                            dict[str, Any],
                        ]
                    ] = []

                    for t_bbox, t_text, t_meta, t_cells in tables:
                        candidates.append(
                            (t_bbox[1], t_bbox[0], "table", t_text, t_bbox, t_meta)
                        )
                        for c_text, c_bbox, c_meta in t_cells:
                            sort_y = c_bbox[1] if c_bbox else t_bbox[1]
                            sort_x = c_bbox[0] if c_bbox else t_bbox[0]
                            candidates.append(
                                (sort_y, sort_x, "table_cell", c_text, c_bbox, c_meta)
                            )

                    for block in raw_blocks:
                        if block.get("type") != 0:
                            continue
                        b = block.get("bbox")
                        if not b or len(b) != 4:
                            continue
                        bbox_tuple = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
                        if table_rects and _bbox_inside_any(bbox_tuple, table_rects):
                            continue

                        line_texts: list[str] = []
                        max_size = 0.0
                        any_bold = False
                        for line in block.get("lines", []):
                            span_parts: list[str] = []
                            for span in line.get("spans", []):
                                stext = str(span.get("text", ""))
                                if stext:
                                    span_parts.append(stext)
                                ssize = span.get("size")
                                if isinstance(ssize, (int, float)):
                                    max_size = max(max_size, float(ssize))
                                flags = int(span.get("flags", 0))
                                font_name = str(span.get("font", "")).lower()
                                if (flags & 16) or "bold" in font_name:
                                    any_bold = True
                            joined_line = "".join(span_parts).strip()
                            if joined_line:
                                line_texts.append(joined_line)

                        block_text = "\n".join(line_texts).strip()
                        if not block_text:
                            continue

                        el_type = _classify_text_block(
                            block_text,
                            max_size or body_font_size,
                            any_bold,
                            body_font_size,
                        )
                        candidates.append(
                            (
                                bbox_tuple[1],
                                bbox_tuple[0],
                                el_type,
                                block_text,
                                bbox_tuple,
                                {
                                    "font_size": round(max_size or body_font_size, 2),
                                    "is_bold": any_bold,
                                },
                            )
                        )

                    candidates.sort(key=lambda item: (round(item[0], 2), round(item[1], 2)))
                    elements: list[ExtractedElementDTO] = []
                    for el_idx, (_, _, el_type, content, bbox_t, meta) in enumerate(candidates):
                        elements.append(
                            ExtractedElementDTO(
                                element_id=str(uuid.uuid4()),
                                document_id=doc_id_str,
                                page_number=page_number,
                                element_index=el_idx,
                                element_type=el_type,
                                content_text=content,
                                bbox=(
                                    BoundingBoxDTO(
                                        x0=bbox_t[0],
                                        y0=bbox_t[1],
                                        x1=bbox_t[2],
                                        y1=bbox_t[3],
                                        unit="pt",
                                    )
                                    if bbox_t is not None
                                    else None
                                ),
                                spreadsheet_ref=None,
                                confidence=1.0,
                                metadata=meta,
                            )
                        )

                    full_text = "\n\n".join(
                        el.content_text for el in elements if el.element_type != "table_cell"
                    ).strip()
                    if not full_text and native_raw.strip():
                        full_text = native_raw.strip()

                    batch_pages_out.append(
                        ExtractedPageDTO(
                            page_number=page_number,
                            sheet_name=None,
                            extraction_method="PYMUPDF",
                            raw_text=full_text,
                            width=width,
                            height=height,
                            rendered_image_uri=rendered_uri,
                            ocr_confidence=None,
                            elements=elements,
                            metadata={
                                "native_char_count": native_char_count,
                                "image_coverage": round(image_coverage, 4),
                            },
                        )
                    )
                    if full_text or elements:
                        batch_cov_out.append(
                            ExtractedCoverageItemDTO(
                                page_number=page_number,
                                sheet_name=None,
                                status="INDEXED",
                                char_count=len(full_text),
                                element_count=len(elements),
                                error_reason=None,
                            )
                        )
                    else:
                        batch_cov_out.append(
                            ExtractedCoverageItemDTO(
                                page_number=page_number,
                                sheet_name=None,
                                status="SKIPPED",
                                char_count=0,
                                element_count=0,
                                error_reason="Blank page or no extractable native text",
                            )
                        )
                    processed_count += 1
                except Exception as exc:
                    err_msg = f"Failed to extract page {page_number}: {exc}"
                    batch_warnings.append(err_msg)
                    batch_pages_out.append(
                        ExtractedPageDTO(
                            page_number=page_number,
                            sheet_name=None,
                            extraction_method="PYMUPDF",
                            raw_text="",
                            width=None,
                            height=None,
                            rendered_image_uri=None,
                            ocr_confidence=None,
                            elements=[],
                            metadata={"error": str(exc)},
                        )
                    )
                    batch_cov_out.append(
                        ExtractedCoverageItemDTO(
                            page_number=page_number,
                            sheet_name=None,
                            status="FAILED",
                            char_count=0,
                            element_count=0,
                            error_reason=err_msg,
                        )
                    )
                    failed_count += 1

            if batch_callback is not None:
                if batch_pages_out or batch_cov_out or batch_warnings:
                    batch_callback(
                        batch_start + 1,
                        batch_end,
                        total_pages,
                        batch_pages_out,
                        batch_cov_out,
                        batch_warnings,
                    )
                if batch_warnings:
                    warnings.extend(batch_warnings)
            else:
                pages_out.extend(batch_pages_out)
                coverage_out.extend(batch_cov_out)
                warnings.extend(batch_warnings)

            if progress_callback is not None:
                progress_callback(processed_count, failed_count, total_pages)
            batch_pages_out.clear()
            batch_cov_out.clear()
            batch_warnings.clear()
            gc.collect()

        return ExtractionResultDTO(
            schema_version="1.0.0",
            workspace_id=ws_id_str,
            document_id=doc_id_str,
            detected_mime_type="application/pdf",
            detected_extension="pdf",
            total_units=total_pages,
            pages=pages_out,
            coverage_items=coverage_out,
            warnings=warnings,
        )
    finally:
        doc.close()
