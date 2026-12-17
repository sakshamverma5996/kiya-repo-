"""Provider-agnostic AI exception hierarchy with safe error metadata."""

from __future__ import annotations

from typing import Any


class AIProviderError(Exception):
    """Base exception raised by AI provider adapters and intelligence workflows."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str = "AI_PROVIDER_ERROR",
        provider: str = "grok",
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        self.provider = provider
        self.retryable = retryable
        self.details = details or {}


class AIAuthenticationError(AIProviderError):
    """Raised when the provider API key is missing, invalid, or unauthorized (401/403)."""

    def __init__(
        self,
        message: str = "AI provider authentication failed.",
        *,
        status_code: int | None = 401,
        provider: str = "grok",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            error_code="AI_AUTHENTICATION_ERROR",
            provider=provider,
            retryable=False,
            details=details,
        )


class AIRateLimitError(AIProviderError):
    """Raised when the upstream provider returns HTTP 429 rate limit exceeded."""

    def __init__(
        self,
        message: str = "AI provider rate limit exceeded.",
        *,
        retry_after_seconds: float | None = None,
        status_code: int | None = 429,
        provider: str = "grok",
        details: dict[str, Any] | None = None,
    ) -> None:
        merged_details = dict(details or {})
        if retry_after_seconds is not None:
            merged_details["retry_after_seconds"] = retry_after_seconds
        super().__init__(
            message,
            status_code=status_code,
            error_code="AI_RATE_LIMIT_ERROR",
            provider=provider,
            retryable=True,
            details=merged_details,
        )
        self.retry_after_seconds = retry_after_seconds


class AITimeoutError(AIProviderError):
    """Raised when a request to the upstream AI provider times out."""

    def __init__(
        self,
        message: str = "AI provider request timed out.",
        *,
        status_code: int | None = 504,
        provider: str = "grok",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            error_code="AI_TIMEOUT_ERROR",
            provider=provider,
            retryable=True,
            details=details,
        )


class AIValidationError(AIProviderError):
    """Raised on invalid input, missing consent, HTTP 400/422, or malformed output."""

    def __init__(
        self,
        message: str = "Invalid AI provider request or response payload.",
        *,
        status_code: int | None = 400,
        provider: str = "grok",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            error_code="AI_VALIDATION_ERROR",
            provider=provider,
            retryable=False,
            details=details,
        )


class AIPayloadTooLargeError(AIProviderError):
    """Raised when an uploaded file or request exceeds provider size limits."""

    def __init__(
        self,
        message: str = "Payload exceeds maximum allowed size for AI provider.",
        *,
        status_code: int | None = 413,
        provider: str = "grok",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            error_code="AI_PAYLOAD_TOO_LARGE",
            provider=provider,
            retryable=False,
            details=details,
        )
