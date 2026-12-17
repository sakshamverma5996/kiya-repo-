from __future__ import annotations

import csv
import io
import itertools
import uuid
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    from app.schemas.extraction_dto import (
        ExtractedCoverageItemDTO,
        ExtractedElementDTO,
        ExtractedPageDTO,
        ExtractionResultDTO,
    )

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _col_index_to_letter(col_idx: int) -> str:
    """Convert 1-based column index to Excel column letters (1 -> A, 27 -> AA)."""
    if col_idx < 1:
        raise ValueError(f"Column index must be >= 1, got {col_idx}")
    letters: list[str] = []
    n = col_idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


def _format_cell_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value).strip()


def _decode_csv_bytes(data: bytes) -> tuple[str, str]:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            pass
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), "utf-8-replace"


def _detect_csv_delimiter(sample: str) -> str:
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        for candidate in (",", ";", "\t", "|"):
            if candidate in sample:
                return candidate
        return ","


def extract_xlsx(
    workspace_id: str | UUID,
    document_id: str | UUID,
    data: bytes,
) -> ExtractionResultDTO:
    """Extract sheets, rows, and cells from XLSX using OpenPyXL read_only mode."""
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError(
            "openpyxl is not installed in the current environment"
        ) from exc

    from app.schemas.extraction_dto import (
        ExtractedCoverageItemDTO,
        ExtractedElementDTO,
        ExtractedPageDTO,
        ExtractionResultDTO,
        SpreadsheetRefDTO,
    )

    ws_id_str = str(UUID(str(workspace_id)))
    doc_id_str = str(UUID(str(document_id)))

    wb_values = openpyxl.load_workbook(
        io.BytesIO(data), read_only=True, data_only=True
    )
    wb_formulas = openpyxl.load_workbook(
        io.BytesIO(data), read_only=True, data_only=False
    )

    pages_out: list[ExtractedPageDTO] = []
    coverage_out: list[ExtractedCoverageItemDTO] = []
    warnings: list[str] = []

    try:
        sheet_names = list(wb_values.sheetnames)
        if not sheet_names:
            warnings.append("XLSX workbook contains no sheets")
            return ExtractionResultDTO(
                schema_version="1.0.0",
                workspace_id=ws_id_str,
                document_id=doc_id_str,
                detected_mime_type=XLSX_MIME,
                detected_extension="xlsx",
                total_units=0,
                pages=[],
                coverage_items=[],
                warnings=warnings,
            )

        for page_num, sheet_name in enumerate(sheet_names, start=1):
            try:
                ws_val = wb_values[sheet_name]
                ws_frm = wb_formulas[sheet_name] if sheet_name in wb_formulas.sheetnames else None

                val_iter = ws_val.iter_rows(values_only=True)
                frm_iter = (
                    ws_frm.iter_rows(values_only=True)
                    if ws_frm is not None
                    else itertools.repeat(())
                )

                headers: dict[int, str] = {}
                header_row_idx: int | None = None
                elements: list[ExtractedElementDTO] = []
                row_lines: list[str] = []
                el_idx = 0
                non_empty_rows = 0

                for row_idx, (val_row, frm_row) in enumerate(
                    itertools.zip_longest(val_iter, frm_iter, fillvalue=()),
                    start=1,
                ):
                    val_tuple = val_row or ()
                    frm_tuple = frm_row or ()
                    max_cols = max(len(val_tuple), len(frm_tuple))
                    if max_cols == 0:
                        continue

                    populated_cells: list[tuple[int, str, str | None, bool]] = []
                    for col_idx in range(1, max_cols + 1):
                        raw_val = val_tuple[col_idx - 1] if col_idx - 1 < len(val_tuple) else None
                        raw_frm = frm_tuple[col_idx - 1] if col_idx - 1 < len(frm_tuple) else None

                        formula_str = (
                            str(raw_frm).strip()
                            if isinstance(raw_frm, str) and raw_frm.strip().startswith("=")
                            else None
                        )
                        val_text = _format_cell_value(raw_val)
                        formula_uncached = False
                        if not val_text and formula_str is not None:
                            val_text = formula_str
                            formula_uncached = True

                        if val_text or formula_str is not None:
                            populated_cells.append(
                                (col_idx, val_text, formula_str, formula_uncached)
                            )

                    if not populated_cells:
                        continue

                    non_empty_rows += 1
                    if header_row_idx is None:
                        header_row_idx = row_idx
                        for col_idx, val_text, _, _ in populated_cells:
                            headers[col_idx] = val_text

                    is_header_row = row_idx == header_row_idx
                    row_parts: list[str] = []

                    for col_idx, val_text, formula_str, formula_uncached in populated_cells:
                        col_letter = _col_index_to_letter(col_idx)
                        cell_range = f"{sheet_name}!{col_letter}{row_index_val(row_idx)}"
                        col_header = None if is_header_row else headers.get(col_idx)
                        cell_meta: dict[str, Any] = {
                            "is_header": is_header_row,
                            "sheet_name": sheet_name,
                            "cell_ref": cell_range,
                        }
                        if formula_uncached:
                            cell_meta["formula_uncached"] = True

                        elements.append(
                            ExtractedElementDTO(
                                element_id=str(uuid.uuid4()),
                                document_id=doc_id_str,
                                page_number=page_num,
                                element_index=el_idx,
                                element_type="table_cell",
                                content_text=val_text,
                                bbox=None,
                                spreadsheet_ref=SpreadsheetRefDTO(
                                    sheet_name=sheet_name,
                                    row_index=row_idx,
                                    column_index=col_idx,
                                    cell_range=cell_range,
                                    column_header=col_header,
                                    formula=formula_str,
                                ),
                                confidence=1.0,
                                metadata=cell_meta,
                            )
                        )
                        el_idx += 1
                        if not is_header_row and col_header:
                            row_parts.append(f"{col_header}: {val_text}")
                        else:
                            row_parts.append(val_text)

                    first_col = populated_cells[0][0]
                    last_col = populated_cells[-1][0]
                    row_range = (
                        f"{sheet_name}!{_col_index_to_letter(first_col)}{row_idx}"
                        f":{_col_index_to_letter(last_col)}{row_idx}"
                    )
                    row_summary = " | ".join(row_parts)
                    row_lines.append(row_summary)

                    elements.append(
                        ExtractedElementDTO(
                            element_id=str(uuid.uuid4()),
                            document_id=doc_id_str,
                            page_number=page_num,
                            element_index=el_idx,
                            element_type="spreadsheet_row",
                            content_text=row_summary,
                            bbox=None,
                            spreadsheet_ref=SpreadsheetRefDTO(
                                sheet_name=sheet_name,
                                row_index=row_idx,
                                column_index=first_col,
                                cell_range=row_range,
                                column_header=None,
                                formula=None,
                            ),
                            confidence=1.0,
                            metadata={"is_header": is_header_row},
                        )
                    )
                    el_idx += 1

                raw_text = (
                    f"Sheet: {sheet_name}\n" + "\n".join(row_lines)
                    if row_lines
                    else ""
                )
                pages_out.append(
                    ExtractedPageDTO(
                        page_number=page_num,
                        sheet_name=sheet_name,
                        extraction_method="OPENPYXL",
                        raw_text=raw_text,
                        width=None,
                        height=None,
                        rendered_image_uri=None,
                        ocr_confidence=None,
                        elements=elements,
                        metadata={
                            "sheet_name": sheet_name,
                            "non_empty_rows": non_empty_rows,
                            "headers": headers,
                        },
                    )
                )
                if elements:
                    coverage_out.append(
                        ExtractedCoverageItemDTO(
                            page_number=page_num,
                            sheet_name=sheet_name,
                            status="INDEXED",
                            char_count=len(raw_text),
                            element_count=len(elements),
                            error_reason=None,
                        )
                    )
                else:
                    coverage_out.append(
                        ExtractedCoverageItemDTO(
                            page_number=page_num,
                            sheet_name=sheet_name,
                            status="SKIPPED",
                            char_count=0,
                            element_count=0,
                            error_reason=f"Worksheet '{sheet_name}' is empty",
                        )
                    )
            except Exception as exc:
                err_msg = f"Failed to extract sheet '{sheet_name}': {exc}"
                warnings.append(err_msg)
                pages_out.append(
                    ExtractedPageDTO(
                        page_number=page_num,
                        sheet_name=sheet_name,
                        extraction_method="OPENPYXL",
                        raw_text="",
                        width=None,
                        height=None,
                        rendered_image_uri=None,
                        ocr_confidence=None,
                        elements=[],
                        metadata={"error": str(exc)},
                    )
                )
                coverage_out.append(
                    ExtractedCoverageItemDTO(
                        page_number=page_num,
                        sheet_name=sheet_name,
                        status="FAILED",
                        char_count=0,
                        element_count=0,
                        error_reason=err_msg,
                    )
                )
    finally:
        wb_values.close()
        wb_formulas.close()

    return ExtractionResultDTO(
        schema_version="1.0.0",
        workspace_id=ws_id_str,
        document_id=doc_id_str,
        detected_mime_type=XLSX_MIME,
        detected_extension="xlsx",
        total_units=len(pages_out),
        pages=pages_out,
        coverage_items=coverage_out,
        warnings=warnings,
    )


def row_index_val(row_idx: int) -> int:
    return row_idx


def extract_csv(
    workspace_id: str | UUID,
    document_id: str | UUID,
    data: bytes,
    *,
    rows_per_page: int = 50,
) -> ExtractionResultDTO:
    """Extract UTF-8 CSV into logical pages (~50 rows/page) with row/col spreadsheet_ref."""
    from app.schemas.extraction_dto import (
        ExtractedCoverageItemDTO,
        ExtractedElementDTO,
        ExtractedPageDTO,
        ExtractionResultDTO,
        SpreadsheetRefDTO,
    )

    ws_id_str = str(UUID(str(workspace_id)))
    doc_id_str = str(UUID(str(document_id)))
    group_size = max(1, int(rows_per_page))

    decoded, used_encoding = _decode_csv_bytes(data)
    non_empty_lines = [line for line in decoded.splitlines() if line.strip()]
    if not non_empty_lines:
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
            error_reason="CSV contains no rows",
        )
        return ExtractionResultDTO(
            schema_version="1.0.0",
            workspace_id=ws_id_str,
            document_id=doc_id_str,
            detected_mime_type="text/csv",
            detected_extension="csv",
            total_units=1,
            pages=[empty_page],
            coverage_items=[empty_cov],
            warnings=["CSV contains no rows"],
        )

    delimiter = _detect_csv_delimiter("\n".join(non_empty_lines[:20]))
    reader = csv.reader(io.StringIO(decoded), delimiter=delimiter)

    indexed_rows: list[tuple[int, list[str]]] = []
    for row_idx, row in enumerate(reader, start=1):
        cleaned = [cell.strip() for cell in row]
        if any(cleaned):
            indexed_rows.append((row_idx, cleaned))

    if not indexed_rows:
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
            error_reason="CSV contains no populated rows",
        )
        return ExtractionResultDTO(
            schema_version="1.0.0",
            workspace_id=ws_id_str,
            document_id=doc_id_str,
            detected_mime_type="text/csv",
            detected_extension="csv",
            total_units=1,
            pages=[empty_page],
            coverage_items=[empty_cov],
            warnings=["CSV contains no populated rows"],
        )

    header_row_idx, header_values = indexed_rows[0]
    headers: dict[int, str] = {
        col_idx: val for col_idx, val in enumerate(header_values, start=1) if val
    }

    pages_out: list[ExtractedPageDTO] = []
    coverage_out: list[ExtractedCoverageItemDTO] = []

    for page_num, start in enumerate(range(0, len(indexed_rows), group_size), start=1):
        row_batch = indexed_rows[start : start + group_size]
        elements: list[ExtractedElementDTO] = []
        row_lines: list[str] = []
        el_idx = 0

        for row_idx, row_vals in row_batch:
            is_header_row = row_idx == header_row_idx
            populated = [
                (col_idx, val)
                for col_idx, val in enumerate(row_vals, start=1)
                if val
            ]
            if not populated:
                continue

            row_parts: list[str] = []
            for col_idx, val in populated:
                col_letter = _col_index_to_letter(col_idx)
                col_header = None if is_header_row else headers.get(col_idx)
                elements.append(
                    ExtractedElementDTO(
                        element_id=str(uuid.uuid4()),
                        document_id=doc_id_str,
                        page_number=page_num,
                        element_index=el_idx,
                        element_type="table_cell",
                        content_text=val,
                        bbox=None,
                        spreadsheet_ref=SpreadsheetRefDTO(
                            sheet_name="csv",
                            row_index=row_idx,
                            column_index=col_idx,
                            cell_range=f"csv!{col_letter}{row_idx}",
                            column_header=col_header,
                            formula=None,
                        ),
                        confidence=1.0,
                        metadata={"is_header": is_header_row},
                    )
                )
                el_idx += 1
                if not is_header_row and col_header:
                    row_parts.append(f"{col_header}: {val}")
                else:
                    row_parts.append(val)

            first_col = populated[0][0]
            last_col = populated[-1][0]
            row_summary = " | ".join(row_parts)
            row_lines.append(row_summary)

            elements.append(
                ExtractedElementDTO(
                    element_id=str(uuid.uuid4()),
                    document_id=doc_id_str,
                    page_number=page_num,
                    element_index=el_idx,
                    element_type="spreadsheet_row",
                    content_text=row_summary,
                    bbox=None,
                    spreadsheet_ref=SpreadsheetRefDTO(
                        sheet_name="csv",
                        row_index=row_idx,
                        column_index=first_col,
                        cell_range=(
                            f"csv!{_col_index_to_letter(first_col)}{row_idx}"
                            f":{_col_index_to_letter(last_col)}{row_idx}"
                        ),
                        column_header=None,
                        formula=None,
                    ),
                    confidence=1.0,
                    metadata={"is_header": is_header_row},
                )
            )
            el_idx += 1

        raw_text = "\n".join(row_lines)
        pages_out.append(
            ExtractedPageDTO(
                page_number=page_num,
                sheet_name=None,
                extraction_method="CSV_TEXT",
                raw_text=raw_text,
                width=None,
                height=None,
                rendered_image_uri=None,
                ocr_confidence=None,
                elements=elements,
                metadata={
                    "logical_page": True,
                    "delimiter": delimiter,
                    "encoding": used_encoding,
                    "row_start": row_batch[0][0],
                    "row_end": row_batch[-1][0],
                    "headers": headers,
                },
            )
        )
        coverage_out.append(
            ExtractedCoverageItemDTO(
                page_number=page_num,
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
        detected_mime_type="text/csv",
        detected_extension="csv",
        total_units=len(pages_out),
        pages=pages_out,
        coverage_items=coverage_out,
        warnings=[],
    )
