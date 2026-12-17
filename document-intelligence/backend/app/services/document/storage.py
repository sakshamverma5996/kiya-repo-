from __future__ import annotations

import os
import posixpath
from abc import ABC, abstractmethod
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import UUID

ALLOWED_STORAGE_EXTENSIONS: frozenset[str] = frozenset(
    {"pdf", "docx", "xlsx", "csv", "txt", "png", "jpg", "jpeg", "tiff"}
)


class StorageError(RuntimeError):
    """Base error for document storage operations."""


class StorageConfigurationError(StorageError):
    """Raised when the configured storage backend is misconfigured or unavailable."""


def _get_setting(settings_obj: Any, name: str, default: Any = None) -> Any:
    if settings_obj is not None:
        for attr in (name.lower(), name.upper()):
            if hasattr(settings_obj, attr):
                val = getattr(settings_obj, attr)
                if val is not None:
                    return val
    env_val = os.getenv(name.upper())
    if env_val is not None:
        return env_val
    return default


def _parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _normalize_storage_key(storage_key: str) -> str:
    if not isinstance(storage_key, str) or not storage_key.strip():
        raise ValueError("storage_key must be a non-empty string")
    if "\x00" in storage_key:
        raise ValueError("storage_key contains null byte")
    if "\\" in storage_key:
        raise ValueError("storage_key must not contain backslashes")
    if storage_key.startswith("/"):
        raise ValueError("storage_key must be relative, not absolute")
    if ":" in storage_key:
        raise ValueError("storage_key must not contain drive letters or colons")

    raw_parts = storage_key.split("/")
    for part in raw_parts:
        if part in ("", ".", ".."):
            raise ValueError(f"Invalid path segment in storage_key: {part!r}")

    normalized = posixpath.normpath(storage_key)
    if normalized.startswith(("/", "..")) or normalized == ".":
        raise ValueError("storage_key escapes storage root")
    return normalized


def build_safe_storage_key(
    workspace_id: str | UUID,
    document_id: str | UUID,
    extension: str,
) -> str:
    """Build a canonical, traversal-safe storage key using UUIDs and allowlisted extension."""
    ws_uuid = str(UUID(str(workspace_id)))
    doc_uuid = str(UUID(str(document_id)))
    ext = extension.strip().lstrip(".").lower()
    if ext not in ALLOWED_STORAGE_EXTENSIONS:
        raise ValueError(f"Unsupported storage extension: {extension!r}")
    return f"workspaces/{ws_uuid}/documents/{doc_uuid}/original.{ext}"


def build_page_image_key(
    workspace_id: str | UUID,
    document_id: str | UUID,
    page_number: int,
) -> str:
    """Build a canonical storage key for a rendered page PNG preview."""
    ws_uuid = str(UUID(str(workspace_id)))
    doc_uuid = str(UUID(str(document_id)))
    if not isinstance(page_number, int) or isinstance(page_number, bool) or page_number < 1:
        raise ValueError(f"page_number must be an integer >= 1, got {page_number!r}")
    return f"workspaces/{ws_uuid}/documents/{doc_uuid}/pages/page_{page_number}.png"


class StorageBackend(ABC):
    """Abstract storage interface for raw documents and rendered page images."""

    @abstractmethod
    def save_bytes(
        self,
        storage_key: str,
        data: bytes,
        content_type: str | None = None,
    ) -> str:
        """Persist bytes under storage_key and return a storage URI."""

    @abstractmethod
    def read_bytes(self, storage_uri: str) -> bytes:
        """Read bytes from a previously returned storage URI."""

    @abstractmethod
    def exists(self, storage_uri: str) -> bool:
        """Return True if the object at storage_uri exists."""

    @abstractmethod
    def delete(self, storage_uri: str) -> None:
        """Delete the object at storage_uri if it exists."""

    @abstractmethod
    def health_check(self) -> tuple[bool, str | None]:
        """Return (is_healthy, error_message_if_unhealthy)."""

    def resolve_local_path(self, storage_uri: str) -> Path | None:
        """Return a validated local filesystem path when backed by local disk, else None."""
        return None

    def delete_document_assets(
        self,
        workspace_id: UUID | str,
        document_id: UUID | str,
    ) -> int:
        """Delete all stored objects for a document and return the count of removed objects."""
        return 0


class LocalStorageBackend(StorageBackend):
    """Filesystem storage backend rooted strictly at base_dir."""

    URI_PREFIX = "local://"

    def __init__(self, base_dir: Path | str) -> None:
        self.base_dir = Path(base_dir).resolve()

    def _resolve_key(self, storage_key: str) -> tuple[str, Path]:
        normalized_key = _normalize_storage_key(storage_key)
        candidate = (self.base_dir / normalized_key).resolve()
        try:
            candidate.relative_to(self.base_dir)
        except ValueError as exc:
            raise ValueError(
                f"Path traversal detected for storage_key {storage_key!r}"
            ) from exc
        if candidate == self.base_dir:
            raise ValueError("storage_key must reference a file inside base_dir")
        return normalized_key, candidate

    def _resolve_uri(self, storage_uri: str) -> Path:
        if not isinstance(storage_uri, str) or not storage_uri.startswith(self.URI_PREFIX):
            raise ValueError(
                f"Invalid local storage URI {storage_uri!r}; expected 'local://<key>'"
            )
        rel_key = storage_uri[len(self.URI_PREFIX) :]
        _, resolved = self._resolve_key(rel_key)
        return resolved

    def save_bytes(
        self,
        storage_key: str,
        data: bytes,
        content_type: str | None = None,
    ) -> str:
        normalized_key, target = self._resolve_key(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return f"{self.URI_PREFIX}{normalized_key}"

    def read_bytes(self, storage_uri: str) -> bytes:
        target = self._resolve_uri(storage_uri)
        if not target.is_file():
            raise FileNotFoundError(f"Stored object not found: {storage_uri}")
        return target.read_bytes()

    def exists(self, storage_uri: str) -> bool:
        target = self._resolve_uri(storage_uri)
        return target.is_file()

    def resolve_local_path(self, storage_uri: str) -> Path | None:
        target = self._resolve_uri(storage_uri)
        if not target.is_file():
            raise FileNotFoundError(f"Stored object not found: {storage_uri}")
        return target

    def delete(self, storage_uri: str) -> None:
        target = self._resolve_uri(storage_uri)
        target.unlink(missing_ok=True)

    def _safe_delete_tree(self, rel_dir: str) -> int:
        normalized_dir = _normalize_storage_key(rel_dir)
        raw_dir = self.base_dir / normalized_dir
        if not raw_dir.exists():
            return 0
        if raw_dir.is_symlink():
            raise ValueError(f"Refusing to traverse symlink directory {rel_dir!r}")

        resolved_dir = raw_dir.resolve()
        try:
            resolved_dir.relative_to(self.base_dir)
        except ValueError as exc:
            raise ValueError(
                f"Path traversal detected for directory {rel_dir!r}"
            ) from exc
        if resolved_dir == self.base_dir or not resolved_dir.is_dir():
            raise ValueError(f"Invalid document asset directory {rel_dir!r}")

        deleted_count = 0
        # Walk bottom-up without following symlinks so nothing outside base_dir can be touched.
        for current_root, dir_names, file_names in os.walk(resolved_dir, topdown=False, followlinks=False):
            root_path = Path(current_root)
            resolved_root = root_path.resolve()
            resolved_root.relative_to(self.base_dir)

            for fname in file_names:
                file_path = root_path / fname
                if not file_path.is_symlink():
                    file_path.resolve().relative_to(self.base_dir)
                file_path.unlink(missing_ok=True)
                deleted_count += 1

            for dname in dir_names:
                sub_path = root_path / dname
                if sub_path.is_symlink():
                    sub_path.unlink(missing_ok=True)
                else:
                    sub_path.resolve().relative_to(self.base_dir)
                    sub_path.rmdir()

        resolved_dir.rmdir()
        return deleted_count

    def delete_document_assets(
        self,
        workspace_id: UUID | str,
        document_id: UUID | str,
    ) -> int:
        """Remove original.* and pages/*.png under workspaces/{ws_id}/documents/{doc_id}/ safely."""
        ws_uuid = str(UUID(str(workspace_id)))
        doc_uuid = str(UUID(str(document_id)))
        deleted = 0
        for rel_prefix in (
            f"workspaces/{ws_uuid}/documents/{doc_uuid}",
            f"workspaces/{ws_uuid}/{doc_uuid}",
        ):
            deleted += self._safe_delete_tree(rel_prefix)
        return deleted

    def health_check(self) -> tuple[bool, str | None]:
        try:
            self.base_dir.mkdir(parents=True, exist_ok=True)
            probe = self.base_dir / ".storage_healthcheck"
            probe.write_bytes(b"ok")
            probe.unlink(missing_ok=True)
            return True, None
        except OSError as exc:
            return False, str(exc)


class MinioS3StorageBackend(StorageBackend):
    """MinIO / S3-compatible object storage backend."""

    URI_PREFIX = "s3://"

    def __init__(
        self,
        endpoint: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        bucket: str | None = None,
        secure: bool | None = None,
    ) -> None:
        self.endpoint = (endpoint or os.getenv("MINIO_ENDPOINT") or "").strip()
        self.access_key = (access_key or os.getenv("MINIO_ACCESS_KEY") or "").strip()
        self.secret_key = (secret_key or os.getenv("MINIO_SECRET_KEY") or "").strip()
        self.bucket = (bucket or os.getenv("MINIO_BUCKET") or "").strip()
        self.secure = (
            _parse_bool(os.getenv("MINIO_SECURE"), False)
            if secure is None
            else bool(secure)
        )

        missing = [
            name
            for name, val in (
                ("MINIO_ENDPOINT", self.endpoint),
                ("MINIO_ACCESS_KEY", self.access_key),
                ("MINIO_SECRET_KEY", self.secret_key),
                ("MINIO_BUCKET", self.bucket),
            )
            if not val
        ]
        if missing:
            raise StorageConfigurationError(
                f"MinioS3StorageBackend missing required configuration: {', '.join(missing)}"
            )

        try:
            from minio import Minio
        except ImportError as exc:
            raise StorageConfigurationError(
                "MinioS3StorageBackend selected, but the 'minio' package is not installed"
            ) from exc

        self._client = Minio(
            self.endpoint,
            access_key=self.access_key,
            secret_key=self.secret_key,
            secure=self.secure,
        )

    def _parse_uri(self, storage_uri: str) -> tuple[str, str]:
        if not isinstance(storage_uri, str) or not storage_uri.startswith(self.URI_PREFIX):
            raise ValueError(
                f"Invalid S3 storage URI {storage_uri!r}; expected 's3://<bucket>/<key>'"
            )
        remainder = storage_uri[len(self.URI_PREFIX) :]
        if "/" not in remainder:
            raise ValueError(f"Invalid S3 storage URI {storage_uri!r}; missing object key")
        bucket, key = remainder.split("/", 1)
        if not bucket:
            raise ValueError(f"Invalid S3 storage URI {storage_uri!r}; empty bucket")
        return bucket, _normalize_storage_key(key)

    def save_bytes(
        self,
        storage_key: str,
        data: bytes,
        content_type: str | None = None,
    ) -> str:
        normalized_key = _normalize_storage_key(storage_key)
        try:
            if not self._client.bucket_exists(self.bucket):
                self._client.make_bucket(self.bucket)
            self._client.put_object(
                self.bucket,
                normalized_key,
                BytesIO(data),
                length=len(data),
                content_type=content_type or "application/octet-stream",
            )
        except Exception as exc:
            raise StorageError(f"Failed to save object to MinIO: {exc}") from exc
        return f"{self.URI_PREFIX}{self.bucket}/{normalized_key}"

    def read_bytes(self, storage_uri: str) -> bytes:
        bucket, key = self._parse_uri(storage_uri)
        response = None
        try:
            response = self._client.get_object(bucket, key)
            return response.read()
        except Exception as exc:
            raise FileNotFoundError(
                f"Unable to read object {storage_uri} from MinIO: {exc}"
            ) from exc
        finally:
            if response is not None:
                response.close()
                response.release_conn()

    def exists(self, storage_uri: str) -> bool:
        bucket, key = self._parse_uri(storage_uri)
        try:
            self._client.stat_object(bucket, key)
            return True
        except Exception:
            return False

    def delete(self, storage_uri: str) -> None:
        bucket, key = self._parse_uri(storage_uri)
        try:
            self._client.remove_object(bucket, key)
        except Exception as exc:
            raise StorageError(f"Failed to delete object {storage_uri}: {exc}") from exc

    def delete_document_assets(
        self,
        workspace_id: UUID | str,
        document_id: UUID | str,
    ) -> int:
        """Remove all objects stored under a document's workspace prefix in MinIO/S3."""
        ws_uuid = str(UUID(str(workspace_id)))
        doc_uuid = str(UUID(str(document_id)))
        deleted = 0
        try:
            if not self._client.bucket_exists(self.bucket):
                return 0
            for prefix in (
                f"workspaces/{ws_uuid}/documents/{doc_uuid}/",
                f"workspaces/{ws_uuid}/{doc_uuid}/",
            ):
                objects = self._client.list_objects(self.bucket, prefix=prefix, recursive=True)
                for obj in objects:
                    obj_name = getattr(obj, "object_name", None)
                    if obj_name:
                        self._client.remove_object(self.bucket, obj_name)
                        deleted += 1
        except Exception as exc:
            raise StorageError(
                f"Failed to delete document assets for {ws_uuid}/{doc_uuid}: {exc}"
            ) from exc
        return deleted

    def health_check(self) -> tuple[bool, str | None]:
        try:
            exists = self._client.bucket_exists(self.bucket)
            if not exists:
                return False, f"MinIO bucket {self.bucket!r} does not exist"
            return True, None
        except Exception as exc:
            return False, str(exc)


def get_storage_backend() -> StorageBackend:
    """Instantiate the configured storage backend from app.core.config."""
    from app.core import config as config_mod

    settings = getattr(config_mod, "settings", None)
    if settings is None and hasattr(config_mod, "get_settings"):
        settings = config_mod.get_settings()

    backend_name = str(_get_setting(settings, "STORAGE_BACKEND", "local")).strip().lower()
    if backend_name == "local":
        local_path = _get_setting(settings, "LOCAL_STORAGE_PATH", "./storage")
        return LocalStorageBackend(Path(str(local_path)))
    if backend_name in {"minio", "s3"}:
        return MinioS3StorageBackend(
            endpoint=_get_setting(settings, "MINIO_ENDPOINT"),
            access_key=_get_setting(settings, "MINIO_ACCESS_KEY"),
            secret_key=_get_setting(settings, "MINIO_SECRET_KEY"),
            bucket=_get_setting(settings, "MINIO_BUCKET"),
            secure=_parse_bool(_get_setting(settings, "MINIO_SECURE", False)),
        )
    raise StorageConfigurationError(f"Unsupported STORAGE_BACKEND: {backend_name!r}")
