"""Thin re-export package bridging `backend.ai_providers` -> `app.ai_providers`."""

from __future__ import annotations

from pathlib import Path
import sys

_BACKEND_DIR = str(Path(__file__).resolve().parent.parent)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from app.ai_providers import (  # noqa: E402, F401
    GROK_MODEL_CATALOG,
    AIAuthenticationError,
    AIPayloadTooLargeError,
    AIProvider,
    AIProviderError,
    AIRateLimitError,
    AIResponse,
    AITimeoutError,
    AIUsageMetrics,
    AIValidationError,
    ConnectionTestResult,
    CredentialStore,
    GrokModelInfo,
    GrokProvider,
    ProviderSettings,
    RemoteFileInfo,
    estimate_cost_usd,
    get_model_info,
    list_available_models,
    mask_api_key,
)
from app.ai_providers import __all__  # noqa: E402, F401
