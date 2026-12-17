"""xAI Grok API provider implemented over httpx.AsyncClient."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import email.utils
import json
import logging
import mimetypes
from pathlib import Path
import random
import time
from typing import Any, AsyncIterator

import httpx

from app.ai_providers.base import (
    AIProvider,
    AIResponse,
    AIUsageMetrics,
    ConnectionTestResult,
    RemoteFileInfo,
)
from app.ai_providers.exceptions import (
    AIAuthenticationError,
    AIPayloadTooLargeError,
    AIProviderError,
    AIRateLimitError,
    AITimeoutError,
    AIValidationError,
)
from app.ai_providers.provider_config import (
    CredentialStore,
    ProviderSettings,
    estimate_cost_usd,
)

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


def _detect_image_mime(image_bytes: bytes) -> str:
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image_bytes.startswith(b"RIFF") and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    if image_bytes.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    return "image/png"


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    raw = header_value.strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        parsed_dt = email.utils.parsedate_to_datetime(raw)
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
        delta = (parsed_dt - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, delta)
    except Exception:
        return None


def _safe_error_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])
            if isinstance(err, str) and err.strip():
                return err.strip()
            if payload.get("message"):
                return str(payload["message"])
            if payload.get("detail"):
                return str(payload["detail"])
    except Exception:
        pass
    text = response.text.strip()
    return text[:300] if text else f"HTTP {response.status_code}"


def _extract_response_text(payload: dict[str, Any]) -> tuple[str, str | None]:
    """Extract assistant text and finish/status reason from xAI /v1/responses output."""
    finish_reason: str | None = payload.get("status")
    direct_text = payload.get("output_text")
    if isinstance(direct_text, str) and direct_text:
        return direct_text, finish_reason

    collected: list[str] = []
    output_items = payload.get("output")
    if isinstance(output_items, list):
        for item in output_items:
            if not isinstance(item, dict):
                continue
            item_status = item.get("status")
            if item_status:
                finish_reason = str(item_status)
            content = item.get("content")
            if isinstance(content, str) and content:
                collected.append(content)
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype in {"output_text", "text", None}:
                        txt = block.get("text")
                        if isinstance(txt, str) and txt:
                            collected.append(txt)

    if collected:
        return "\n".join(collected), finish_reason

    # Fallback compatibility for chat-completions shaped mocks
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            finish_reason = first.get("finish_reason") or finish_reason
            msg = first.get("message")
            if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                return msg["content"], finish_reason

    return "", finish_reason


def _parse_usage_metrics(
    payload: dict[str, Any],
    *,
    model: str,
    latency_ms: float,
) -> AIUsageMetrics:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return AIUsageMetrics(provider="grok", model=model, latency_ms=round(latency_ms, 2))

    input_details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
    output_details = (
        usage.get("output_tokens_details") or usage.get("completion_tokens_details") or {}
    )

    input_tokens = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    cached_tokens = int(
        (input_details.get("cached_tokens") if isinstance(input_details, dict) else 0)
        or usage.get("cached_tokens")
        or 0
    )
    output_tokens = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    reasoning_tokens = int(
        (output_details.get("reasoning_tokens") if isinstance(output_details, dict) else 0)
        or usage.get("reasoning_tokens")
        or 0
    )
    total_tokens = int(usage.get("total_tokens") or (input_tokens + output_tokens))
    estimated_cost = estimate_cost_usd(
        model,
        input_tokens=input_tokens,
        cached_tokens=cached_tokens,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning_tokens,
    )
    return AIUsageMetrics(
        provider="grok",
        model=model,
        input_tokens=input_tokens,
        cached_tokens=cached_tokens,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning_tokens,
        total_tokens=total_tokens,
        estimated_cost_usd=estimated_cost,
        latency_ms=round(latency_ms, 2),
    )


def _strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return text


def _normalize_input_messages(
    messages: list[dict[str, Any]],
    file_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Normalize chat messages for xAI /v1/responses and attach input_file items safely."""
    normalized: list[dict[str, Any]] = []
    for msg in messages:
        role = str(msg.get("role") or "user")
        content = msg.get("content", "")
        if isinstance(content, list):
            blocks: list[dict[str, Any]] = []
            for block in content:
                if isinstance(block, dict):
                    btype = block.get("type")
                    if btype == "text":
                        converted = dict(block)
                        converted["type"] = "input_text"
                        blocks.append(converted)
                    else:
                        blocks.append(dict(block))
                else:
                    blocks.append({"type": "input_text", "text": str(block)})
            normalized.append({"role": role, "content": blocks})
        else:
            normalized.append({"role": role, "content": str(content)})

    if file_ids:
        target_idx: int | None = None
        for idx in range(len(normalized) - 1, -1, -1):
            if normalized[idx]["role"] == "user":
                target_idx = idx
                break
        if target_idx is None:
            normalized.append({"role": "user", "content": []})
            target_idx = len(normalized) - 1

        user_msg = normalized[target_idx]
        existing_content = user_msg["content"]
        if isinstance(existing_content, str):
            content_blocks: list[dict[str, Any]] = (
                [{"type": "input_text", "text": existing_content}] if existing_content else []
            )
        else:
            content_blocks = list(existing_content)

        for fid in file_ids:
            cleaned_fid = str(fid).strip()
            if cleaned_fid:
                content_blocks.append({"type": "input_file", "file_id": cleaned_fid})

        user_msg["content"] = content_blocks

    return normalized


class GrokProvider(AIProvider):
    """xAI Grok provider client targeting https://api.x.ai/v1."""

    provider_name: str = "grok"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        credential_store: CredentialStore | None = None,
        settings: ProviderSettings | None = None,
        http_client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._explicit_api_key = api_key.strip() if api_key and api_key.strip() else None
        self.credential_store = credential_store or CredentialStore()
        self.settings = settings or ProviderSettings()
        self._external_client = http_client
        self._transport = transport
        self._context_client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> GrokProvider:
        if self._external_client is None and self._context_client is None:
            self._context_client = self._build_client()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._context_client is not None:
            await self._context_client.aclose()
            self._context_client = None

    def _build_client(self) -> httpx.AsyncClient:
        timeout = httpx.Timeout(
            timeout=self.settings.request_timeout_seconds,
            connect=self.settings.connect_timeout_seconds,
        )
        kwargs: dict[str, Any] = {
            "base_url": self.settings.base_url,
            "timeout": timeout,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    @asynccontextmanager
    async def _client_session(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._external_client is not None:
            yield self._external_client
            return
        if self._context_client is not None:
            yield self._context_client
            return
        async with self._build_client() as client:
            yield client

    def _resolve_api_key(self, api_key_override: str | None = None) -> str:
        if api_key_override and api_key_override.strip():
            return api_key_override.strip()
        if self._explicit_api_key:
            return self._explicit_api_key
        stored = self.credential_store.get_api_key()
        if stored:
            return stored
        raise AIAuthenticationError(
            "xAI API key is not configured. Save a key in Settings or set XAI_API_KEY."
        )

    def _compute_backoff(self, attempt: int, retry_after: float | None = None) -> float:
        if retry_after is not None:
            return min(self.settings.retry_max_seconds, max(0.05, retry_after))
        base = self.settings.retry_base_seconds * (2**attempt)
        jitter = random.uniform(0.0, min(0.5, base * 0.25))
        return min(self.settings.retry_max_seconds, base + jitter)

    def _raise_for_status(self, response: httpx.Response) -> None:
        status = response.status_code
        msg = _safe_error_message(response)
        if status in (401, 403):
            raise AIAuthenticationError(
                f"xAI authentication failed (HTTP {status}): {msg}",
                status_code=status,
            )
        if status == 429:
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            raise AIRateLimitError(
                f"xAI rate limit exceeded (HTTP 429): {msg}",
                retry_after_seconds=retry_after,
            )
        if status == 413:
            raise AIPayloadTooLargeError(
                f"xAI payload too large (HTTP 413): {msg}",
                status_code=status,
            )
        if status in (400, 422):
            raise AIValidationError(
                f"xAI rejected request payload (HTTP {status}): {msg}",
                status_code=status,
            )
        if status >= 500:
            raise AIProviderError(
                f"xAI upstream server error (HTTP {status}): {msg}",
                status_code=status,
                error_code="AI_UPSTREAM_ERROR",
                retryable=True,
            )
        raise AIProviderError(
            f"xAI API error (HTTP {status}): {msg}",
            status_code=status,
            error_code="AI_HTTP_ERROR",
            retryable=False,
        )

    async def _request_with_retry(
        self,
        method: str,
        path: str,
        *,
        api_key: str,
        json_body: dict[str, Any] | None = None,
        files: list[tuple[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        req_headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        }
        if headers:
            req_headers.update(headers)

        max_attempts = self.settings.max_retries + 1
        last_exc: Exception | None = None

        async with self._client_session() as client:
            for attempt in range(max_attempts):
                try:
                    response = await client.request(
                        method,
                        path,
                        headers=req_headers,
                        json=json_body,
                        files=files,
                    )
                except httpx.TimeoutException as exc:
                    last_exc = AITimeoutError(
                        f"xAI request to {path} timed out ({type(exc).__name__})."
                    )
                    if attempt < max_attempts - 1:
                        delay = self._compute_backoff(attempt)
                        logger.warning(
                            "Grok request timeout on %s (attempt %d/%d); retrying in %.2fs",
                            path,
                            attempt + 1,
                            max_attempts,
                            delay,
                        )
                        await asyncio.sleep(delay)
                        continue
                    raise last_exc from exc
                except httpx.TransportError as exc:
                    last_exc = AIProviderError(
                        f"Network error communicating with xAI API ({type(exc).__name__}).",
                        error_code="AI_NETWORK_ERROR",
                        retryable=True,
                    )
                    if attempt < max_attempts - 1:
                        delay = self._compute_backoff(attempt)
                        logger.warning(
                            "Grok network error on %s (attempt %d/%d); retrying in %.2fs",
                            path,
                            attempt + 1,
                            max_attempts,
                            delay,
                        )
                        await asyncio.sleep(delay)
                        continue
                    raise last_exc from exc

                if response.status_code < 400:
                    return response

                if response.status_code in _RETRYABLE_STATUS_CODES and attempt < max_attempts - 1:
                    retry_after = (
                        _parse_retry_after(response.headers.get("Retry-After"))
                        if response.status_code == 429
                        else None
                    )
                    delay = self._compute_backoff(attempt, retry_after=retry_after)
                    logger.warning(
                        "Grok HTTP %d on %s (attempt %d/%d); backing off %.2fs",
                        response.status_code,
                        path,
                        attempt + 1,
                        max_attempts,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue

                self._raise_for_status(response)

        if last_exc is not None:
            raise last_exc
        raise AIProviderError("Unexpected retry termination calling xAI API.")

    async def test_connection(
        self,
        model: str | None = None,
        *,
        api_key_override: str | None = None,
    ) -> ConnectionTestResult:
        """Verify xAI API reachability and credentials via GET /v1/models (with safe fallback)."""
        target_model = (model or self.settings.default_model).strip() or self.settings.default_model
        start = time.perf_counter()

        try:
            api_key = self._resolve_api_key(api_key_override=api_key_override)
        except AIAuthenticationError as exc:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            return ConnectionTestResult(
                ok=False,
                provider=self.provider_name,
                model=target_model,
                latency_ms=elapsed_ms,
                message=exc.message,
            )

        try:
            resp = await self._request_with_retry("GET", "/models", api_key=api_key)
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            payload = resp.json() if resp.content else {}
            models_data = payload.get("data") if isinstance(payload, dict) else []
            available_ids = [
                str(item["id"])
                for item in (models_data or [])
                if isinstance(item, dict) and item.get("id")
            ]
            return ConnectionTestResult(
                ok=True,
                provider=self.provider_name,
                model=target_model,
                latency_ms=elapsed_ms,
                message="Connected to xAI Grok API successfully.",
                available_models=available_ids,
            )
        except AIProviderError as exc:
            # If /models is blocked or unavailable, try a minimal /responses probe only when status != 401/403
            if exc.status_code in (404, 405):
                try:
                    await self._request_with_retry(
                        "POST",
                        "/responses",
                        api_key=api_key,
                        json_body={
                            "model": target_model,
                            "input": [{"role": "user", "content": "ping"}],
                            "max_output_tokens": 16,
                        },
                    )
                    elapsed_ms = int((time.perf_counter() - start) * 1000)
                    return ConnectionTestResult(
                        ok=True,
                        provider=self.provider_name,
                        model=target_model,
                        latency_ms=elapsed_ms,
                        message="Connected to xAI Grok API via /v1/responses.",
                    )
                except AIProviderError as inner_exc:
                    elapsed_ms = int((time.perf_counter() - start) * 1000)
                    return ConnectionTestResult(
                        ok=False,
                        provider=self.provider_name,
                        model=target_model,
                        latency_ms=elapsed_ms,
                        message=inner_exc.message,
                    )

            elapsed_ms = int((time.perf_counter() - start) * 1000)
            return ConnectionTestResult(
                ok=False,
                provider=self.provider_name,
                model=target_model,
                latency_ms=elapsed_ms,
                message=exc.message,
            )

    async def upload_file(
        self,
        file_path: Path,
        *,
        filename: str,
        expires_after_seconds: int | None = None,
    ) -> RemoteFileInfo:
        """Upload a local file to POST /v1/files with expires_after placed BEFORE file."""
        path = Path(file_path)
        if not path.is_file():
            raise AIValidationError(f"Local file not found for upload: {path.name}")

        byte_size = path.stat().st_size
        if byte_size <= 0:
            raise AIValidationError(f"Cannot upload empty file: {filename}")
        if byte_size > self.settings.max_file_upload_bytes:
            limit_mb = self.settings.max_file_upload_bytes // (1024 * 1024)
            raise AIPayloadTooLargeError(
                f"File '{filename}' ({byte_size} bytes) exceeds conservative {limit_mb} MB Files API limit."
            )

        if expires_after_seconds is not None and expires_after_seconds <= 0:
            raise AIValidationError("expires_after_seconds must be a positive integer.")

        api_key = self._resolve_api_key()
        file_bytes = path.read_bytes()
        mime_type, _ = mimetypes.guess_type(filename)
        content_type = mime_type or "application/octet-stream"

        # CRITICAL xAI multipart ordering rule: `expires_after` MUST precede `file`.
        multipart_fields: list[tuple[str, Any]] = []
        if expires_after_seconds is not None:
            multipart_fields.append(
                (
                    "expires_after",
                    (
                        None,
                        json.dumps(
                            {"anchor": "created_at", "seconds": int(expires_after_seconds)}
                        ),
                    ),
                )
            )
        multipart_fields.append(("purpose", (None, "assistants")))
        multipart_fields.append(("file", (filename, file_bytes, content_type)))

        response = await self._request_with_retry(
            "POST",
            "/files",
            api_key=api_key,
            files=multipart_fields,
        )
        data = response.json() if response.content else {}
        remote_file_id = str(data.get("id") or "")
        if not remote_file_id:
            raise AIProviderError("xAI /v1/files response did not return a file id.")

        expires_at: datetime | None = None
        raw_expires = data.get("expires_at")
        if isinstance(raw_expires, (int, float)):
            expires_at = datetime.fromtimestamp(float(raw_expires), tz=timezone.utc)
        elif isinstance(raw_expires, str) and raw_expires.strip():
            try:
                expires_at = datetime.fromisoformat(raw_expires.replace("Z", "+00:00"))
            except ValueError:
                expires_at = None
        elif expires_after_seconds is not None:
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=int(expires_after_seconds))

        return RemoteFileInfo(
            remote_file_id=remote_file_id,
            filename=str(data.get("filename") or filename),
            byte_size=int(data.get("bytes") or byte_size),
            purpose=str(data.get("purpose") or "assistants"),
            expires_at=expires_at,
            status="ACTIVE",
            raw_metadata=data if isinstance(data, dict) else {},
        )

    async def delete_file(self, remote_file_id: str) -> bool:
        """Delete an uploaded file from xAI via DELETE /v1/files/{file_id}."""
        cleaned_id = str(remote_file_id or "").strip()
        if not cleaned_id:
            raise AIValidationError("remote_file_id must be non-empty.")

        api_key = self._resolve_api_key()
        try:
            resp = await self._request_with_retry("DELETE", f"/files/{cleaned_id}", api_key=api_key)
        except AIProviderError as exc:
            if exc.status_code == 404:
                return False
            raise

        if resp.status_code == 204 or not resp.content:
            return True
        try:
            payload = resp.json()
            if isinstance(payload, dict) and "deleted" in payload:
                return bool(payload["deleted"])
        except Exception:
            pass
        return True

    async def generate_response(
        self,
        *,
        messages: list[dict[str, Any]],
        model: str | None = None,
        file_ids: list[str] | None = None,
        json_schema: dict[str, Any] | None = None,
        schema_name: str | None = None,
        prompt_cache_key: str | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
    ) -> AIResponse:
        """Execute POST /v1/responses with optional attachment_search file_ids and Structured Outputs."""
        if not messages:
            raise AIValidationError("messages must contain at least one message.")

        api_key = self._resolve_api_key()
        target_model = (model or self.settings.default_model).strip() or self.settings.default_model
        normalized_input = _normalize_input_messages(messages, file_ids=file_ids)

        body: dict[str, Any] = {
            "model": target_model,
            "input": normalized_input,
        }
        if json_schema is not None:
            body["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": (schema_name or "structured_response").strip() or "structured_response",
                    "schema": json_schema,
                    "strict": True,
                }
            }
        if prompt_cache_key:
            body["prompt_cache_key"] = str(prompt_cache_key)
        if temperature is not None:
            body["temperature"] = float(temperature)
        if max_output_tokens is not None:
            body["max_output_tokens"] = int(max_output_tokens)

        start = time.perf_counter()
        response = await self._request_with_retry(
            "POST",
            "/responses",
            api_key=api_key,
            json_body=body,
        )
        latency_ms = (time.perf_counter() - start) * 1000.0
        payload = response.json() if response.content else {}
        if not isinstance(payload, dict):
            raise AIValidationError("Unexpected non-object JSON payload from xAI /v1/responses.")

        raw_text, finish_reason = _extract_response_text(payload)
        parsed_json: dict[str, Any] | list[Any] | None = None
        if json_schema is not None and raw_text.strip():
            cleaned = _strip_json_fences(raw_text)
            try:
                loaded = json.loads(cleaned)
                if isinstance(loaded, (dict, list)):
                    parsed_json = loaded
            except json.JSONDecodeError as exc:
                raise AIValidationError(
                    f"Grok structured output was not valid JSON: {exc.msg}"
                ) from exc

        resolved_model = str(payload.get("model") or target_model)
        usage = _parse_usage_metrics(payload, model=resolved_model, latency_ms=latency_ms)

        return AIResponse(
            response_id=str(payload["id"]) if payload.get("id") else None,
            provider=self.provider_name,
            model=resolved_model,
            text=raw_text,
            parsed_json=parsed_json,
            usage=usage,
            finish_reason=finish_reason,
            raw_response=payload,
        )

    async def extract_text_from_image(
        self,
        image_bytes: bytes,
        *,
        page_number: int,
        model: str | None = None,
    ) -> tuple[str, float, AIUsageMetrics]:
        """Extract OCR text and confidence [0..1] from a rendered page image via Grok Vision."""
        if not image_bytes:
            raise AIValidationError(f"Empty image bytes for page {page_number}.")
        if len(image_bytes) > self.settings.max_image_upload_bytes:
            raise AIPayloadTooLargeError(
                f"Page {page_number} image ({len(image_bytes)} bytes) exceeds 25 MiB Vision limit."
            )

        mime = _detect_image_mime(image_bytes)
        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_uri = f"data:{mime};base64,{b64}"

        ocr_schema: dict[str, Any] = {
            "type": "object",
            "additionalProperties": False,
            "required": ["text", "confidence"],
            "properties": {
                "text": {"type": "string"},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            },
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "You are a precise document OCR engine. Transcribe ALL visible text, headings, "
                    "tables, numbers, and footnotes verbatim from the page image in reading order. "
                    "Do not summarize, invent, or omit text. Preserve table rows using pipe delimiters."
                ),
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": f"Transcribe page {page_number} verbatim and estimate OCR confidence (0.0 to 1.0).",
                    },
                    {
                        "type": "input_image",
                        "image_url": data_uri,
                        "detail": "high",
                    },
                ],
            },
        ]
        target_model = (model or self.settings.vision_model).strip() or self.settings.vision_model
        ai_resp = await self.generate_response(
            messages=messages,
            model=target_model,
            json_schema=ocr_schema,
            schema_name="vision_ocr_page",
            temperature=0.0,
        )

        if isinstance(ai_resp.parsed_json, dict):
            text = str(ai_resp.parsed_json.get("text") or "").strip()
            raw_conf = ai_resp.parsed_json.get("confidence", 0.0)
            try:
                confidence = max(0.0, min(1.0, float(raw_conf)))
            except (TypeError, ValueError):
                confidence = 0.85 if text else 0.0
            if not text:
                confidence = 0.0
            return text, confidence, ai_resp.usage

        fallback_text = ai_resp.text.strip()
        fallback_conf = 0.85 if fallback_text else 0.0
        return fallback_text, fallback_conf, ai_resp.usage
