from __future__ import annotations

import importlib.util
import io
import os
import sys
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.services.document.storage import StorageBackend, build_page_image_key

if TYPE_CHECKING:
    from app.schemas.extraction_dto import (
        ExtractedCoverageItemDTO,
        ExtractedPageDTO,
        ExtractionResultDTO,
    )

PADDLE_MISSING_REASON = "PaddleOCR runtime not installed in current environment"


def is_paddleocr_available() -> bool:
    """Return True when the paddleocr package is importable in this environment."""
    if "paddleocr" in sys.modules:
        return True
    return importlib.util.find_spec("paddleocr") is not None


def _read_image_dimensions(image_bytes: bytes) -> tuple[float | None, float | None]:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            return float(img.width), float(img.height)
    except Exception:
        return None, None


def _to_png_bytes(image_bytes: bytes, detected_extension: str) -> bytes:
    if detected_extension == "png":
        return image_bytes
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return image_bytes


def _clamp_confidence(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _extract_bbox_from_polygon(polygon: Any) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for pt in polygon:
        xs.append(float(pt[0]))
        ys.append(float(pt[1]))
    return min(xs), min(ys), max(xs), max(ys)


class PaddleOCRAdapter:
    """Public-API adapter around PaddleOCR with honest unavailability handling."""

    def __init__(
        self,
        lang: str | None = None,
        use_angle_cls: bool = True,
    ) -> None:
        resolved_lang = lang
        if resolved_lang is None:
            try:
                from app.core import config as config_mod

                settings = getattr(config_mod, "settings", None)
                if settings is None and hasattr(config_mod, "get_settings"):
                    settings = config_mod.get_settings()
                if settings is not None:
                    resolved_lang = getattr(settings, "OCR_LANGUAGE", None) or getattr(
                        settings, "ocr_language", None
                    )
            except Exception:
                resolved_lang = None
        self.lang = str(resolved_lang or os.getenv("OCR_LANGUAGE", "en"))
        self.use_angle_cls = use_angle_cls
        self._engine: Any | None = None

    def _get_engine(self) -> Any:
        if self._engine is None:
            from paddleocr import PaddleOCR

            self._engine = PaddleOCR(
                use_angle_cls=self.use_angle_cls,
                lang=self.lang,
                show_log=False,
            )
        return self._engine

    def _run_raw_ocr(self, image_bytes: bytes) -> list[tuple[Any, str, float]]:
        engine = self._get_engine()
        image_input: Any = image_bytes
        try:
            import numpy as np
            from PIL import Image

            with Image.open(io.BytesIO(image_bytes)) as img:
                image_input = np.asarray(img.convert("RGB"))
        except ImportError:
            pass

        raw_result = engine.ocr(image_input, cls=self.use_angle_cls)
        lines: list[tuple[Any, str, float]] = []
        if not raw_result:
            return lines

        # PaddleOCR returns list[list[[polygon, (text, conf)]]] per image
        page_entries = raw_result[0] if isinstance(raw_result[0], list) else raw_result
        if not page_entries:
            return lines

        for entry in page_entries:
            if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                continue
            polygon, text_info = entry[0], entry[1]
            if not isinstance(text_info, (list, tuple)) or len(text_info) < 2:
                continue
            text = str(text_info[0]).strip()
            conf = _clamp_confidence(float(text_info[1]))
            if text:
                lines.append((polygon, text, conf))
        return lines

    def _run_vision_fallback(
        self,
        *,
        vision_ocr_fn: Callable[[bytes, int], tuple[str, float]],
        image_bytes: bytes,
        doc_id_str: str,
        page_number: int,
        sheet_name: str | None,
        rendered_image_uri: str | None,
        width: float | None,
        height: float | None,
    ) -> tuple[ExtractedPageDTO, ExtractedCoverageItemDTO]:
        from app.schemas.extraction_dto import (
            BoundingBoxDTO,
            ExtractedCoverageItemDTO,
            ExtractedElementDTO,
            ExtractedPageDTO,
        )

        try:
            raw_vision_text, raw_vision_conf = vision_ocr_fn(image_bytes, page_number)
        except Exception as exc:
            page = ExtractedPageDTO(
                page_number=page_number,
                sheet_name=sheet_name,
                extraction_method="PADDLEOCR",
                raw_text="",
                width=width,
                height=height,
                rendered_image_uri=rendered_image_uri,
                ocr_confidence=None,
                elements=[],
                metadata={
                    "ocr_available": True,
                    "ocr_engine": "grok_vision",
                    "vision_fallback": True,
                    "ocr_error": str(exc),
                    "lang": self.lang,
                },
            )
            coverage = ExtractedCoverageItemDTO(
                page_number=page_number,
                sheet_name=sheet_name,
                status="FAILED",
                char_count=0,
                element_count=0,
                error_reason=f"Vision OCR fallback failed on page {page_number}: {exc}",
            )
            return page, coverage

        cleaned_text = str(raw_vision_text or "").strip()
        conf = _clamp_confidence(float(raw_vision_conf))
        bbox = (
            BoundingBoxDTO(x0=0.0, y0=0.0, x1=float(width), y1=float(height), unit="px")
            if width is not None and height is not None and width > 0 and height > 0
            else None
        )

        elements: list[ExtractedElementDTO] = []
        if cleaned_text:
            blocks = [b.strip() for b in cleaned_text.split("\n\n") if b.strip()]
            if not blocks:
                blocks = [cleaned_text]
            for idx, block in enumerate(blocks):
                elements.append(
                    ExtractedElementDTO(
                        element_id=str(uuid.uuid4()),
                        document_id=doc_id_str,
                        page_number=page_number,
                        element_index=idx,
                        element_type="ocr_block",
                        content_text=block,
                        bbox=bbox,
                        spreadsheet_ref=None,
                        confidence=conf,
                        metadata={
                            "lang": self.lang,
                            "ocr_engine": "grok_vision",
                            "vision_fallback": True,
                        },
                    )
                )

        page = ExtractedPageDTO(
            page_number=page_number,
            sheet_name=sheet_name,
            extraction_method="PADDLEOCR",
            raw_text=cleaned_text,
            width=width,
            height=height,
            rendered_image_uri=rendered_image_uri,
            ocr_confidence=conf,
            elements=elements,
            metadata={
                "ocr_available": True,
                "ocr_engine": "grok_vision",
                "vision_fallback": True,
                "lang": self.lang,
            },
        )
        coverage = ExtractedCoverageItemDTO(
            page_number=page_number,
            sheet_name=sheet_name,
            status="OCR_APPLIED" if cleaned_text else "SKIPPED",
            char_count=len(cleaned_text),
            element_count=len(elements),
            error_reason=None if cleaned_text else "Vision OCR returned no extractable text",
        )
        return page, coverage

    def ocr_image_bytes(
        self,
        image_bytes: bytes,
        document_id: str | UUID,
        page_number: int = 1,
        sheet_name: str | None = None,
        rendered_image_uri: str | None = None,
        width: float | None = None,
        height: float | None = None,
        *,
        vision_ocr_fn: Callable[[bytes, int], tuple[str, float]] | None = None,
    ) -> tuple[ExtractedPageDTO, ExtractedCoverageItemDTO]:
        from app.schemas.extraction_dto import (
            BoundingBoxDTO,
            ExtractedCoverageItemDTO,
            ExtractedElementDTO,
            ExtractedPageDTO,
        )

        doc_id_str = str(UUID(str(document_id)))
        if width is None or height is None:
            det_w, det_h = _read_image_dimensions(image_bytes)
            width = width if width is not None else det_w
            height = height if height is not None else det_h

        if not is_paddleocr_available():
            if vision_ocr_fn is not None:
                return self._run_vision_fallback(
                    vision_ocr_fn=vision_ocr_fn,
                    image_bytes=image_bytes,
                    doc_id_str=doc_id_str,
                    page_number=page_number,
                    sheet_name=sheet_name,
                    rendered_image_uri=rendered_image_uri,
                    width=width,
                    height=height,
                )
            page = ExtractedPageDTO(
                page_number=page_number,
                sheet_name=sheet_name,
                extraction_method="PADDLEOCR",
                raw_text="",
                width=width,
                height=height,
                rendered_image_uri=rendered_image_uri,
                ocr_confidence=None,
                elements=[],
                metadata={"ocr_available": False, "lang": self.lang},
            )
            coverage = ExtractedCoverageItemDTO(
                page_number=page_number,
                sheet_name=sheet_name,
                status="FAILED",
                char_count=0,
                element_count=0,
                error_reason=PADDLE_MISSING_REASON,
            )
            return page, coverage

        try:
            ocr_lines = self._run_raw_ocr(image_bytes)
        except ImportError:
            if vision_ocr_fn is not None:
                return self._run_vision_fallback(
                    vision_ocr_fn=vision_ocr_fn,
                    image_bytes=image_bytes,
                    doc_id_str=doc_id_str,
                    page_number=page_number,
                    sheet_name=sheet_name,
                    rendered_image_uri=rendered_image_uri,
                    width=width,
                    height=height,
                )
            page = ExtractedPageDTO(
                page_number=page_number,
                sheet_name=sheet_name,
                extraction_method="PADDLEOCR",
                raw_text="",
                width=width,
                height=height,
                rendered_image_uri=rendered_image_uri,
                ocr_confidence=None,
                elements=[],
                metadata={"ocr_available": False, "lang": self.lang},
            )
            coverage = ExtractedCoverageItemDTO(
                page_number=page_number,
                sheet_name=sheet_name,
                status="FAILED",
                char_count=0,
                element_count=0,
                error_reason=PADDLE_MISSING_REASON,
            )
            return page, coverage
        except Exception as exc:
            page = ExtractedPageDTO(
                page_number=page_number,
                sheet_name=sheet_name,
                extraction_method="PADDLEOCR",
                raw_text="",
                width=width,
                height=height,
                rendered_image_uri=rendered_image_uri,
                ocr_confidence=None,
                elements=[],
                metadata={"ocr_available": True, "ocr_error": str(exc)},
            )
            coverage = ExtractedCoverageItemDTO(
                page_number=page_number,
                sheet_name=sheet_name,
                status="FAILED",
                char_count=0,
                element_count=0,
                error_reason=f"PaddleOCR failed on page {page_number}: {exc}",
            )
            return page, coverage

        elements: list[ExtractedElementDTO] = []
        confidences: list[float] = []
        texts: list[str] = []
        for idx, (polygon, text, conf) in enumerate(ocr_lines):
            x0, y0, x1, y1 = _extract_bbox_from_polygon(polygon)
            elements.append(
                ExtractedElementDTO(
                    element_id=str(uuid.uuid4()),
                    document_id=doc_id_str,
                    page_number=page_number,
                    element_index=idx,
                    element_type="ocr_block",
                    content_text=text,
                    bbox=BoundingBoxDTO(x0=x0, y0=y0, x1=x1, y1=y1, unit="px"),
                    spreadsheet_ref=None,
                    confidence=conf,
                    metadata={"lang": self.lang, "polygon": polygon},
                )
            )
            confidences.append(conf)
            texts.append(text)

        raw_text = "\n".join(texts)
        mean_conf = (
            _clamp_confidence(sum(confidences) / len(confidences))
            if confidences
            else None
        )
        page = ExtractedPageDTO(
            page_number=page_number,
            sheet_name=sheet_name,
            extraction_method="PADDLEOCR",
            raw_text=raw_text,
            width=width,
            height=height,
            rendered_image_uri=rendered_image_uri,
            ocr_confidence=mean_conf,
            elements=elements,
            metadata={"ocr_available": True, "lang": self.lang},
        )
        coverage = ExtractedCoverageItemDTO(
            page_number=page_number,
            sheet_name=sheet_name,
            status="OCR_APPLIED",
            char_count=len(raw_text),
            element_count=len(elements),
            error_reason=None,
        )
        return page, coverage

    def extract_image_document(
        self,
        workspace_id: str | UUID,
        document_id: str | UUID,
        image_bytes: bytes,
        detected_mime_type: str,
        detected_extension: str,
        storage: StorageBackend | None = None,
        *,
        vision_ocr_fn: Callable[[bytes, int], tuple[str, float]] | None = None,
    ) -> ExtractionResultDTO:
        from app.schemas.extraction_dto import ExtractionResultDTO

        ws_id_str = str(UUID(str(workspace_id)))
        doc_id_str = str(UUID(str(document_id)))
        rendered_uri: str | None = None
        if storage is not None:
            png_bytes = _to_png_bytes(image_bytes, detected_extension)
            key = build_page_image_key(ws_id_str, doc_id_str, 1)
            rendered_uri = storage.save_bytes(key, png_bytes, content_type="image/png")

        page, coverage = self.ocr_image_bytes(
            image_bytes=image_bytes,
            document_id=doc_id_str,
            page_number=1,
            rendered_image_uri=rendered_uri,
            vision_ocr_fn=vision_ocr_fn,
        )
        warnings: list[str] = []
        if coverage.status == "FAILED" and coverage.error_reason:
            warnings.append(coverage.error_reason)

        return ExtractionResultDTO(
            schema_version="1.0.0",
            workspace_id=ws_id_str,
            document_id=doc_id_str,
            detected_mime_type=detected_mime_type,
            detected_extension=detected_extension,
            total_units=1,
            pages=[page],
            coverage_items=[coverage],
            warnings=warnings,
        )
