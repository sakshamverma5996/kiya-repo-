from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.services.document.router import UnsupportedFormatError, detect_document_format
from app.services.document.storage import StorageBackend
from app.services.extraction.docx_extractor import extract_docx
from app.services.extraction.pdf_extractor import IngestionCancelledError, extract_pdf
from app.services.extraction.text_extractor import extract_text
from app.services.ocr.paddle_adapter import PaddleOCRAdapter
from app.services.tables.spreadsheet_extractor import extract_csv, extract_xlsx

if TYPE_CHECKING:
    from app.schemas.extraction_dto import (
        ExtractedCoverageItemDTO,
        ExtractedPageDTO,
        ExtractionResultDTO,
    )


def _enforce_dto_invariants(
    result: ExtractionResultDTO,
    *,
    allow_streaming_empty: bool = False,
) -> ExtractionResultDTO:
    """Validate provenance and page coverage invariants before returning ExtractionResultDTO."""
    doc_id = str(result.document_id)
    page_numbers = [page.page_number for page in result.pages]
    coverage_numbers = [item.page_number for item in result.coverage_items]

    if page_numbers != coverage_numbers:
        raise ValueError(
            "ExtractionResultDTO invariant violated: coverage_items must match pages 1..N "
            f"(pages={page_numbers}, coverage={coverage_numbers})"
        )
    if not allow_streaming_empty and result.total_units != len(result.pages):
        raise ValueError(
            "ExtractionResultDTO invariant violated: total_units "
            f"({result.total_units}) != len(pages) ({len(result.pages)})"
        )

    for page in result.pages:
        for element in page.elements:
            if str(element.document_id) != doc_id:
                raise ValueError(
                    "ExtractionResultDTO invariant violated: element.document_id "
                    f"({element.document_id}) != dto.document_id ({doc_id})"
                )
            if element.page_number != page.page_number:
                raise ValueError(
                    "ExtractionResultDTO invariant violated: element.page_number "
                    f"({element.page_number}) != page.page_number ({page.page_number})"
                )
    return result


class DocumentProcessingPipeline:
    """Routes validated document bytes to format-specific extractors emitting ExtractionResultDTO."""

    def __init__(self, ocr_adapter: PaddleOCRAdapter | None = None) -> None:
        self.ocr_adapter = ocr_adapter or PaddleOCRAdapter()

    def process_bytes(
        self,
        workspace_id: str | UUID,
        document_id: str | UUID,
        data: bytes | None = None,
        filename: str | None = None,
        force_ocr: bool = False,
        storage: StorageBackend | None = None,
        *,
        file_path: Path | None = None,
        claimed_mime: str | None = None,
        batch_pages: int | None = None,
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
        if cancel_check is not None and cancel_check():
            raise IngestionCancelledError("Document processing cancelled before start")
        if data is None and file_path is None:
            raise ValueError("Either data or file_path must be provided")

        if data is None and file_path is not None:
            with open(file_path, "rb") as fh:
                header = fh.read(32)
            if header.startswith(b"%PDF-"):
                detected_mime, detected_ext = detect_document_format(
                    header,
                    filename=filename,
                    claimed_mime=claimed_mime,
                )
            else:
                data = file_path.read_bytes()
                detected_mime, detected_ext = detect_document_format(
                    data,
                    filename=filename,
                    claimed_mime=claimed_mime,
                )
        else:
            assert data is not None
            detected_mime, detected_ext = detect_document_format(
                data,
                filename=filename,
                claimed_mime=claimed_mime,
            )

        streaming_mode = False
        if detected_ext == "pdf":
            streaming_mode = batch_callback is not None
            result = extract_pdf(
                workspace_id=workspace_id,
                document_id=document_id,
                data=data,
                file_path=file_path,
                force_ocr=force_ocr,
                storage=storage,
                batch_pages=batch_pages,
                ocr_adapter=self.ocr_adapter,
                skip_pages=skip_pages,
                progress_callback=progress_callback,
                batch_callback=batch_callback,
                cancel_check=cancel_check,
                vision_ocr_fn=vision_ocr_fn,
            )
        elif detected_ext == "docx":
            result = extract_docx(
                workspace_id=workspace_id,
                document_id=document_id,
                data=data,
            )
        elif detected_ext == "xlsx":
            result = extract_xlsx(
                workspace_id=workspace_id,
                document_id=document_id,
                data=data,
            )
        elif detected_ext == "csv":
            result = extract_csv(
                workspace_id=workspace_id,
                document_id=document_id,
                data=data,
            )
        elif detected_ext == "txt":
            result = extract_text(
                workspace_id=workspace_id,
                document_id=document_id,
                data=data,
            )
        elif detected_ext in {"png", "jpg", "jpeg", "tiff"}:
            img_kwargs: dict[str, Any] = {
                "workspace_id": workspace_id,
                "document_id": document_id,
                "image_bytes": data,
                "detected_mime_type": detected_mime,
                "detected_extension": detected_ext,
                "storage": storage,
            }
            if vision_ocr_fn is not None:
                img_kwargs["vision_ocr_fn"] = vision_ocr_fn
            result = self.ocr_adapter.extract_image_document(**img_kwargs)
        else:
            raise UnsupportedFormatError(f"Unsupported detected extension: {detected_ext!r}")

        return _enforce_dto_invariants(result, allow_streaming_empty=streaming_mode)
