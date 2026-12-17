"""Grok provider configuration, model catalog, pricing estimator, and CredentialStore."""

from __future__ import annotations

import logging
import os
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.ai_providers.exceptions import AIProviderError, AIValidationError

logger = logging.getLogger(__name__)

DEFAULT_XAI_BASE_URL = "https://api.x.ai/v1"
DEFAULT_GROK_MODEL = "grok-4.7"
DEFAULT_MAX_FILE_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB conservative Files API limit
DEFAULT_MAX_IMAGE_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MiB Vision image limit

KEYRING_SERVICE_NAME = "DocumentIntelligence"
KEYRING_USERNAME = "xai_api_key"
ENV_XAI_API_KEY = "XAI_API_KEY"


class GrokModelInfo(BaseModel):
    """Metadata, context limits, and baseline token pricing for a Grok model."""

    model_config = ConfigDict(frozen=True)

    model_id: str
    display_name: str
    context_window_tokens: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    input_cost_per_million_usd: float = Field(ge=0.0)
    cached_input_cost_per_million_usd: float = Field(ge=0.0)
    output_cost_per_million_usd: float = Field(ge=0.0)
    long_context_threshold_tokens: int | None = Field(default=None, gt=0)
    long_context_input_cost_per_million_usd: float | None = Field(default=None, ge=0.0)
    long_context_cached_input_cost_per_million_usd: float | None = Field(default=None, ge=0.0)
    long_context_output_cost_per_million_usd: float | None = Field(default=None, ge=0.0)
    supports_vision: bool = True
    supports_files_api: bool = True
    supports_structured_outputs: bool = True
    notes: str = ""


GROK_MODEL_CATALOG: dict[str, GrokModelInfo] = {
    "grok-4.7": GrokModelInfo(
        model_id="grok-4.7",
        display_name="Grok 4.7 (Frontier)",
        context_window_tokens=500_000,
        max_output_tokens=65_536,
        input_cost_per_million_usd=2.00,
        cached_input_cost_per_million_usd=0.50,
        output_cost_per_million_usd=6.00,
        long_context_threshold_tokens=200_000,
        long_context_input_cost_per_million_usd=4.00,
        long_context_cached_input_cost_per_million_usd=1.00,
        long_context_output_cost_per_million_usd=12.00,
        supports_vision=True,
        supports_files_api=True,
        supports_structured_outputs=True,
        notes="Primary 500k-context frontier model with attachment_search, Vision, and Structured Outputs.",
    ),
    "grok-4.6": GrokModelInfo(
        model_id="grok-4.6",
        display_name="Grok 4.6",
        context_window_tokens=500_000,
        max_output_tokens=65_536,
        input_cost_per_million_usd=2.00,
        cached_input_cost_per_million_usd=0.50,
        output_cost_per_million_usd=6.00,
        long_context_threshold_tokens=200_000,
        long_context_input_cost_per_million_usd=4.00,
        long_context_cached_input_cost_per_million_usd=1.00,
        long_context_output_cost_per_million_usd=12.00,
        supports_vision=True,
        supports_files_api=True,
        supports_structured_outputs=True,
        notes="Previous 500k-context generation model.",
    ),
    "grok-4.5": GrokModelInfo(
        model_id="grok-4.5",
        display_name="Grok 4.5",
        context_window_tokens=500_000,
        max_output_tokens=32_768,
        input_cost_per_million_usd=2.00,
        cached_input_cost_per_million_usd=0.50,
        output_cost_per_million_usd=6.00,
        long_context_threshold_tokens=200_000,
        long_context_input_cost_per_million_usd=4.00,
        long_context_cached_input_cost_per_million_usd=1.00,
        long_context_output_cost_per_million_usd=12.00,
        supports_vision=True,
        supports_files_api=True,
        supports_structured_outputs=True,
        notes="Earlier 500k-context generation model.",
    ),
}


def get_model_info(model_id: str | None) -> GrokModelInfo:
    """Return catalog metadata for a Grok model ID, or a safe fallback for custom variants."""
    normalized = (model_id or DEFAULT_GROK_MODEL).strip() or DEFAULT_GROK_MODEL
    if normalized in GROK_MODEL_CATALOG:
        return GROK_MODEL_CATALOG[normalized]
    return GrokModelInfo(
        model_id=normalized,
        display_name=normalized,
        context_window_tokens=500_000,
        max_output_tokens=32_768,
        input_cost_per_million_usd=2.00,
        cached_input_cost_per_million_usd=0.50,
        output_cost_per_million_usd=6.00,
        long_context_threshold_tokens=200_000,
        long_context_input_cost_per_million_usd=4.00,
        long_context_cached_input_cost_per_million_usd=1.00,
        long_context_output_cost_per_million_usd=12.00,
        notes="Custom or uncatalogued Grok model variant using grok-4.7 baseline defaults.",
    )


def list_available_models() -> list[GrokModelInfo]:
    """Return ordered list of catalogued Grok models."""
    return list(GROK_MODEL_CATALOG.values())


def estimate_cost_usd(
    model_id: str | None,
    *,
    input_tokens: int = 0,
    cached_tokens: int = 0,
    output_tokens: int = 0,
    reasoning_tokens: int = 0,
) -> float:
    """Estimate request cost in USD from token counts and model pricing tier."""
    del reasoning_tokens  # Included in output_tokens billing in Responses API
    info = get_model_info(model_id)

    safe_input = max(0, int(input_tokens))
    safe_cached = min(safe_input, max(0, int(cached_tokens)))
    uncached_input = max(0, safe_input - safe_cached)
    safe_output = max(0, int(output_tokens))

    use_long_tier = (
        info.long_context_threshold_tokens is not None
        and safe_input >= info.long_context_threshold_tokens
    )
    in_rate = (
        info.long_context_input_cost_per_million_usd
        if use_long_tier and info.long_context_input_cost_per_million_usd is not None
        else info.input_cost_per_million_usd
    )
    cached_rate = (
        info.long_context_cached_input_cost_per_million_usd
        if use_long_tier and info.long_context_cached_input_cost_per_million_usd is not None
        else info.cached_input_cost_per_million_usd
    )
    out_rate = (
        info.long_context_output_cost_per_million_usd
        if use_long_tier and info.long_context_output_cost_per_million_usd is not None
        else info.output_cost_per_million_usd
    )

    cost = (
        (uncached_input * in_rate)
        + (safe_cached * cached_rate)
        + (safe_output * out_rate)
    ) / 1_000_000.0
    return round(cost, 8)


class ProviderSettings(BaseModel):
    """Runtime settings for xAI Grok HTTP communication and local limits."""

    base_url: str = Field(
        default_factory=lambda: os.getenv("XAI_BASE_URL", DEFAULT_XAI_BASE_URL).rstrip("/")
    )
    default_model: str = Field(
        default_factory=lambda: os.getenv("XAI_DEFAULT_MODEL", DEFAULT_GROK_MODEL).strip()
        or DEFAULT_GROK_MODEL
    )
    vision_model: str = Field(
        default_factory=lambda: os.getenv("XAI_VISION_MODEL", DEFAULT_GROK_MODEL).strip()
        or DEFAULT_GROK_MODEL
    )
    request_timeout_seconds: float = Field(default=120.0, gt=0.0)
    connect_timeout_seconds: float = Field(default=15.0, gt=0.0)
    max_retries: int = Field(default=3, ge=0, le=10)
    retry_base_seconds: float = Field(default=1.0, gt=0.0)
    retry_max_seconds: float = Field(default=30.0, gt=0.0)
    max_file_upload_bytes: int = Field(default=DEFAULT_MAX_FILE_UPLOAD_BYTES, gt=0)
    max_image_upload_bytes: int = Field(default=DEFAULT_MAX_IMAGE_UPLOAD_BYTES, gt=0)
    default_file_ttl_seconds: int = Field(default=86_400, gt=0)


def mask_api_key(api_key: str | None) -> tuple[bool, str | None]:
    """Return (configured, last4) without ever exposing raw key material."""
    if not api_key:
        return False, None
    cleaned = api_key.strip()
    if not cleaned:
        return False, None
    last4 = cleaned[-4:] if len(cleaned) >= 4 else "*" * len(cleaned)
    return True, last4


class CredentialStore:
    """Secure secret manager backed by Windows Credential Manager (`keyring`) with env fallback.

    Supports an isolated in-memory override for tests so unit tests never touch
    the host operating system's credential vault unless explicitly requested.
    """

    def __init__(
        self,
        *,
        service_name: str = KEYRING_SERVICE_NAME,
        username: str = KEYRING_USERNAME,
        env_var: str = ENV_XAI_API_KEY,
        use_keyring: bool = True,
        initial_override: str | None = None,
    ) -> None:
        self.service_name = service_name
        self.username = username
        self.env_var = env_var
        self.use_keyring = use_keyring
        self._memory_override: str | None = (
            initial_override.strip() if initial_override and initial_override.strip() else None
        )

    def __repr__(self) -> str:
        configured, last4, backend = self.get_masked_key_info()
        return (
            f"CredentialStore(service={self.service_name!r}, "
            f"configured={configured}, last4={last4!r}, backend={backend!r})"
        )

    def set_test_override(self, api_key: str | None) -> None:
        """Set or clear an in-memory API key override (for automated tests)."""
        if api_key is None or not api_key.strip():
            self._memory_override = None
        else:
            self._memory_override = api_key.strip()

    def _load_keyring_module(self) -> Any | None:
        if not self.use_keyring:
            return None
        try:
            import keyring

            return keyring
        except Exception as exc:
            logger.debug("Keyring module unavailable: %s", type(exc).__name__)
            return None

    def _describe_keyring_backend(self, keyring_mod: Any | None) -> str:
        if keyring_mod is None:
            return "unavailable"
        try:
            backend = keyring_mod.get_keyring()
            backend_name = type(backend).__name__
            if "WinVault" in backend_name:
                return "windows_credential_manager"
            if "Fail" in backend_name or "Null" in backend_name:
                return "unavailable"
            return f"keyring:{backend_name}"
        except Exception:
            return "keyring"

    def _read_from_keyring(self) -> tuple[str | None, str]:
        keyring_mod = self._load_keyring_module()
        backend_label = self._describe_keyring_backend(keyring_mod)
        if keyring_mod is None or backend_label == "unavailable":
            return None, backend_label
        try:
            secret = keyring_mod.get_password(self.service_name, self.username)
            if isinstance(secret, str) and secret.strip():
                return secret.strip(), backend_label
        except Exception as exc:
            logger.warning(
                "Unable to read credential from keyring (%s); falling back to env.",
                type(exc).__name__,
            )
            return None, "unavailable"
        return None, backend_label

    def get_api_key(self) -> str | None:
        """Resolve API key from memory override -> keyring -> environment variable."""
        if self._memory_override:
            return self._memory_override

        keyring_secret, _ = self._read_from_keyring()
        if keyring_secret:
            return keyring_secret

        env_secret = os.getenv(self.env_var, "").strip()
        return env_secret or None

    def get_masked_key_info(self) -> tuple[bool, str | None, str]:
        """Return `(configured, last4, backend_name)` without ever returning the raw secret."""
        if self._memory_override:
            configured, last4 = mask_api_key(self._memory_override)
            return configured, last4, "memory_override"

        keyring_secret, backend_label = self._read_from_keyring()
        if keyring_secret:
            configured, last4 = mask_api_key(keyring_secret)
            return configured, last4, backend_label

        env_secret = os.getenv(self.env_var, "").strip()
        if env_secret:
            configured, last4 = mask_api_key(env_secret)
            return configured, last4, "env"

        return False, None, backend_label if backend_label != "unavailable" else "none"

    def save_api_key(self, api_key: str, *, allow_memory_fallback: bool = False) -> str:
        """Persist API key into Windows Credential Manager (`keyring`)."""
        if not isinstance(api_key, str) or not api_key.strip():
            raise AIValidationError("API key must be a non-empty string.")
        cleaned = api_key.strip()
        if len(cleaned) < 8:
            raise AIValidationError("API key appears too short to be valid.")

        if not self.use_keyring:
            self._memory_override = cleaned
            return "memory_override"

        keyring_mod = self._load_keyring_module()
        backend_label = self._describe_keyring_backend(keyring_mod)
        if keyring_mod is None or backend_label == "unavailable":
            if allow_memory_fallback:
                self._memory_override = cleaned
                return "memory_override"
            raise AIProviderError(
                "System keyring is not accessible; set XAI_API_KEY in the environment instead.",
                error_code="KEYRING_UNAVAILABLE",
            )

        try:
            keyring_mod.set_password(self.service_name, self.username, cleaned)
            self._memory_override = None
            return backend_label
        except Exception as exc:
            if allow_memory_fallback:
                self._memory_override = cleaned
                return "memory_override"
            raise AIProviderError(
                f"Failed to store API key in system keyring ({type(exc).__name__}).",
                error_code="KEYRING_WRITE_FAILED",
            ) from exc

    def clear_api_key(self) -> bool:
        """Remove stored API key from memory override and system keyring."""
        cleared = self._memory_override is not None
        self._memory_override = None

        keyring_mod = self._load_keyring_module()
        if keyring_mod is None:
            return cleared

        try:
            existing = keyring_mod.get_password(self.service_name, self.username)
            if existing is not None:
                keyring_mod.delete_password(self.service_name, self.username)
                cleared = True
        except Exception as exc:
            logger.debug("Ignoring keyring delete error: %s", type(exc).__name__)
        return cleared
