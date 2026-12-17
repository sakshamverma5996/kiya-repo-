"""Grok-powered document and collection summarization with strict CitationValidator grounding."""

from __future__ import annotations

from datetime import datetime
import json
import logging
from typing import Any, Sequence
import uuid
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai_providers.base import AIProvider, AIUsageMetrics
from app.ai_providers.exceptions import AIProviderError, AIValidationError
from app.models.entities import Citation, Claim, CollectionSummary, DocumentSummary
from app.services.document.storage import StorageBackend
from app.services.verification.citation_validator import (
    CitationValidator,
    VerifiedCitation,
    build_document_context,
)
from app.services.verification.persistence_helpers import (
    ensure_transmission_consent,
    log_ai_usage,
    resolve_ai_provider,
    resolve_workspace_documents,
)

logger = logging.getLogger(__name__)

ALLOWED_DETAIL_LEVELS: frozenset[str] = frozenset({"brief", "standard", "detailed"})

_CITATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "document_id",
        "filename",
        "page_number",
        "sheet_name",
        "cell_ref",
        "quoted_text",
    ],
    "properties": {
        "document_id": {"type": "string"},
        "filename": {"type": "string"},
        "page_number": {"type": ["integer", "null"]},
        "sheet_name": {"type": ["string", "null"]},
        "cell_ref": {"type": ["string", "null"]},
        "quoted_text": {"type": "string"},
    },
}

SUMMARY_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "executive_summary",
        "section_summaries",
        "key_findings",
        "important_dates",
        "important_figures",
        "entities",
        "action_items",
        "conclusions",
        "insufficient_evidence",
    ],
    "properties": {
        "executive_summary": {"type": "string"},
        "section_summaries": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "summary", "document_id", "page_start", "page_end"],
                "properties": {
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "document_id": {"type": ["string", "null"]},
                    "page_start": {"type": ["integer", "null"]},
                    "page_end": {"type": ["integer", "null"]},
                },
            },
        },
        "key_findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["finding", "citations"],
                "properties": {
                    "finding": {"type": "string"},
                    "citations": {"type": "array", "items": _CITATION_SCHEMA},
                },
            },
        },
        "important_dates": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["date", "description", "citations"],
                "properties": {
                    "date": {"type": "string"},
                    "description": {"type": "string"},
                    "citations": {"type": "array", "items": _CITATION_SCHEMA},
                },
            },
        },
        "important_figures": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "value", "unit", "context", "citations"],
                "properties": {
                    "label": {"type": "string"},
                    "value": {"type": "string"},
                    "unit": {"type": ["string", "null"]},
                    "context": {"type": "string"},
                    "citations": {"type": "array", "items": _CITATION_SCHEMA},
                },
            },
        },
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "entity_type", "role_or_context", "citations"],
                "properties": {
                    "name": {"type": "string"},
                    "entity_type": {"type": "string"},
                    "role_or_context": {"type": "string"},
                    "citations": {"type": "array", "items": _CITATION_SCHEMA},
                },
            },
        },
        "action_items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action", "owner", "deadline", "citations"],
                "properties": {
                    "action": {"type": "string"},
                    "owner": {"type": ["string", "null"]},
                    "deadline": {"type": ["string", "null"]},
                    "citations": {"type": "array", "items": _CITATION_SCHEMA},
                },
            },
        },
        "conclusions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["conclusion", "citations"],
                "properties": {
                    "conclusion": {"type": "string"},
                    "citations": {"type": "array", "items": _CITATION_SCHEMA},
                },
            },
        },
        "insufficient_evidence": {"type": "boolean"},
    },
}

_DETAIL_INSTRUCTIONS: dict[str, str] = {
    "brief": (
        "Provide a concise executive summary (2-4 sentences), top 3-5 key findings, "
        "and only the most critical dates, figures, entities, action items, and conclusions."
    ),
    "standard": (
        "Provide a balanced, comprehensive executive summary (1-2 paragraphs), clear section "
        "summaries covering all major sections/sheets, thorough key findings, key dates, "
        "quantitative figures, named entities, action items, and conclusions."
    ),
    "detailed": (
        "Provide an exhaustive, high-granularity executive summary and deep section-by-section / "
        "sheet-by-sheet breakdown covering every distinct topic, numerical metric, date, entity, "
        "obligation, action item, and conclusion supported by verbatim quotes."
    ),
}


def _usage_summary_dict(usage: AIUsageMetrics) -> dict[str, Any]:
    data = usage.model_dump(mode="json")
    data["prompt_tokens"] = usage.input_tokens
    data["completion_tokens"] = usage.output_tokens
    return data


def _deduplicate_citations(citations: list[VerifiedCitation]) -> list[dict[str, Any]]:
    seen: set[tuple[str, int | None, str | None, str]] = set()
    output: list[dict[str, Any]] = []
    for cit in citations:
        key = (
            str(cit.document_id or cit.raw_document_id),
            cit.page_number,
            cit.cell_ref,
            cit.quoted_text.strip(),
        )
        if key in seen:
            continue
        seen.add(key)
        output.append(cit.model_dump(mode="json"))
    return output


def _overall_verification_status(citations: list[VerifiedCitation]) -> str:
    if not citations:
        return "PENDING"
    statuses = {c.verification_status for c in citations}
    if statuses == {"VERIFIED"}:
        return "VERIFIED"
    if "VERIFIED" in statuses or "PARTIALLY_SUPPORTED" in statuses:
        return "PARTIAL"
    return "FAILED"


def _claim_status_from_citations(citations: list[VerifiedCitation]) -> tuple[str, float]:
    if not citations:
        return "UNSUPPORTED", 0.0
    if all(c.verification_status == "VERIFIED" for c in citations):
        avg = sum(c.support_score for c in citations) / len(citations)
        return "VERIFIED", round(avg, 4)
    if any(c.verification_status in {"VERIFIED", "PARTIALLY_SUPPORTED"} for c in citations):
        avg = sum(c.support_score for c in citations) / len(citations)
        return "PARTIALLY_SUPPORTED", round(avg, 4)
    return "UNSUPPORTED", 0.0


def _collect_and_assign_citations(
    payload: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[tuple[str, int, str]]]:
    """Collect raw citations with back-references `(section_key, item_index, claim_text)`."""
    raw_list: list[dict[str, Any]] = []
    owners: list[tuple[str, int, str]] = []

    section_text_fields = {
        "key_findings": "finding",
        "important_dates": "description",
        "important_figures": "context",
        "entities": "role_or_context",
        "action_items": "action",
        "conclusions": "conclusion",
    }

    for section_key, text_field in section_text_fields.items():
        items = payload.get(section_key)
        if not isinstance(items, list):
            payload[section_key] = []
            continue
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            claim_text = str(item.get(text_field) or "").strip()
            if section_key == "important_dates" and item.get("date"):
                claim_text = f"{item['date']}: {claim_text}".strip(": ")
            elif section_key == "important_figures" and item.get("label"):
                val = item.get("value", "")
                unit = item.get("unit") or ""
                claim_text = f"{item['label']}: {val} {unit} ({claim_text})".strip()
            elif section_key == "entities" and item.get("name"):
                claim_text = f"{item['name']} ({item.get('entity_type', 'Entity')}): {claim_text}"

            raw_cits = item.get("citations")
            if not isinstance(raw_cits, list):
                raw_cits = []
            for c in raw_cits:
                if isinstance(c, dict):
                    raw_list.append(c)
                    owners.append((section_key, idx, claim_text))

    return raw_list, owners


async def generate_summary(
    db: AsyncSession,
    *,
    workspace_id: UUID,
    document_ids: Sequence[UUID | str] | None = None,
    document_id: UUID | str | None = None,
    detail_level: str = "standard",
    title: str | None = None,
    transmission_consent: bool = False,
    provider: AIProvider | None = None,
    model: str | None = None,
    storage: StorageBackend | None = None,
    job_id: UUID | None = None,
    auto_commit: bool = True,
) -> dict[str, Any]:
    """Generate a single-document or multi-document structured summary via Grok + CitationValidator."""
    normalized_detail = (detail_level or "standard").strip().lower()
    if normalized_detail not in ALLOWED_DETAIL_LEVELS:
        raise AIValidationError(
            f"Unsupported detail_level {detail_level!r}; expected brief, standard, or detailed."
        )

    await ensure_transmission_consent(db, transmission_consent)

    effective_doc_ids: list[UUID | str] | None = None
    if document_ids:
        effective_doc_ids = list(document_ids)
    elif document_id is not None:
        effective_doc_ids = [document_id]

    docs = await resolve_workspace_documents(db, workspace_id, effective_doc_ids, min_documents=1)
    ordered_doc_ids = [d.id for d in docs]
    allowed_doc_set = set(ordered_doc_ids)

    active_provider = resolve_ai_provider(provider, model=model)
    context_bundle = await build_document_context(
        db,
        ordered_doc_ids,
        provider=active_provider,
        storage=storage,
        transmission_consent=transmission_consent,
    )

    detail_guidance = _DETAIL_INSTRUCTIONS[normalized_detail]
    doc_manifest_lines = [
        f"- document_id={meta.document_id} | filename={meta.filename} | pages={meta.page_count} | mode={meta.dispatch_strategy}"
        for meta in context_bundle.documents
    ]

    system_prompt = (
        "You are an evidence-first Document Intelligence analyst. "
        "Summarize ONLY facts directly supported by the provided document content. "
        f"{detail_guidance} "
        "For every finding, date, figure, entity, action item, and conclusion, attach exact citations "
        "using the exact `document_id`, `filename`, `page_number` (1-based), optional `sheet_name` and "
        "`cell_ref` (for spreadsheets), and a verbatim `quoted_text` excerpt copied from that page. "
        "Never invent document IDs, page numbers, cell references, or quotes. "
        "If the documents lack enough substantive text to summarize, set `insufficient_evidence` to true."
    )
    user_prompt = (
        f"Detail level: {normalized_detail}\n"
        f"Documents in scope:\n" + "\n".join(doc_manifest_lines) + "\n\n"
        "Page-tagged extracted context:\n"
        f"{context_bundle.context_text}"
    )

    cache_key = (
        f"summary:{workspace_id}:{normalized_detail}:"
        + ",".join(str(did) for did in sorted(ordered_doc_ids))
    )

    try:
        ai_response = await active_provider.generate_response(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            model=model,
            file_ids=context_bundle.file_ids or None,
            json_schema=SUMMARY_JSON_SCHEMA,
            schema_name="document_summary_response",
            prompt_cache_key=cache_key,
            temperature=0.1,
        )
    except AIProviderError as exc:
        await log_ai_usage(
            db,
            workspace_id=workspace_id,
            document_id=ordered_doc_ids[0] if len(ordered_doc_ids) == 1 else None,
            operation="SUMMARY",
            usage=AIUsageMetrics(provider=active_provider.provider_name, model=model or "grok-4.7"),
            status="ERROR",
            error_code=exc.error_code,
        )
        if auto_commit:
            await db.commit()
        raise

    parsed: dict[str, Any]
    if isinstance(ai_response.parsed_json, dict):
        parsed = dict(ai_response.parsed_json)
    else:
        try:
            loaded = json.loads(ai_response.text)
            if not isinstance(loaded, dict):
                raise AIValidationError("Grok summary output was not a JSON object.")
            parsed = loaded
        except json.JSONDecodeError as exc:
            raise AIValidationError(f"Grok summary output was not valid JSON: {exc.msg}") from exc

    raw_citations, owners = _collect_and_assign_citations(parsed)
    verified_citations = await CitationValidator.validate_citations(
        db, raw_citations, allowed_doc_ids=allowed_doc_set
    )

    # Map verified citations back to each section item
    grouped: dict[tuple[str, int], list[VerifiedCitation]] = {}
    claim_specs: list[tuple[str, list[VerifiedCitation]]] = []
    claim_texts_seen: dict[tuple[str, int], str] = {}

    for (sec_key, item_idx, claim_text), verified_cit in zip(owners, verified_citations):
        grouped.setdefault((sec_key, item_idx), []).append(verified_cit)
        if claim_text:
            claim_texts_seen[(sec_key, item_idx)] = claim_text

    for sec_key in (
        "key_findings",
        "important_dates",
        "important_figures",
        "entities",
        "action_items",
        "conclusions",
    ):
        items = parsed.get(sec_key)
        if not isinstance(items, list):
            continue
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            item_cits = grouped.get((sec_key, idx), [])
            item["citations"] = [c.model_dump(mode="json") for c in item_cits]
            ctext = claim_texts_seen.get((sec_key, idx))
            if ctext:
                claim_specs.append((ctext, item_cits))

    executive_summary = str(parsed.get("executive_summary") or "").strip()
    insufficient_evidence = bool(parsed.get("insufficient_evidence", False))
    if not executive_summary and not claim_specs:
        insufficient_evidence = True

    overall_status = _overall_verification_status(verified_citations)
    deduped_citations = _deduplicate_citations(verified_citations)

    coverage_payload = {
        "included_pages": context_bundle.included_pages,
        "total_pages": context_bundle.total_pages,
        "truncated": context_bundle.truncated,
        "documents": [m.model_dump(mode="json") for m in context_bundle.documents],
    }

    for sec in parsed.get("section_summaries") or []:
        if isinstance(sec, dict) and "summary" in sec and "content" not in sec:
            sec["content"] = sec["summary"]

    structured_payload: dict[str, Any] = {
        "detail_level": normalized_detail,
        "document_ids": [str(did) for did in ordered_doc_ids],
        "executive_summary": executive_summary,
        "section_summaries": parsed.get("section_summaries") or [],
        "key_findings": parsed.get("key_findings") or [],
        "important_dates": parsed.get("important_dates") or [],
        "important_figures": parsed.get("important_figures") or [],
        "entities": parsed.get("entities") or [],
        "action_items": parsed.get("action_items") or [],
        "conclusions": parsed.get("conclusions") or [],
        "citations": deduped_citations,
        "insufficient_evidence": insufficient_evidence,
        "model": ai_response.model,
        "usage": _usage_summary_dict(ai_response.usage),
    }

    summary_id = uuid.uuid4()
    is_single_doc = len(docs) == 1
    summary_title = (
        (title or "").strip()
        or (f"Summary: {docs[0].filename}" if is_single_doc else f"Collection Summary ({len(docs)} documents)")
    )[:255]

    if is_single_doc:
        doc_summary = DocumentSummary(
            id=summary_id,
            workspace_id=workspace_id,
            document_id=docs[0].id,
            collection_summary_id=None,
            summary_level=2,
            page_range_start=1,
            page_range_end=max(1, docs[0].page_count),
            summary_text=executive_summary or "(No summary generated)",
            structured_payload=structured_payload,
            coverage_stats=coverage_payload,
            verification_status=overall_status,
        )
        db.add(doc_summary)
        await db.flush()
        created_at = doc_summary.created_at
    else:
        coll_summary = CollectionSummary(
            id=summary_id,
            workspace_id=workspace_id,
            job_id=job_id,
            title=summary_title,
            summary_text=executive_summary or "(No summary generated)",
            structured_payload=structured_payload,
            coverage_manifest=coverage_payload,
            verification_status=overall_status,
            model_name=ai_response.model,
        )
        db.add(coll_summary)
        await db.flush()
        created_at = coll_summary.created_at

    # Persist verifiable Claims and grounded Citation FK rows
    for idx, (claim_text, item_cits) in enumerate(claim_specs):
        claim_status, claim_conf = _claim_status_from_citations(item_cits)
        claim_id = uuid.uuid4()
        claim = Claim(
            id=claim_id,
            workspace_id=workspace_id,
            source_type="DOCUMENT_SUMMARY" if is_single_doc else "COLLECTION_SUMMARY",
            source_id=summary_id,
            document_summary_id=summary_id if is_single_doc else None,
            collection_summary_id=None if is_single_doc else summary_id,
            claim_index=idx,
            claim_text=claim_text,
            verification_status=claim_status,
            confidence=claim_conf,
            verifier_notes=(
                "All citations unsupported or missing."
                if claim_status == "UNSUPPORTED"
                else None
            ),
        )
        db.add(claim)
        await db.flush()

        for vcit in item_cits:
            if (
                vcit.document_id is None
                or vcit.page_id is None
                or vcit.page_number is None
                or vcit.page_number < 1
            ):
                # Never fabricate FK Citation rows for hallucinated/non-existent pages
                continue
            loc_meta = dict(vcit.location_metadata)
            loc_meta["verification_status"] = vcit.verification_status
            loc_meta["filename"] = vcit.filename
            citation_row = Citation(
                workspace_id=workspace_id,
                claim_id=claim_id,
                document_id=vcit.document_id,
                page_id=vcit.page_id,
                element_id=vcit.element_id,
                page_number=vcit.page_number,
                quoted_text=vcit.quoted_text or "(empty quote)",
                location_metadata=loc_meta,
                support_score=vcit.support_score,
            )
            db.add(citation_row)

    await log_ai_usage(
        db,
        workspace_id=workspace_id,
        document_id=docs[0].id if is_single_doc else None,
        operation="SUMMARY",
        usage=ai_response.usage,
        status="SUCCESS",
    )

    if auto_commit:
        await db.commit()
    else:
        await db.flush()

    return _format_summary_dict(
        summary_id=summary_id,
        workspace_id=workspace_id,
        title=summary_title,
        summary_type="DOCUMENT" if is_single_doc else "COLLECTION",
        summary_text=executive_summary,
        structured_payload=structured_payload,
        coverage_manifest=coverage_payload,
        verification_status=overall_status,
        model=ai_response.model,
        created_at=created_at,
    )


def _format_summary_dict(
    *,
    summary_id: UUID,
    workspace_id: UUID,
    title: str,
    summary_type: str,
    summary_text: str,
    structured_payload: dict[str, Any],
    coverage_manifest: dict[str, Any],
    verification_status: str,
    model: str,
    created_at: datetime,
) -> dict[str, Any]:
    doc_ids = structured_payload.get("document_ids", [])
    return {
        "id": summary_id,
        "summary_id": summary_id,
        "workspace_id": workspace_id,
        "document_id": doc_ids[0] if len(doc_ids) == 1 else None,
        "document_ids": doc_ids,
        "title": title,
        "summary_type": summary_type,
        "detail_level": structured_payload.get("detail_level", "standard"),
        "executive_summary": structured_payload.get("executive_summary", summary_text),
        "summary_text": summary_text,
        "section_summaries": structured_payload.get("section_summaries", []),
        "key_findings": structured_payload.get("key_findings", []),
        "important_dates": structured_payload.get("important_dates", []),
        "important_figures": structured_payload.get("important_figures", []),
        "entities": structured_payload.get("entities", []),
        "action_items": structured_payload.get("action_items", []),
        "conclusions": structured_payload.get("conclusions", []),
        "citations": structured_payload.get("citations", []),
        "insufficient_evidence": bool(structured_payload.get("insufficient_evidence", False)),
        "verification_status": verification_status,
        "coverage_manifest": coverage_manifest,
        "model": model,
        "usage": structured_payload.get("usage"),
        "created_at": created_at,
    }


async def list_summaries(
    db: AsyncSession,
    *,
    workspace_id: UUID | None = None,
    document_id: UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """List persisted single-document and collection summaries optionally filtered by workspace/document."""
    items: list[dict[str, Any]] = []

    doc_stmt = (
        select(DocumentSummary)
        .where(DocumentSummary.summary_level == 2)
        .order_by(DocumentSummary.created_at.desc())
    )
    if workspace_id is not None:
        doc_stmt = doc_stmt.where(DocumentSummary.workspace_id == workspace_id)
    if document_id is not None:
        doc_stmt = doc_stmt.where(DocumentSummary.document_id == document_id)

    doc_rows = list((await db.execute(doc_stmt)).scalars().all())
    for row in doc_rows:
        payload = dict(row.structured_payload or {})
        if "document_ids" not in payload:
            payload["document_ids"] = [str(row.document_id)]
        items.append(
            _format_summary_dict(
                summary_id=row.id,
                workspace_id=row.workspace_id,
                title=f"Document Summary ({row.document_id})",
                summary_type="DOCUMENT",
                summary_text=row.summary_text,
                structured_payload=payload,
                coverage_manifest=dict(row.coverage_stats or {}),
                verification_status=row.verification_status,
                model=str(payload.get("model") or "grok-4.7"),
                created_at=row.created_at,
            )
        )

    coll_stmt = select(CollectionSummary).order_by(CollectionSummary.created_at.desc())
    if workspace_id is not None:
        coll_stmt = coll_stmt.where(CollectionSummary.workspace_id == workspace_id)
    coll_rows = list((await db.execute(coll_stmt)).scalars().all())

    if document_id is None:
        for row in coll_rows:
            payload = dict(row.structured_payload or {})
            items.append(
                _format_summary_dict(
                    summary_id=row.id,
                    workspace_id=row.workspace_id,
                    title=row.title,
                    summary_type="COLLECTION",
                    summary_text=row.summary_text,
                    structured_payload=payload,
                    coverage_manifest=dict(row.coverage_manifest or {}),
                    verification_status=row.verification_status,
                    model=row.model_name,
                    created_at=row.created_at,
                )
            )
    else:
        target_str = str(document_id)
        for row in coll_rows:
            payload = dict(row.structured_payload or {})
            doc_ids = [str(d) for d in payload.get("document_ids", [])]
            if target_str in doc_ids:
                items.append(
                    _format_summary_dict(
                        summary_id=row.id,
                        workspace_id=row.workspace_id,
                        title=row.title,
                        summary_type="COLLECTION",
                        summary_text=row.summary_text,
                        structured_payload=payload,
                        coverage_manifest=dict(row.coverage_manifest or {}),
                        verification_status=row.verification_status,
                        model=row.model_name,
                        created_at=row.created_at,
                    )
                )

    items.sort(key=lambda item: item["created_at"], reverse=True)
    return {
        "summaries": items[offset : offset + limit],
        "total": len(items),
    }


async def get_summary(
    db: AsyncSession,
    summary_id: UUID,
) -> dict[str, Any] | None:
    """Retrieve a persisted DocumentSummary or CollectionSummary by ID."""
    coll_row = (
        await db.execute(
            select(CollectionSummary)
            .where(CollectionSummary.id == summary_id)
            .options(selectinload(CollectionSummary.claims).selectinload(Claim.citations))
        )
    ).scalar_one_or_none()
    if coll_row is not None:
        payload = dict(coll_row.structured_payload or {})
        out = _format_summary_dict(
            summary_id=coll_row.id,
            workspace_id=coll_row.workspace_id,
            title=coll_row.title,
            summary_type="COLLECTION",
            summary_text=coll_row.summary_text,
            structured_payload=payload,
            coverage_manifest=dict(coll_row.coverage_manifest or {}),
            verification_status=coll_row.verification_status,
            model=coll_row.model_name,
            created_at=coll_row.created_at,
        )
        out["claims"] = [
            {
                "claim_id": c.id,
                "claim_text": c.claim_text,
                "verification_status": c.verification_status,
                "confidence": c.confidence,
                "citations": [
                    {
                        "citation_id": cit.id,
                        "document_id": cit.document_id,
                        "document_name": str((cit.location_metadata or {}).get("filename") or ""),
                        "page_number": cit.page_number,
                        "element_id": cit.element_id,
                        "evidence_id": cit.evidence_id,
                        "quoted_text": cit.quoted_text,
                        "location_metadata": cit.location_metadata,
                    }
                    for cit in c.citations
                ],
            }
            for c in sorted(coll_row.claims, key=lambda x: x.claim_index)
        ]
        return out

    doc_row = (
        await db.execute(
            select(DocumentSummary)
            .where(DocumentSummary.id == summary_id)
            .options(selectinload(DocumentSummary.claims).selectinload(Claim.citations))
        )
    ).scalar_one_or_none()
    if doc_row is not None:
        payload = dict(doc_row.structured_payload or {})
        if "document_ids" not in payload:
            payload["document_ids"] = [str(doc_row.document_id)]
        out = _format_summary_dict(
            summary_id=doc_row.id,
            workspace_id=doc_row.workspace_id,
            title=f"Document Summary ({doc_row.document_id})",
            summary_type="DOCUMENT",
            summary_text=doc_row.summary_text,
            structured_payload=payload,
            coverage_manifest=dict(doc_row.coverage_stats or {}),
            verification_status=doc_row.verification_status,
            model=str(payload.get("model") or "grok-4.7"),
            created_at=doc_row.created_at,
        )
        out["claims"] = [
            {
                "claim_id": c.id,
                "claim_text": c.claim_text,
                "verification_status": c.verification_status,
                "confidence": c.confidence,
                "citations": [
                    {
                        "citation_id": cit.id,
                        "document_id": cit.document_id,
                        "document_name": str((cit.location_metadata or {}).get("filename") or ""),
                        "page_number": cit.page_number,
                        "element_id": cit.element_id,
                        "evidence_id": cit.evidence_id,
                        "quoted_text": cit.quoted_text,
                        "location_metadata": cit.location_metadata,
                    }
                    for cit in c.citations
                ],
            }
            for c in sorted(doc_row.claims, key=lambda x: x.claim_index)
        ]
        return out

    return None
