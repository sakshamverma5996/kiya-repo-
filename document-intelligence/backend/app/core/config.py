"""Application settings loaded strictly from environment variables."""

from functools import lru_cache
import os
from pathlib import Path
from typing import Literal
from urllib.parse import quote_plus

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for the Document Intelligence API and workers."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    APP_NAME: str = "document-intelligence-api"
    APP_VERSION: str = "0.1.0"
    APP_ENV: str = "development"
    APP_HOST: str = "127.0.0.1"
    APP_PORT: int = 8000
    LOG_LEVEL: str = "INFO"
    INTEGRITY_MODE: str = "demo"
    DEPLOYMENT_BOUNDARY: Literal["trusted_local", "private_network"] = "trusted_local"
    EXECUTION_MODE: Literal["inprocess", "local", "celery"] = "inprocess"
    DESKTOP_MODE: bool = False
    DESKTOP_DATA_DIR: str = ""
    DESKTOP_IPC_TOKEN: str = ""
    CORS_ORIGINS: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "tauri://localhost",
        ]
    )
    CORS_ORIGIN_REGEX: str = (
        r"^(https?://(localhost|127\.0\.0\.1)(:\d+)?|tauri://localhost|https?://tauri\.localhost|file://.*)$"
    )

    # PostgreSQL + pgvector (empty password/URL falls back to local SQLite for unit tests)
    POSTGRES_HOST: str = "postgres"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "doc_intel"
    POSTGRES_USER: str = "doc_intel_user"
    POSTGRES_PASSWORD: str = ""
    DATABASE_URL: str = ""
    DATABASE_URL_SYNC: str = ""
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_ECHO: bool = False

    # Redis & Celery
    REDIS_URL: str = "redis://localhost:6379/0"
    CELERY_BROKER_URL: str = "redis://localhost:6379/0"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/1"
    CELERY_TASK_MAX_RETRIES: int = 3
    CELERY_RETRY_BACKOFF_BASE_SECONDS: int = 5
    CELERY_RETRY_BACKOFF_MAX_SECONDS: int = 120
    CELERY_TASK_SOFT_TIME_LIMIT_SECONDS: int = 600
    CELERY_TASK_TIME_LIMIT_SECONDS: int = 660
    CELERY_WORKER_PREFETCH_MULTIPLIER: int = 1
    CELERY_TASK_ACKS_LATE: bool = True
    CELERY_TASK_REJECT_ON_WORKER_LOST: bool = True

    # Storage (local filesystem or MinIO S3-compatible)
    STORAGE_BACKEND: Literal["local", "minio"] = "local"
    LOCAL_STORAGE_PATH: str = "./storage"
    MINIO_ENDPOINT: str = "minio:9000"
    MINIO_ACCESS_KEY: str = ""
    MINIO_SECRET_KEY: str = ""
    MINIO_BUCKET: str = "document-intelligence"
    MINIO_SECURE: bool = False

    # Primary LLM / AI Provider (via env vars or Windows Credential Manager)
    AI_PROVIDER: str = "grok"
    XAI_BASE_URL: str = "https://api.x.ai/v1"
    XAI_DEFAULT_MODEL: str = "grok-4.7"
    XAI_REQUEST_TIMEOUT_SECONDS: float = 90.0
    XAI_MAX_RETRIES: int = 3
    XAI_MAX_FILE_MB: int = 50
    LLM_PROVIDER: str = "gemini"
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL_FAST: str = "gemini-2.5-flash"
    GEMINI_MODEL_REASONING: str = "gemini-2.5-pro"
    LLM_REQUEST_TIMEOUT_SECONDS: int = 60
    LLM_MAX_RETRIES: int = 3

    # Configurable Embeddings & Reranker
    EMBEDDING_PROVIDER: str = "gemini"
    EMBEDDING_MODEL: str = "text-embedding-004"
    EMBEDDING_DIMENSIONS: int = 768
    RERANKER_PROVIDER: str = "local_cross_encoder"
    RERANKER_MODEL: str = "BAAI/bge-reranker-base"

    # OCR & Ingestion Limits
    OCR_ENGINE: str = "paddleocr"
    OCR_LANGUAGE: str = "en"
    MAX_UPLOAD_FILE_MB: int = 200
    MAX_UPLOAD_BATCH_MB: int = 200
    MAX_UPLOAD_FILES_PER_REQUEST: int = 50
    MAX_WORKSPACE_PAGES: int = 5000
    INGESTION_BATCH_PAGES: int = 25

    # Frontend
    VITE_API_BASE_URL: str = "http://localhost:8000/api/v1"

    @model_validator(mode="after")
    def _apply_desktop_defaults(self) -> "Settings":
        """Resolve local storage path under AppData when running in desktop mode."""
        if self.DESKTOP_MODE and (
            "LOCAL_STORAGE_PATH" not in self.model_fields_set
            or not self.LOCAL_STORAGE_PATH.strip()
        ):
            storage_dir = self.resolve_desktop_data_dir() / "storage"
            storage_dir.mkdir(parents=True, exist_ok=True)
            self.LOCAL_STORAGE_PATH = str(storage_dir)
        return self

    def resolve_desktop_data_dir(self) -> Path:
        """Return the base application data directory for desktop mode."""
        if self.DESKTOP_DATA_DIR.strip():
            return Path(self.DESKTOP_DATA_DIR.strip()).expanduser()
        local_appdata = os.getenv("LOCALAPPDATA", "").strip()
        if local_appdata:
            return Path(local_appdata) / "DocumentIntelligence"
        return Path.home() / "AppData" / "Local" / "DocumentIntelligence"

    def _default_sqlite_path(self) -> Path | None:
        if not self.DESKTOP_MODE:
            return None
        db_dir = self.resolve_desktop_data_dir() / "db"
        db_dir.mkdir(parents=True, exist_ok=True)
        return db_dir / "doc_intel.db"

    @property
    def max_upload_file_bytes(self) -> int:
        return self.MAX_UPLOAD_FILE_MB * 1024 * 1024

    @property
    def max_upload_batch_bytes(self) -> int:
        return self.MAX_UPLOAD_BATCH_MB * 1024 * 1024

    @property
    def effective_database_path(self) -> str:
        """Return a safe display path for the active database (never exposing credentials)."""
        sync_url = self.effective_sync_database_url
        if sync_url.startswith("sqlite:///"):
            return sync_url[len("sqlite:///") :]
        if sync_url.startswith("sqlite://"):
            return sync_url[len("sqlite://") :]
        return f"postgresql://{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    @property
    def effective_async_database_url(self) -> str:
        """Resolve the async SQLAlchemy URL, defaulting cleanly to SQLite for local dev/tests."""
        if self.DATABASE_URL:
            url = self.DATABASE_URL.strip()
            if url.startswith("postgresql://"):
                return url.replace("postgresql://", "postgresql+asyncpg://", 1)
            if url.startswith("postgres://"):
                return url.replace("postgres://", "postgresql+asyncpg://", 1)
            if url.startswith("sqlite://") and not url.startswith("sqlite+aiosqlite://"):
                return url.replace("sqlite://", "sqlite+aiosqlite://", 1)
            return url
        if self.POSTGRES_PASSWORD:
            user = quote_plus(self.POSTGRES_USER)
            pwd = quote_plus(self.POSTGRES_PASSWORD)
            return (
                f"postgresql+asyncpg://{user}:{pwd}@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}"
                f"/{self.POSTGRES_DB}"
            )
        desktop_db = self._default_sqlite_path()
        if desktop_db is not None:
            return f"sqlite+aiosqlite:///{desktop_db.as_posix()}"
        return "sqlite+aiosqlite:///./doc_intel.db"

    @property
    def effective_sync_database_url(self) -> str:
        """Resolve the sync SQLAlchemy URL for Alembic and Celery workers."""
        if self.DATABASE_URL_SYNC:
            url = self.DATABASE_URL_SYNC.strip()
            if url.startswith("postgresql://"):
                return url.replace("postgresql://", "postgresql+psycopg://", 1)
            if url.startswith("postgres://"):
                return url.replace("postgres://", "postgresql+psycopg://", 1)
            return url
        if self.DATABASE_URL:
            url = self.DATABASE_URL.strip()
            if url.startswith("postgresql+asyncpg://"):
                return url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
            if url.startswith("postgresql://"):
                return url.replace("postgresql://", "postgresql+psycopg://", 1)
            if url.startswith("postgres://"):
                return url.replace("postgres://", "postgresql+psycopg://", 1)
            if url.startswith("sqlite+aiosqlite://"):
                return url.replace("sqlite+aiosqlite://", "sqlite://", 1)
            return url
        if self.POSTGRES_PASSWORD:
            user = quote_plus(self.POSTGRES_USER)
            pwd = quote_plus(self.POSTGRES_PASSWORD)
            return (
                f"postgresql+psycopg://{user}:{pwd}@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}"
                f"/{self.POSTGRES_DB}"
            )
        desktop_db = self._default_sqlite_path()
        if desktop_db is not None:
            return f"sqlite:///{desktop_db.as_posix()}"
        return "sqlite:///./doc_intel.db"


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
