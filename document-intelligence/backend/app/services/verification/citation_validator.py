"""Local context builder and deterministic CitationValidator for Grok responses."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import logging
from pathlib import Path
import re
from typing import Any, Literal, Sequence
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_providers.base import AIProvider
from app.ai_providers.exceptions import AIProviderError
from app.ai_providers.provider_config import DEFAULT_MAX_FILE_UPLOAD_BYTES
from app.models.entities import Document, DocumentElement, Page
from app.services.document.storage import StorageBackend
from app.services.verification.persistence_helpers import get_optional_entity

logger = logging.getLogger(__name__)

_FILES_API_ELIGIBLE_EXTENSIONS: frozenset[str] = frozenset({"pdf", "txt"})
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
_WS_RE = re.compile(r"\s+")


def _normalize_text(value: str) -> str:
    return _WS_RE.sub(" ", value.strip()).casefold()


def _tokenize(value: str) -> list[str]:
    return _TOKEN_RE.findall(value.casefold())


def _extract_numbers(value: str) -> set[str]:
    return {num.replace(",", "") for num in _NUM_RE.findall(value)}


class VerifiedCitation(BaseModel):
    """Citation validated strictly against local SQLite documents, pages, and elements."""

    document_id: UUID | None = None
    raw_document_id: str = ""
    filename: str = ""
    page_id: UUID | None = None
    element_id: UUID | None = None
    page_number: int | None = None
    sheet_name: str | None = None
    cell_ref: str | None = None
    quoted_text: str = ""
    verification_status: Literal["VERIFIED", "PARTIALLY_SUPPORTED", "UNSUPPORTED"]
    support_score: float = Field(default=0.0, ge=0.0, le=1.0)
    location_metadata: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = None


class DocumentContextMeta(BaseModel):
    """Per-document dispatch strategy and remote file tracking metadata."""

    document_id: UUID
    filename: str
    file_extension: str
    file_size_bytes: int
    page_count: int
    dispatch_strategy: Literal["FILES_API", "EXTRACTED_TEXT"]
    remote_file_id: str | None = None


class DocumentContextBundle(BaseModel):
    """Local page-tagged context + optional xAI file_ids for Grok analysis."""

    workspace_id: UUID | None = None
    context_text: str
    documents: list[DocumentContextMeta]
    file_ids: list[str] = Field(default_factory=list)
    total_chars: int = 0
    estimated_tokens: int = 0
    included_pages: int = 0
    total_pages: int = 0
    truncated: bool = False


async def _resolve_or_upload_remote_file(
    db: AsyncSession,
    *,
    doc: Document,
    provider: AIProvider | None,
    storage: StorageBackend | None,
    transmission_consent: bool,
    file_ttl_seconds: int,
) -> str | None:
    """Reuse an active AIRemoteFile or upload eligible PDF/TXT <= 50 MB when consented."""
    ext = (doc.file_extension or "").strip().lstrip(".").lower()
    if ext not in _FILES_API_ELIGIBLE_EXTENSIONS:
        return None
    if not transmission_consent:
        return None
    if doc.file_size_bytes <= 0 or doc.file_size_bytes > DEFAULT_MAX_FILE_UPLOAD_BYTES:
        return None

    remote_file_cls = get_optional_entity("AIRemoteFile")
    now = datetime.now(timezone.utc)

    if remote_file_cls is not None:
        try:
            async with db.begin_nested():
                stmt = (
                    select(remote_file_cls)
                    .where(
                        remote_file_cls.document_id == doc.id,
                        remote_file_cls.status == "ACTIVE",
                    )
                    .order_by(remote_file_cls.created_at.desc())
                    .limit(1)
                )
                existing = (await db.execute(stmt)).scalar_one_or_none()
                if existing is not None:
                    exp = getattr(existing, "expires_at", None)
                    if exp is None or (
                        exp.tzinfo is not None and exp > now
                    ) or (exp.tzinfo is None and exp.replace(tzinfo=timezone.utc) > now):
                        return str(existing.remote_file_id)
        except Exception as exc:
            logger.debug("AIRemoteFile lookup skipped (%s)", type(exc).__name__)

    if provider is None or storage is None:
        return None

    try:
        local_path: Path | None = storage.resolve_local_path(doc.storage_uri)
    except Exception:
        local_path = None
    if local_path is None or not local_path.is_file():
        return None

    try:
        remote_info = await provider.upload_file(
            local_path,
            filename=doc.filename,
            expires_after_seconds=file_ttl_seconds,
        )
    except AIProviderError as exc:
        logger.warning(
            "Direct Files API upload failed for doc %s (%s); falling back to extracted text.",
            doc.id,
            exc.error_code,
        )
        return None

    if remote_file_cls is not None:
        try:
            async with db.begin_nested():
                row = remote_file_cls(
                    workspace_id=doc.workspace_id,
                    document_id=doc.id,
                    provider=provider.provider_name,
                    remote_file_id=remote_info.remote_file_id,
                    upload_strategy="FILES_API",
                    status="ACTIVE",
                    byte_size=remote_info.byte_size,
                    expires_at=remote_info.expires_at,
                )
                db.add(row)
                await db.flush()
        except Exception as exc:
            logger.debug("Skipping AIRemoteFile persistence (%s)", type(exc).__name__)

    return remote_info.remote_file_id


def _format_spreadsheet_elements(elements: list[DocumentElement], max_cell_lines: int = 80) -> str:
    lines: list[str] = []
    for el in elements:
        ref = el.spreadsheet_ref
        if not isinstance(ref, dict):
            continue
        cell_range = ref.get("cell_range") or ""
        header = ref.get("column_header")
        formula = ref.get("formula")
        prefix = f"[CELL {cell_range}]" if el.element_type == "table_cell" else f"[ROW {cell_range}]"
        detail = f"{header}: {el.content_text}" if header else el.content_text
        if formula:
            detail = f"{detail} (formula={formula})"
        lines.append(f"{prefix} {detail}")
        if len(lines) >= max_cell_lines:
            lines.append(f"... ({len(elements) - max_cell_lines} more structured cell/row refs omitted)")
            break
    return "\n".join(lines)


async def build_document_context(
    db: AsyncSession,
    document_ids: Sequence[UUID | str],
    *,
    max_chars: int = 450_000,
    provider: AIProvider | None = None,
    storage: StorageBackend | None = None,
    transmission_consent: bool = False,
    prefer_files_api: bool = True,
    file_ttl_seconds: int = 86_400,
) -> DocumentContextBundle:
    """Build compact page-tagged local context and optional xAI file_ids for grounding."""
    parsed_ids: list[UUID] = []
    seen: set[UUID] = set()
    for raw in document_ids:
        uid = raw if isinstance(raw, UUID) else UUID(str(raw))
        if uid not in seen:
            seen.add(uid)
            parsed_ids.append(uid)

    if not parsed_ids:
        return DocumentContextBundle(context_text="", documents=[])

    docs = list(
        (await db.execute(select(Document).where(Document.id.in_(parsed_ids)))).scalars().all()
    )
    docs_by_id = {doc.id: doc for doc in docs}
    ordered_docs = [docs_by_id[uid] for uid in parsed_ids if uid in docs_by_id]
    if not ordered_docs:
        return DocumentContextBundle(context_text="", documents=[])

    pages = list(
        (
            await db.execute(
                select(Page)
                .where(Page.document_id.in_([d.id for d in ordered_docs]))
                .order_by(Page.document_id.asc(), Page.page_number.asc())
            )
        )
        .scalars()
        .all()
    )
    pages_by_doc: dict[UUID, list[Page]] = {d.id: [] for d in ordered_docs}
    for page in pages:
        pages_by_doc.setdefault(page.document_id, []).append(page)

    spreadsheet_elements = list(
        (
            await db.execute(
                select(DocumentElement)
                .where(
                    DocumentElement.document_id.in_([d.id for d in ordered_docs]),
                    DocumentElement.element_type.in_(("table_cell", "spreadsheet_row", "table")),
                )
                .order_by(
                    DocumentElement.document_id.asc(),
                    DocumentElement.page_number.asc(),
                    DocumentElement.element_index.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    elements_by_page_id: dict[UUID, list[DocumentElement]] = {}
    for el in spreadsheet_elements:
        if el.spreadsheet_ref:
            elements_by_page_id.setdefault(el.page_id, []).append(el)

    doc_metas: list[DocumentContextMeta] = []
    file_ids: list[str] = []

    for doc in ordered_docs:
        remote_file_id: str | None = None
        if prefer_files_api:
            remote_file_id = await _resolve_or_upload_remote_file(
                db,
                doc=doc,
                provider=provider,
                storage=storage,
                transmission_consent=transmission_consent,
                file_ttl_seconds=file_ttl_seconds,
            )
        strategy: Literal["FILES_API", "EXTRACTED_TEXT"] = (
            "FILES_API" if remote_file_id else "EXTRACTED_TEXT"
        )
        if remote_file_id:
            file_ids.append(remote_file_id)
        doc_metas.append(
            DocumentContextMeta(
                document_id=doc.id,
                filename=doc.filename,
                file_extension=doc.file_extension,
                file_size_bytes=doc.file_size_bytes,
                page_count=doc.page_count,
                dispatch_strategy=strategy,
                remote_file_id=remote_file_id,
            )
        )

    blocks: list[str] = []
    running_chars = 0
    total_pages = sum(len(pages_by_doc.get(d.id, [])) for d in ordered_docs)
    included_pages = 0
    truncated = False

    for doc in ordered_docs:
        doc_pages = pages_by_doc.get(doc.id, [])
        for page in doc_pages:
            sheet_tag = page.sheet_name or "NONE"
            header = f"[DOC:{doc.id}|NAME:{doc.filename}|PAGE:{page.page_number}|SHEET:{sheet_tag}]"
            body_parts: list[str] = [header]
            if page.raw_text.strip():
                body_parts.append(page.raw_text.strip())
            cell_els = elements_by_page_id.get(page.id, [])
            if cell_els:
                cell_text = _format_spreadsheet_elements(cell_els)
                if cell_text:
                    body_parts.append("STRUCTURED_CELLS:\n" + cell_text)

            block_text = "\n".join(body_parts)
            projected = running_chars + len(block_text) + 2
            if projected > max_chars:
                remaining = max_chars - running_chars
                if remaining > len(header) + 64 and included_pages == 0:
                    blocks.append(block_text[:remaining])
                    running_chars += remaining
                    included_pages += 1
                truncated = True
                break
            blocks.append(block_text)
            running_chars += len(block_text) + 2
            included_pages += 1
        if truncated:
            break

    context_text = "\n\n".join(blocks)
    return DocumentContextBundle(
        workspace_id=ordered_docs[0].workspace_id if ordered_docs else None,
        context_text=context_text,
        documents=doc_metas,
        file_ids=file_ids,
        total_chars=len(context_text),
        estimated_tokens=max(1, len(context_text) // 4) if context_text else 0,
        included_pages=included_pages,
        total_pages=total_pages,
        truncated=truncated,
    )


def _match_cell_ref(
    cell_ref: str,
    elements: list[DocumentElement],
    *,
    expected_sheet: str | None = None,
) -> DocumentElement | None:
    target = cell_ref.strip().casefold()
    if not target:
        return None
    for el in elements:
        ref = el.spreadsheet_ref
        if not isinstance(ref, dict):
            continue
        el_sheet = str(ref.get("sheet_name") or "").strip().casefold()
        if expected_sheet and el_sheet and el_sheet != expected_sheet.strip().casefold():
            continue
        cell_range = str(ref.get("cell_range") or "").strip().casefold()
        if not cell_range:
            continue
        short_range = cell_range.split("!")[-1]
        if target == cell_range or target == short_range:
            return el
    return None


def _find_best_element_for_quote(
    quote: str,
    elements: list[DocumentElement],
) -> DocumentElement | None:
    norm_quote = _normalize_text(quote)
    if not norm_quote or not elements:
        return None
    quote_tokens = set(_tokenize(norm_quote))
    best_el: DocumentElement | None = None
    best_score = 0.0
    for el in elements:
        el_norm = _normalize_text(el.content_text)
        if not el_norm:
            continue
        if norm_quote in el_norm or (len(el_norm) >= 8 and el_norm in norm_quote):
            return el
        if quote_tokens:
            el_tokens = set(_tokenize(el_norm))
            if not el_tokens:
                continue
            overlap = len(quote_tokens & el_tokens) / len(quote_tokens)
            if overlap > best_score:
                best_score = overlap
                best_el = el
    return best_el if best_score >= 0.55 else None


def _score_quote_against_page(
    quoted_text: str,
    page: Page,
    elements: list[DocumentElement],
) -> tuple[Literal["VERIFIED", "PARTIALLY_SUPPORTED", "UNSUPPORTED"], float, str | None]:
    norm_quote = _normalize_text(quoted_text)
    if not norm_quote:
        return "UNSUPPORTED", 0.0, "empty_quoted_text"

    norm_page = _normalize_text(page.raw_text or "")
    elements_joined = _normalize_text(" ".join(el.content_text for el in elements if el.content_text))
    combined_corpus = f"{norm_page} {elements_joined}".strip()
    if not combined_corpus:
        return "UNSUPPORTED", 0.0, "page_has_no_text"

    if len(norm_quote) >= 4 and (norm_quote in norm_page or norm_quote in elements_joined):
        return "VERIFIED", 1.0, None

    quote_tokens = _tokenize(norm_quote)
    corpus_tokens = _tokenize(combined_corpus)
    if not quote_tokens or not corpus_tokens:
        return "UNSUPPORTED", 0.0, "no_comparable_tokens"

    quote_counter = Counter(quote_tokens)
    corpus_counter = Counter(corpus_tokens)
    matched_count = sum((quote_counter & corpus_counter).values())
    overlap = matched_count / len(quote_tokens)

    quote_nums = _extract_numbers(norm_quote)
    corpus_nums = _extract_numbers(combined_corpus)
    numbers_consistent = quote_nums.issubset(corpus_nums) if quote_nums else True

    if overlap >= 0.85 and len(quote_tokens) >= 3 and numbers_consistent:
        return "VERIFIED", round(overlap, 4), None

    if overlap >= 0.55:
        reason = "numeric_mismatch_in_quote" if not numbers_consistent else "partial_token_overlap"
        return "PARTIALLY_SUPPORTED", round(overlap, 4), reason

    return "UNSUPPORTED", round(overlap, 4), "quote_not_found_on_page"


class CitationValidator:
    """Deterministic local provenance validator verifying citations against SQLite records."""

    @staticmethod
    async def validate_citations(
        db: AsyncSession,
        raw_citations: list[dict[str, Any]],
        allowed_doc_ids: set[UUID] | Sequence[UUID | str],
    ) -> list[VerifiedCitation]:
        """Verify document_id, page_number, sheet_name/cell_ref, and quoted_text against DB."""
        if not raw_citations:
            return []

        allowed_set: set[UUID] = set()
        for raw_id in allowed_doc_ids:
            try:
                allowed_set.add(raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id)))
            except (ValueError, TypeError):
                continue

        if not allowed_set:
            return [
                VerifiedCitation(
                    raw_document_id=str(item.get("document_id") or ""),
                    filename=str(item.get("filename") or ""),
                    page_number=item.get("page_number")
                    if isinstance(item.get("page_number"), int)
                    else None,
                    sheet_name=item.get("sheet_name"),
                    cell_ref=item.get("cell_ref"),
                    quoted_text=str(item.get("quoted_text") or ""),
                    verification_status="UNSUPPORTED",
                    support_score=0.0,
                    reason="no_allowed_documents",
                )
                for item in raw_citations
                if isinstance(item, dict)
            ]

        docs = list(
            (await db.execute(select(Document).where(Document.id.in_(allowed_set)))).scalars().all()
        )
        docs_by_id: dict[UUID, Document] = {d.id: d for d in docs}

        pages = list(
            (
                await db.execute(
                    select(Page)
                    .where(Page.document_id.in_(list(docs_by_id.keys())))
                    .order_by(Page.document_id.asc(), Page.page_number.asc())
                )
            )
            .scalars()
            .all()
        )
        pages_by_doc_page: dict[tuple[UUID, int], Page] = {}
        pages_by_doc_sheet: dict[tuple[UUID, str], Page] = {}
        max_page_by_doc: dict[UUID, int] = {d.id: int(d.page_count or 0) for d in docs}

        for p in pages:
            pages_by_doc_page[(p.document_id, p.page_number)] = p
            if p.sheet_name:
                pages_by_doc_sheet[(p.document_id, p.sheet_name.strip().casefold())] = p
            if p.page_number > max_page_by_doc.get(p.document_id, 0):
                max_page_by_doc[p.document_id] = p.page_number

        elements = list(
            (
                await db.execute(
                    select(DocumentElement)
                    .where(DocumentElement.document_id.in_(list(docs_by_id.keys())))
                    .order_by(DocumentElement.page_id.asc(), DocumentElement.element_index.asc())
                )
            )
            .scalars()
            .all()
        )
        elements_by_page_id: dict[UUID, list[DocumentElement]] = {}
        for el in elements:
            elements_by_page_id.setdefault(el.page_id, []).append(el)

        results: list[VerifiedCitation] = []
        for item in raw_citations:
            if not isinstance(item, dict):
                continue
            raw_doc_str = str(item.get("document_id") or "").strip()
            raw_filename = str(item.get("filename") or "").strip()
            raw_page_num = item.get("page_number")
            raw_sheet = item.get("sheet_name")
            sheet_name = str(raw_sheet).strip() if raw_sheet not in (None, "") else None
            raw_cell = item.get("cell_ref")
            cell_ref = str(raw_cell).strip() if raw_cell not in (None, "") else None
            quoted_text = str(item.get("quoted_text") or "").strip()

            parsed_page_num: int | None = None
            if isinstance(raw_page_num, int) and not isinstance(raw_page_num, bool):
                parsed_page_num = raw_page_num
            elif isinstance(raw_page_num, str) and raw_page_num.strip().isdigit():
                parsed_page_num = int(raw_page_num.strip())

            try:
                doc_uuid = UUID(raw_doc_str)
            except (ValueError, TypeError):
                results.append(
                    VerifiedCitation(
                        raw_document_id=raw_doc_str,
                        filename=raw_filename,
                        page_number=parsed_page_num,
                        sheet_name=sheet_name,
                        cell_ref=cell_ref,
                        quoted_text=quoted_text,
                        verification_status="UNSUPPORTED",
                        support_score=0.0,
                        reason="invalid_document_id",
                    )
                )
                continue

            if doc_uuid not in allowed_set or doc_uuid not in docs_by_id:
                results.append(
                    VerifiedCitation(
                        document_id=doc_uuid,
                        raw_document_id=raw_doc_str,
                        filename=raw_filename,
                        page_number=parsed_page_num,
                        sheet_name=sheet_name,
                        cell_ref=cell_ref,
                        quoted_text=quoted_text,
                        verification_status="UNSUPPORTED",
                        support_score=0.0,
                        reason="document_id_not_allowed",
                    )
                )
                continue

            doc = docs_by_id[doc_uuid]
            resolved_filename = doc.filename

            if parsed_page_num is None and sheet_name:
                sheet_page = pages_by_doc_sheet.get((doc_uuid, sheet_name.casefold()))
                if sheet_page is not None:
                    parsed_page_num = sheet_page.page_number

            max_page = max_page_by_doc.get(doc_uuid, 0)
            if parsed_page_num is None or parsed_page_num < 1 or parsed_page_num > max_page:
                results.append(
                    VerifiedCitation(
                        document_id=doc_uuid,
                        raw_document_id=raw_doc_str,
                        filename=resolved_filename,
                        page_number=parsed_page_num,
                        sheet_name=sheet_name,
                        cell_ref=cell_ref,
                        quoted_text=quoted_text,
                        verification_status="UNSUPPORTED",
                        support_score=0.0,
                        reason="page_number_out_of_bounds",
                    )
                )
                continue

            page = pages_by_doc_page.get((doc_uuid, parsed_page_num))
            if page is None:
                results.append(
                    VerifiedCitation(
                        document_id=doc_uuid,
                        raw_document_id=raw_doc_str,
                        filename=resolved_filename,
                        page_number=parsed_page_num,
                        sheet_name=sheet_name,
                        cell_ref=cell_ref,
                        quoted_text=quoted_text,
                        verification_status="UNSUPPORTED",
                        support_score=0.0,
                        reason="page_not_persisted",
                    )
                )
                continue

            page_elements = elements_by_page_id.get(page.id, [])

            # Validate optional sheet_name against Page.sheet_name / spreadsheet_ref
            if sheet_name is not None:
                persisted_sheets: set[str] = set()
                if page.sheet_name:
                    persisted_sheets.add(page.sheet_name.strip().casefold())
                for el in page_elements:
                    if isinstance(el.spreadsheet_ref, dict) and el.spreadsheet_ref.get("sheet_name"):
                        persisted_sheets.add(str(el.spreadsheet_ref["sheet_name"]).strip().casefold())
                if not persisted_sheets or sheet_name.casefold() not in persisted_sheets:
                    results.append(
                        VerifiedCitation(
                            document_id=doc_uuid,
                            raw_document_id=raw_doc_str,
                            filename=resolved_filename,
                            page_id=page.id,
                            page_number=parsed_page_num,
                            sheet_name=sheet_name,
                            cell_ref=cell_ref,
                            quoted_text=quoted_text,
                            verification_status="UNSUPPORTED",
                            support_score=0.0,
                            location_metadata={"persisted_sheet_name": page.sheet_name},
                            reason="sheet_name_mismatch",
                        )
                    )
                    continue

            # Validate optional cell_ref against DocumentElement.spreadsheet_ref
            matched_element: DocumentElement | None = None
            if cell_ref is not None:
                matched_element = _match_cell_ref(
                    cell_ref,
                    page_elements,
                    expected_sheet=sheet_name or page.sheet_name,
                )
                if matched_element is None:
                    results.append(
                        VerifiedCitation(
                            document_id=doc_uuid,
                            raw_document_id=raw_doc_str,
                            filename=resolved_filename,
                            page_id=page.id,
                            page_number=parsed_page_num,
                            sheet_name=sheet_name or page.sheet_name,
                            cell_ref=cell_ref,
                            quoted_text=quoted_text,
                            verification_status="UNSUPPORTED",
                            support_score=0.0,
                            location_metadata={"persisted_sheet_name": page.sheet_name},
                            reason="cell_ref_not_found",
                        )
                    )
                    continue

            # Validate quoted_text against Page.raw_text (and page elements)
            status, score, reason = _score_quote_against_page(quoted_text, page, page_elements)
            if matched_element is None and status != "UNSUPPORTED":
                matched_element = _find_best_element_for_quote(quoted_text, page_elements)

            loc_meta: dict[str, Any] = {}
            resolved_sheet = sheet_name or page.sheet_name
            if resolved_sheet:
                loc_meta["sheet_name"] = resolved_sheet
            if cell_ref:
                loc_meta["cell_ref"] = cell_ref
            if matched_element is not None:
                if matched_element.bbox:
                    loc_meta["bbox"] = matched_element.bbox
                if matched_element.spreadsheet_ref:
                    loc_meta["spreadsheet_ref"] = matched_element.spreadsheet_ref

            results.append(
                VerifiedCitation(
                    document_id=doc_uuid,
                    raw_document_id=raw_doc_str,
                    filename=resolved_filename,
                    page_id=page.id,
                    element_id=matched_element.id if matched_element is not None else None,
                    page_number=parsed_page_num,
                    sheet_name=resolved_sheet,
                    cell_ref=cell_ref,
                    quoted_text=quoted_text,
                    verification_status=status,
                    support_score=score,
                    location_metadata=loc_meta,
                    reason=reason,
                )
            )

        return results
