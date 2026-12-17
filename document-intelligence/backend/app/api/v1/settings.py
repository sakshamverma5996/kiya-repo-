"""Desktop settings, Windows Credential Manager API key status, and Grok connectivity test."""

from __future__ import annotations

import inspect
import logging
import os
from pathlib import Path
import time
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_app_settings, get_db_session
from app.core.config import Settings
from app.core.errors import BadRequestError
from app.models.entities import AIUsageLog, AppSetting
from app.schemas.settings import (
    SettingsResponse,
    TestGrokRequest,
    TestGrokResponse,
    UpdateSettingsRequest,
    UsageTotalsDTO,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/settings", tags=["settings"])

_DEFAULT_AVAILABLE_MODELS = [
    "grok-4.7",
    "grok-4.1-fast-reasoning",
    "grok-4.1-fast-non-reasoning",
    "grok-4",
    "grok-3",
]
_KEYRING_SERVICE = "DocumentIntelligence"
_KEYRING_USERNAME = "xai_api_key"


async def _maybe_await(val: Any) -> Any:
    if inspect.isawaitable(val):
        return await val
    return val


def _get_provider_config_module() -> Any | None:
    try:
        from app.ai_providers import provider_config

        return provider_config
    except ImportError:
        return None


def _read_masked_key_info() -> tuple[bool, str | None, str, list[str], str | None]:
    pc = _get_provider_config_module()
    if pc is not None:
        models = list(_DEFAULT_AVAILABLE_MODELS)
        if hasattr(pc, "list_available_models"):
            try:
                catalog_models = [
                    str(getattr(m, "model_id", m))
                    for m in pc.list_available_models()
                ]
                if catalog_models:
                    models = catalog_models
            except Exception:
                pass
        default_model = getattr(pc, "DEFAULT_GROK_MODEL", None)

        if hasattr(pc, "CredentialStore"):
            try:
                store = pc.CredentialStore()
                configured, last4, backend = store.get_masked_key_info()
                return bool(configured), last4, str(backend), models, default_model
            except Exception as exc:
                logger.warning("CredentialStore.get_masked_key_info failed: %s", type(exc).__name__)

        if hasattr(pc, "get_masked_key_info"):
            try:
                info = pc.get_masked_key_info()
                if isinstance(info, dict):
                    return (
                        bool(info.get("configured", False)),
                        info.get("last4"),
                        str(info.get("backend") or info.get("credential_backend") or "keyring"),
                        list(info.get("available_models") or models),
                        info.get("default_model") or default_model,
                    )
            except Exception as exc:
                logger.warning("provider_config.get_masked_key_info failed: %s", type(exc).__name__)

    # Clean fallback via keyring / env var
    env_key = os.getenv("XAI_API_KEY", "").strip()
    if env_key:
        return True, env_key[-4:] if len(env_key) >= 4 else "****", "env", _DEFAULT_AVAILABLE_MODELS, None

    try:
        import keyring

        stored = keyring.get_password(_KEYRING_SERVICE, _KEYRING_USERNAME)
        if stored and stored.strip():
            cleaned = stored.strip()
            return (
                True,
                cleaned[-4:] if len(cleaned) >= 4 else "****",
                "windows_credential_manager",
                _DEFAULT_AVAILABLE_MODELS,
                None,
            )
    except Exception:
        pass
    return False, None, "none", _DEFAULT_AVAILABLE_MODELS, None


def _save_api_key(api_key: str) -> None:
    pc = _get_provider_config_module()
    if pc is not None and hasattr(pc, "CredentialStore"):
        try:
            pc.CredentialStore().save_api_key(api_key)
            return
        except Exception as exc:
            raise BadRequestError(str(exc)) from exc
    if pc is not None and hasattr(pc, "save_api_key"):
        pc.save_api_key(api_key)
        return
    import keyring

    keyring.set_password(_KEYRING_SERVICE, _KEYRING_USERNAME, api_key)


def _clear_api_key() -> None:
    pc = _get_provider_config_module()
    if pc is not None and hasattr(pc, "CredentialStore"):
        pc.CredentialStore().clear_api_key()
        return
    if pc is not None and hasattr(pc, "clear_api_key"):
        pc.clear_api_key()
        return
    try:
        import keyring

        keyring.delete_password(_KEYRING_SERVICE, _KEYRING_USERNAME)
    except Exception:
        pass


async def _load_app_settings_map(db: AsyncSession) -> dict[str, Any]:
    rows = list((await db.execute(select(AppSetting))).scalars().all())
    return {row.key: row.value for row in rows}


async def _upsert_app_setting(db: AsyncSession, key: str, value: Any) -> None:
    existing = await db.get(AppSetting, key)
    if existing is None:
        db.add(AppSetting(key=key, value=value))
    else:
        existing.value = value


async def _load_usage_totals(db: AsyncSession) -> UsageTotalsDTO:
    row = (
        await db.execute(
            select(
                func.count(AIUsageLog.id),
                func.coalesce(func.sum(AIUsageLog.input_tokens), 0),
                func.coalesce(func.sum(AIUsageLog.cached_tokens), 0),
                func.coalesce(func.sum(AIUsageLog.output_tokens), 0),
                func.coalesce(func.sum(AIUsageLog.reasoning_tokens), 0),
                func.coalesce(func.sum(AIUsageLog.total_tokens), 0),
                func.coalesce(func.sum(AIUsageLog.estimated_cost_usd), 0.0),
            )
        )
    ).one()
    return UsageTotalsDTO(
        total_requests=int(row[0] or 0),
        total_input_tokens=int(row[1] or 0),
        total_cached_tokens=int(row[2] or 0),
        total_output_tokens=int(row[3] or 0),
        total_reasoning_tokens=int(row[4] or 0),
        total_tokens=int(row[5] or 0),
        total_estimated_cost_usd=round(float(row[6] or 0.0), 6),
    )


async def _build_settings_response(
    db: AsyncSession,
    settings: Settings,
) -> SettingsResponse:
    configured, last4, backend, available_models, default_model = _read_masked_key_info()
    stored = await _load_app_settings_map(db)
    usage_summary = await _load_usage_totals(db)

    selected_model = str(
        stored.get("selected_model")
        or default_model
        or settings.XAI_DEFAULT_MODEL
    )
    if selected_model and selected_model not in available_models:
        available_models = [selected_model, *available_models]

    storage_path = str(stored.get("storage_path") or settings.LOCAL_STORAGE_PATH)
    require_consent = bool(
        stored["require_transmission_consent"]
        if "require_transmission_consent" in stored
        else True
    )
    auto_delete = bool(
        stored["auto_delete_remote_files"]
        if "auto_delete_remote_files" in stored
        else False
    )

    return SettingsResponse(
        api_key_configured=configured,
        api_key_last4=last4,
        credential_backend=backend,
        selected_model=selected_model,
        available_models=available_models,
        storage_path=storage_path,
        database_path=settings.effective_database_path,
        execution_mode=settings.EXECUTION_MODE,
        require_transmission_consent=require_consent,
        auto_delete_remote_files=auto_delete,
        usage_summary=usage_summary,
    )


@router.get(
    "",
    response_model=SettingsResponse,
    status_code=200,
    summary="Retrieve desktop preferences, masked credential status, and AI usage totals",
)
async def get_desktop_settings(
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> SettingsResponse:
    """Return local settings and masked credential status (never exposes raw API keys)."""
    return await _build_settings_response(db, settings)


@router.put(
    "",
    response_model=SettingsResponse,
    status_code=200,
    summary="Update desktop preferences and optionally store/clear xAI API key",
)
async def update_desktop_settings(
    payload: UpdateSettingsRequest,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> SettingsResponse:
    """Persist non-secret settings to SQLite and API key to Windows Credential Manager."""
    if payload.clear_api_key:
        _clear_api_key()
    elif payload.api_key is not None and payload.api_key.strip():
        _save_api_key(payload.api_key.strip())

    if payload.selected_model is not None:
        await _upsert_app_setting(db, "selected_model", payload.selected_model.strip())

    if payload.storage_path is not None:
        cleaned_path = payload.storage_path.strip()
        try:
            Path(cleaned_path).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BadRequestError(
                f"Invalid or unwritable storage_path: {exc}"
            ) from exc
        await _upsert_app_setting(db, "storage_path", cleaned_path)

    if payload.require_transmission_consent is not None:
        await _upsert_app_setting(
            db, "require_transmission_consent", payload.require_transmission_consent
        )

    if payload.auto_delete_remote_files is not None:
        await _upsert_app_setting(
            db, "auto_delete_remote_files", payload.auto_delete_remote_files
        )

    await db.commit()
    return await _build_settings_response(db, settings)


def _sanitize_error_message(message: str, candidate_secret: str | None) -> str:
    if candidate_secret and candidate_secret.strip() and candidate_secret.strip() in message:
        return message.replace(candidate_secret.strip(), "***")
    return message


@router.post(
    "/test-grok",
    response_model=TestGrokResponse,
    status_code=200,
    summary="Test xAI Grok API connectivity",
)
async def test_grok_connection(
    payload: TestGrokRequest,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> TestGrokResponse:
    """Verify xAI Grok API credentials and model reachability without echoing secrets."""
    stored = await _load_app_settings_map(db)
    model = (
        payload.model.strip()
        if payload.model and payload.model.strip()
        else str(stored.get("selected_model") or settings.XAI_DEFAULT_MODEL)
    )
    override_key = payload.api_key.strip() if payload.api_key and payload.api_key.strip() else None

    started = time.perf_counter()
    try:
        from app.ai_providers.grok_provider import GrokProvider
    except ImportError as exc:
        return TestGrokResponse(
            ok=False,
            model=model,
            latency_ms=0,
            message=f"GrokProvider module unavailable: {exc}",
        )

    try:
        init_sig = inspect.signature(GrokProvider)
        init_kwargs: dict[str, Any] = {}
        if override_key is not None and "api_key" in init_sig.parameters:
            init_kwargs["api_key"] = override_key
        pc = _get_provider_config_module()
        if pc is not None and hasattr(pc, "ProviderSettings") and "settings" in init_sig.parameters:
            init_kwargs["settings"] = pc.ProviderSettings(
                base_url=settings.XAI_BASE_URL,
                default_model=model,
                request_timeout_seconds=settings.XAI_REQUEST_TIMEOUT_SECONDS,
                max_retries=settings.XAI_MAX_RETRIES,
            )
        elif "model" in init_sig.parameters:
            init_kwargs["model"] = model
        provider = GrokProvider(**init_kwargs)

        test_fn = provider.test_connection
        test_sig = inspect.signature(test_fn)
        call_kwargs: dict[str, Any] = {}
        if "model" in test_sig.parameters:
            call_kwargs["model"] = model
        if override_key is not None and "api_key" in test_sig.parameters:
            call_kwargs["api_key"] = override_key

        result = await _maybe_await(test_fn(**call_kwargs))
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        if isinstance(result, dict):
            ok = bool(result.get("ok", False))
            res_model = str(result.get("model") or model)
            latency_ms = int(result.get("latency_ms") or elapsed_ms)
            message = str(result.get("message") or ("Connected" if ok else "Connection failed"))
            usage = result.get("usage") or {}
        else:
            ok = bool(getattr(result, "ok", False))
            res_model = str(getattr(result, "model", None) or model)
            latency_ms = int(getattr(result, "latency_ms", None) or elapsed_ms)
            message = str(
                getattr(result, "message", None)
                or ("Connected" if ok else "Connection failed")
            )
            usage = getattr(result, "usage", None) or {}

        usage_dict = usage if isinstance(usage, dict) else getattr(usage, "__dict__", {})
        db.add(
            AIUsageLog(
                provider="grok",
                model=res_model,
                operation="TEST_CONNECTION",
                input_tokens=int(usage_dict.get("input_tokens", 0) or 0),
                cached_tokens=int(usage_dict.get("cached_tokens", 0) or 0),
                output_tokens=int(usage_dict.get("output_tokens", 0) or 0),
                reasoning_tokens=int(usage_dict.get("reasoning_tokens", 0) or 0),
                total_tokens=int(usage_dict.get("total_tokens", 0) or 0),
                estimated_cost_usd=float(usage_dict.get("estimated_cost_usd", 0.0) or 0.0),
                latency_ms=float(latency_ms),
                status="SUCCESS" if ok else "ERROR",
                error_code=None if ok else "CONNECTION_FAILED",
            )
        )
        await db.commit()

        return TestGrokResponse(
            ok=ok,
            model=res_model,
            latency_ms=max(0, latency_ms),
            message=_sanitize_error_message(message, override_key),
        )
    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        db.add(
            AIUsageLog(
                provider="grok",
                model=model,
                operation="TEST_CONNECTION",
                latency_ms=float(elapsed_ms),
                status="ERROR",
                error_code=type(exc).__name__[:64],
            )
        )
        await db.commit()
        return TestGrokResponse(
            ok=False,
            model=model,
            latency_ms=max(0, elapsed_ms),
            message=_sanitize_error_message(f"{type(exc).__name__}: {exc}", override_key),
        )
