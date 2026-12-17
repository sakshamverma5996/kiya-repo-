"""Grok-powered multi-document comparison and contradiction detection preserving both sources."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Sequence
import uuid
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai_providers.base import AIProvider, AIUsageMetrics
from app.ai_providers.exceptions import AIProviderError, AIValidationError
from app.models.entities import Conflict, Document, DocumentElement, EvidenceRecord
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

_ALLOWED_CONFLICT_TYPES: frozenset[str] = frozenset(
    {"NUMERIC_MISMATCH", "TEMPORAL_MISMATCH", "POLICY_CONTRADICTION", "ENTITY_DISCREPANCY"}
)
_ALLOWED_SEVERITIES: frozenset[str] = frozenset({"CRITICAL", "HIGH", "MEDIUM", "LOW"})

_CMP_CITATION_SCHEMA: dict[str, Any] = {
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

_CONTRADICTION_SIDE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "document_id",
        "filename",
        "page_number",
        "sheet_name",
        "cell_ref",
        "claim_summary",
        "quoted_text",
    ],
    "properties": {
        "document_id": {"type": "string"},
        "filename": {"type": "string"},
        "page_number": {"type": ["integer", "null"]},
        "sheet_name": {"type": ["string", "null"]},
        "cell_ref": {"type": ["string", "null"]},
        "claim_summary": {"type": "string"},
        "quoted_text": {"type": "string"},
    },
}

COMPARE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "common_themes",
        "comparisons",
        "important_dates",
        "numerical_comparisons",
        "contradictions",
        "insufficient_evidence",
    ],
    "properties": {
        "common_themes": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["theme", "summary", "citations"],
                "properties": {
                    "theme": {"type": "string"},
                    "summary": {"type": "string"},
                    "citations": {"type": "array", "items": _CMP_CITATION_SCHEMA},
                },
            },
        },
        "comparisons": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["dimension", "summary", "per_document"],
                "properties": {
                    "dimension": {"type": "string"},
                    "summary": {"type": "string"},
                    "per_document": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["document_id", "filename", "position", "citations"],
                            "properties": {
                                "document_id": {"type": "string"},
                                "filename": {"type": "string"},
                                "position": {"type": "string"},
                                "citations": {"type": "array", "items": _CMP_CITATION_SCHEMA},
                            },
                        },
                    },
                },
            },
        },
        "important_dates": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["date", "event", "citations"],
                "properties": {
                    "date": {"type": "string"},
                    "event": {"type": "string"},
                    "citations": {"type": "array", "items": _CMP_CITATION_SCHEMA},
                },
            },
        },
        "numerical_comparisons": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["metric", "variance_note", "entries"],
                "properties": {
                    "metric": {"type": "string"},
                    "variance_note": {"type": "string"},
                    "entries": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["document_id", "filename", "value", "unit", "period", "citations"],
                            "properties": {
                                "document_id": {"type": "string"},
                                "filename": {"type": "string"},
                                "value": {"type": "string"},
                                "unit": {"type": ["string", "null"]},
                                "period": {"type": ["string", "null"]},
                                "citations": {"type": "array", "items": _CMP_CITATION_SCHEMA},
                            },
                        },
                    },
                },
            },
        },
        "contradictions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "conflict_type",
                    "severity",
                    "topic",
                    "description",
                    "source_a",
                    "source_b",
                ],
                "properties": {
                    "conflict_type": {
                        "type": "string",
                        "enum": [
                            "NUMERIC_MISMATCH",
                            "TEMPORAL_MISMATCH",
                            "POLICY_CONTRADICTION",
                            "ENTITY_DISCREPANCY",
                        ],
                    },
                    "severity": {
                        "type": "string",
                        "enum": ["CRITICAL", "HIGH", "MEDIUM", "LOW"],
                    },
                    "topic": {"type": "string"},
                    "description": {"type": "string"},
                    "source_a": _CONTRADICTION_SIDE_SCHEMA,
                    "source_b": _CONTRADICTION_SIDE_SCHEMA,
                },
            },
        },
        "insufficient_evidence": {"type": "boolean"},
    },
}


def _normalize_conflict_type(raw: Any) -> str:
    val = str(raw or "").strip().upper()
    if val in _ALLOWED_CONFLICT_TYPES:
        return val
    if "NUM" in val or "FINANC" in val or "FIGURE" in val:
        return "NUMERIC_MISMATCH"
    if "DATE" in val or "TIME" in val or "TEMPORAL" in val:
        return "TEMPORAL_MISMATCH"
    if "ENTITY" in val or "NAME" in val:
        return "ENTITY_DISCREPANCY"
    return "POLICY_CONTRADICTION"


def _normalize_severity(raw: Any) -> str:
    val = str(raw or "").strip().upper()
    return val if val in _ALLOWED_SEVERITIES else "MEDIUM"


async def _resolve_element_for_citation(
    db: AsyncSession,
    *,
    workspace_id: UUID,
    vcit: VerifiedCitation,
) -> DocumentElement | None:
    """Locate or safely anchor a DocumentElement on an existing persisted Page."""
    if vcit.document_id is None or vcit.page_id is None or vcit.page_number is None:
        return None

    if vcit.element_id is not None:
        el = (
            await db.execute(
                select(DocumentElement).where(DocumentElement.id == vcit.element_id)
            )
        ).scalar_one_or_none()
        if el is not None:
            return el

    first_el = (
        await db.execute(
            select(DocumentElement)
            .where(
                DocumentElement.workspace_id == workspace_id,
                DocumentElement.document_id == vcit.document_id,
                DocumentElement.page_id == vcit.page_id,
                DocumentElement.page_number == vcit.page_number,
            )
            .order_by(DocumentElement.element_index.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if first_el is not None:
        return first_el

    # Only if the page has zero elements (e.g. raw page without decomposed elements),
    # anchor a faithful paragraph element mirroring the page quote.
    fallback_el = DocumentElement(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        document_id=vcit.document_id,
        page_id=vcit.page_id,
        page_number=vcit.page_number,
        element_index=0,
        element_type="paragraph",
        content_text=vcit.quoted_text or "(page text)",
        confidence=1.0,
        metadata_={"source": "conflict_anchor"},
    )
    db.add(fallback_el)
    await db.flush()
    return fallback_el


async def compare_and_detect_contradictions(
    db: AsyncSession,
    *,
    workspace_id: UUID,
    document_ids: Sequence[UUID | str],
    focus_topic: str | None = None,
    transmission_consent: bool = False,
    provider: AIProvider | None = None,
    model: str | None = None,
    storage: StorageBackend | None = None,
    auto_commit: bool = True,
) -> dict[str, Any]:
    """Compare multiple documents and detect contradictions preserving both conflicting sources."""
    started = time.perf_counter()
    await ensure_transmission_consent(db, transmission_consent)

    docs = await resolve_workspace_documents(db, workspace_id, document_ids, min_documents=2)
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

    doc_manifest = "\n".join(
        f"- document_id={m.document_id} | filename={m.filename} | pages={m.page_count} | mode={m.dispatch_strategy}"
        for m in context_bundle.documents
    )
    focus_line = f"Focus topic: {focus_topic.strip()}\n" if focus_topic and focus_topic.strip() else ""

    system_prompt = (
        "You are an evidence-first multi-document comparison and contradiction analyst. "
        "Compare the provided documents across themes, positions, dates, numerical metrics, and contradictions. "
        "CRITICAL RULE FOR CONTRADICTIONS: Whenever two documents disagree, ALWAYS preserve BOTH sides "
        "equally (`source_a` and `source_b`) with exact `document_id`, `filename`, `page_number`, "
        "optional `sheet_name` and `cell_ref`, a clear `claim_summary`, and a verbatim `quoted_text` excerpt "
        "from each source page. Never reconcile away or discard either side of a contradiction, and never "
        "fabricate citations or page numbers."
    )
    user_prompt = (
        f"{focus_line}"
        f"Documents in scope:\n{doc_manifest}\n\n"
        f"Page-tagged extracted context:\n{context_bundle.context_text}"
    )

    cache_key = (
        f"compare:{workspace_id}:"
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
            json_schema=COMPARE_JSON_SCHEMA,
            schema_name="document_comparison_response",
            prompt_cache_key=cache_key,
            temperature=0.1,
        )
    except AIProviderError as exc:
        await log_ai_usage(
            db,
            workspace_id=workspace_id,
            document_id=None,
            operation="COMPARE",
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
                raise AIValidationError("Grok comparison output was not a JSON object.")
            parsed = loaded
        except json.JSONDecodeError as exc:
            raise AIValidationError(f"Grok comparison output was not valid JSON: {exc.msg}") from exc

    # Batch-validate all citations across comparison sections + both sides of contradictions
    raw_batch: list[dict[str, Any]] = []
    bindings: list[tuple[str, Any]] = []

    def _enqueue_citations(items: Any, tag: str) -> None:
        if not isinstance(items, list):
            return
        for obj in items:
            if not isinstance(obj, dict):
                continue
            cits = obj.get("citations")
            if isinstance(cits, list):
                start = len(raw_batch)
                valid_dicts = [c for c in cits if isinstance(c, dict)]
                raw_batch.extend(valid_dicts)
                end = len(raw_batch)
                bindings.append((tag, (obj, start, end)))

    _enqueue_citations(parsed.get("common_themes"), "cit_list")
    _enqueue_citations(parsed.get("important_dates"), "cit_list")

    for cmp_item in parsed.get("comparisons") or []:
        if isinstance(cmp_item, dict):
            _enqueue_citations(cmp_item.get("per_document"), "cit_list")

    for num_item in parsed.get("numerical_comparisons") or []:
        if isinstance(num_item, dict):
            _enqueue_citations(num_item.get("entries"), "cit_list")

    contradiction_bindings: list[tuple[dict[str, Any], int, int]] = []
    for raw_conf in parsed.get("contradictions") or []:
        if not isinstance(raw_conf, dict):
            continue
        side_a = raw_conf.get("source_a") if isinstance(raw_conf.get("source_a"), dict) else {}
        side_b = raw_conf.get("source_b") if isinstance(raw_conf.get("source_b"), dict) else {}
        idx_a = len(raw_batch)
        raw_batch.append(side_a)
        idx_b = len(raw_batch)
        raw_batch.append(side_b)
        contradiction_bindings.append((raw_conf, idx_a, idx_b))

    verified_batch = await CitationValidator.validate_citations(
        db, raw_batch, allowed_doc_ids=allowed_doc_set
    )

    for tag, payload_ref in bindings:
        if tag == "cit_list":
            obj, start, end = payload_ref
            obj["citations"] = [c.model_dump(mode="json") for c in verified_batch[start:end]]

    contradictions_out: list[dict[str, Any]] = []
    for raw_conf, idx_a, idx_b in contradiction_bindings:
        vcit_a = verified_batch[idx_a]
        vcit_b = verified_batch[idx_b]
        side_a_raw = raw_conf.get("source_a") if isinstance(raw_conf.get("source_a"), dict) else {}
        side_b_raw = raw_conf.get("source_b") if isinstance(raw_conf.get("source_b"), dict) else {}

        claim_a = str(side_a_raw.get("claim_summary") or "").strip()
        claim_b = str(side_b_raw.get("claim_summary") or "").strip()
        conflict_type = _normalize_conflict_type(raw_conf.get("conflict_type"))
        severity = _normalize_severity(raw_conf.get("severity"))
        topic = str(raw_conf.get("topic") or focus_topic or "Cross-document contradiction").strip()
        description = str(raw_conf.get("description") or "").strip()

        side_a_grounded = (
            vcit_a.verification_status in {"VERIFIED", "PARTIALLY_SUPPORTED"}
            and vcit_a.document_id is not None
            and vcit_a.page_id is not None
        )
        side_b_grounded = (
            vcit_b.verification_status in {"VERIFIED", "PARTIALLY_SUPPORTED"}
            and vcit_b.document_id is not None
            and vcit_b.page_id is not None
        )

        conflict_id: UUID | None = None
        persisted = False

        if side_a_grounded and side_b_grounded:
            el_a = await _resolve_element_for_citation(db, workspace_id=workspace_id, vcit=vcit_a)
            el_b = await _resolve_element_for_citation(db, workspace_id=workspace_id, vcit=vcit_b)
            if el_a is not None and el_b is not None:
                ev_a = EvidenceRecord(
                    evidence_id=uuid.uuid4(),
                    workspace_id=workspace_id,
                    document_id=el_a.document_id,
                    page_id=el_a.page_id,
                    page_number=el_a.page_number,
                    element_id=el_a.id,
                    element_type=el_a.element_type,
                    subject=topic[:500],
                    predicate=conflict_type,
                    value=claim_a or vcit_a.quoted_text,
                    exact_source_text=vcit_a.quoted_text or el_a.content_text,
                    extraction_confidence=vcit_a.support_score,
                    metadata_={
                        "filename": vcit_a.filename,
                        "sheet_name": vcit_a.sheet_name,
                        "cell_ref": vcit_a.cell_ref,
                        "verification_status": vcit_a.verification_status,
                    },
                )
                ev_b = EvidenceRecord(
                    evidence_id=uuid.uuid4(),
                    workspace_id=workspace_id,
                    document_id=el_b.document_id,
                    page_id=el_b.page_id,
                    page_number=el_b.page_number,
                    element_id=el_b.id,
                    element_type=el_b.element_type,
                    subject=topic[:500],
                    predicate=conflict_type,
                    value=claim_b or vcit_b.quoted_text,
                    exact_source_text=vcit_b.quoted_text or el_b.content_text,
                    extraction_confidence=vcit_b.support_score,
                    metadata_={
                        "filename": vcit_b.filename,
                        "sheet_name": vcit_b.sheet_name,
                        "cell_ref": vcit_b.cell_ref,
                        "verification_status": vcit_b.verification_status,
                    },
                )
                db.add(ev_a)
                db.add(ev_b)
                await db.flush()

                conflict_id = uuid.uuid4()
                conflict_row = Conflict(
                    id=conflict_id,
                    workspace_id=workspace_id,
                    evidence_a_id=ev_a.evidence_id,
                    evidence_b_id=ev_b.evidence_id,
                    conflict_type=conflict_type,
                    detection_method="LLM_SEMANTIC",
                    severity=severity,
                    description=description or f"{claim_a} vs {claim_b}",
                    resolution_status="OPEN",
                    metadata_={
                        "topic": topic,
                        "focus_topic": focus_topic,
                        "source_a": vcit_a.model_dump(mode="json"),
                        "source_b": vcit_b.model_dump(mode="json"),
                    },
                )
                db.add(conflict_row)
                await db.flush()
                persisted = True

        if side_a_grounded and side_b_grounded:
            overall_side_status = (
                "VERIFIED"
                if vcit_a.verification_status == "VERIFIED"
                and vcit_b.verification_status == "VERIFIED"
                else "PARTIALLY_SUPPORTED"
            )
        elif side_a_grounded or side_b_grounded:
            overall_side_status = "PARTIALLY_SUPPORTED"
        else:
            overall_side_status = "UNSUPPORTED"

        contradictions_out.append(
            {
                "id": conflict_id,
                "conflict_type": conflict_type,
                "severity": severity,
                "topic": topic,
                "description": description,
                "verification_status": overall_side_status,
                "persisted": persisted,
                "source_a": {
                    **vcit_a.model_dump(mode="json"),
                    "claim_summary": claim_a,
                },
                "source_b": {
                    **vcit_b.model_dump(mode="json"),
                    "claim_summary": claim_b,
                },
            }
        )

    await log_ai_usage(
        db,
        workspace_id=workspace_id,
        document_id=None,
        operation="COMPARE",
        usage=ai_response.usage,
        status="SUCCESS",
    )

    if auto_commit:
        await db.commit()
    else:
        await db.flush()

    usage_dict = ai_response.usage.model_dump(mode="json")
    usage_dict["prompt_tokens"] = ai_response.usage.input_tokens
    usage_dict["completion_tokens"] = ai_response.usage.output_tokens

    total_latency_ms = int((time.perf_counter() - started) * 1000)
    return {
        "workspace_id": workspace_id,
        "document_ids": ordered_doc_ids,
        "focus_topic": focus_topic,
        "common_themes": parsed.get("common_themes") or [],
        "comparisons": parsed.get("comparisons") or [],
        "important_dates": parsed.get("important_dates") or [],
        "numerical_comparisons": parsed.get("numerical_comparisons") or [],
        "contradictions": contradictions_out,
        "insufficient_evidence": bool(parsed.get("insufficient_evidence", False)),
        "usage": usage_dict,
        "model": ai_response.model,
        "latency_ms": total_latency_ms,
    }


def _format_evidence_record(ev: EvidenceRecord, filename_by_doc: dict[UUID, str]) -> dict[str, Any]:
    meta = dict(ev.metadata_ or {})
    if ev.document_id in filename_by_doc and "filename" not in meta:
        meta["filename"] = filename_by_doc[ev.document_id]
    return {
        "evidence_id": ev.evidence_id,
        "workspace_id": ev.workspace_id,
        "document_id": ev.document_id,
        "document_name": filename_by_doc.get(ev.document_id, str(meta.get("filename") or "")),
        "page_number": ev.page_number,
        "element_id": ev.element_id,
        "element_type": ev.element_type,
        "subject": ev.subject,
        "predicate": ev.predicate,
        "value": ev.value,
        "unit": ev.unit,
        "reporting_period": ev.reporting_period,
        "exact_source_text": ev.exact_source_text,
        "extraction_confidence": ev.extraction_confidence,
        "metadata": meta,
        "page_id": ev.page_id,
        "created_at": ev.created_at,
    }


async def list_conflicts(
    db: AsyncSession,
    *,
    workspace_id: UUID,
    severity: str | None = None,
    resolution_status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """List persisted contradictions in a workspace preserving both conflicting sources."""
    base_filter = [Conflict.workspace_id == workspace_id]
    if severity:
        base_filter.append(Conflict.severity == severity.strip().upper())
    if resolution_status:
        base_filter.append(Conflict.resolution_status == resolution_status.strip().upper())

    total = int(
        (await db.execute(select(func.count(Conflict.id)).where(*base_filter))).scalar_one()
        or 0
    )

    stmt = (
        select(Conflict)
        .where(*base_filter)
        .options(selectinload(Conflict.evidence_a), selectinload(Conflict.evidence_b))
        .order_by(Conflict.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = list((await db.execute(stmt)).scalars().all())

    doc_ids: set[UUID] = set()
    for row in rows:
        if row.evidence_a is not None:
            doc_ids.add(row.evidence_a.document_id)
        if row.evidence_b is not None:
            doc_ids.add(row.evidence_b.document_id)

    filename_by_doc: dict[UUID, str] = {}
    if doc_ids:
        docs = (
            await db.execute(select(Document.id, Document.filename).where(Document.id.in_(doc_ids)))
        ).all()
        filename_by_doc = {did: fname for did, fname in docs}

    formatted: list[dict[str, Any]] = []
    for row in rows:
        formatted.append(
            {
                "id": row.id,
                "workspace_id": row.workspace_id,
                "conflict_type": row.conflict_type,
                "detection_method": row.detection_method,
                "severity": row.severity,
                "description": row.description,
                "resolution_status": row.resolution_status,
                "evidence_a": (
                    _format_evidence_record(row.evidence_a, filename_by_doc)
                    if row.evidence_a is not None
                    else None
                ),
                "evidence_b": (
                    _format_evidence_record(row.evidence_b, filename_by_doc)
                    if row.evidence_b is not None
                    else None
                ),
                "metadata": dict(row.metadata_ or {}),
                "created_at": row.created_at,
            }
        )

    return {
        "workspace_id": workspace_id,
        "total": total,
        "conflicts": formatted,
    }
