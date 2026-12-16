from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path


class UnsupportedFormatError(ValueError):
    """Raised when a file is empty, executable, unsupported, or fails signature validation."""


_EXECUTABLE_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"MZ", "Windows PE/MZ executable"),
    (b"\x7fELF", "ELF executable"),
    (b"\xfe\xed\xfa\xce", "Mach-O executable"),
    (b"\xfe\xed\xfa\xcf", "Mach-O 64-bit executable"),
    (b"\xce\xfa\xed\xfe", "Mach-O reverse-endian executable"),
    (b"\xcf\xfa\xed\xfe", "Mach-O 64-bit reverse-endian executable"),
    (b"\xca\xfe\xba\xbe", "Mach-O fat binary"),
)

_EXTENSION_ALIASES: dict[str, str] = {
    "tif": "tiff",
    "jpeg": "jpg",
}

_MIME_EQUIVALENTS: dict[str, frozenset[str]] = {
    "pdf": frozenset({"application/pdf", "application/x-pdf"}),
    "docx": frozenset(
        {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
    ),
    "xlsx": frozenset(
        {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
    ),
    "png": frozenset({"image/png"}),
    "jpg": frozenset({"image/jpeg", "image/jpg", "image/pjpeg"}),
    "tiff": frozenset({"image/tiff", "image/x-tiff"}),
    "csv": frozenset({"text/csv", "application/csv", "text/comma-separated-values"}),
    "txt": frozenset({"text/plain"}),
}


def _extract_extension(filename: str | None) -> str | None:
    if not filename:
        return None
    suffix = Path(filename).suffix.lower().lstrip(".")
    if not suffix:
        return None
    return _EXTENSION_ALIASES.get(suffix, suffix)


def _is_valid_csv_text(text: str) -> bool:
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return False

    sample = "\n".join(lines[:20])
    delimiter: str | None = None
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        for candidate in (",", ";", "\t", "|"):
            if candidate in lines[0]:
                delimiter = candidate
                break

    if delimiter is None:
        return False

    try:
        rows = list(csv.reader(io.StringIO(sample), delimiter=delimiter))
    except csv.Error:
        return False

    non_empty_rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not non_empty_rows:
        return False
    return any(len(row) >= 2 for row in non_empty_rows)


def _looks_like_utf8_text(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None

    # Reject binary payloads that happen to decode as UTF-8 but contain control chars.
    for ch in text:
        code = ord(ch)
        if code < 32 and ch not in ("\n", "\r", "\t", "\f"):
            return None
    return text


def _detect_zip_office_format(data: bytes) -> tuple[str, str]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
    except zipfile.BadZipFile as exc:
        raise UnsupportedFormatError("Corrupt or invalid ZIP/OOXML container") from exc

    if any(name == "word/document.xml" or name.startswith("word/") for name in names):
        return (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "docx",
        )
    if any(name == "xl/workbook.xml" or name.startswith("xl/") for name in names):
        return (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "xlsx",
        )
    raise UnsupportedFormatError(
        "ZIP container is neither a supported DOCX nor XLSX document"
    )


def _validate_claimed_metadata(
    detected_ext: str,
    filename: str | None,
    claimed_mime: str | None,
) -> None:
    ext = _extract_extension(filename)
    if ext is not None and ext != detected_ext:
        raise UnsupportedFormatError(
            f"Filename extension '.{ext}' does not match detected format '{detected_ext}'"
        )

    if claimed_mime:
        normalized_mime = claimed_mime.split(";", 1)[0].strip().lower()
        if normalized_mime and normalized_mime != "application/octet-stream":
            allowed_mimes = _MIME_EQUIVALENTS.get(detected_ext, frozenset())
            if normalized_mime not in allowed_mimes:
                raise UnsupportedFormatError(
                    f"Claimed MIME type {normalized_mime!r} does not match detected format '{detected_ext}'"
                )


def detect_document_format(
    data: bytes,
    filename: str | None = None,
    claimed_mime: str | None = None,
) -> tuple[str, str]:
    """Detect (mime_type, extension) strictly from magic bytes and container structure."""
    if not data:
        raise UnsupportedFormatError("Empty file is not supported")

    for sig, label in _EXECUTABLE_SIGNATURES:
        if data.startswith(sig):
            raise UnsupportedFormatError(f"Executable file rejected: {label}")

    detected_mime: str
    detected_ext: str

    if data.startswith(b"%PDF-"):
        detected_mime, detected_ext = "application/pdf", "pdf"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        detected_mime, detected_ext = "image/png", "png"
    elif data.startswith(b"\xff\xd8\xff"):
        detected_mime, detected_ext = "image/jpeg", "jpg"
    elif data.startswith((b"II*\x00", b"MM\x00*")):
        detected_mime, detected_ext = "image/tiff", "tiff"
    elif data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        detected_mime, detected_ext = _detect_zip_office_format(data)
    else:
        text = _looks_like_utf8_text(data)
        if text is None:
            raise UnsupportedFormatError(
                "Unrecognized binary file signature; unsupported document format"
            )
        ext_hint = _extract_extension(filename)
        if ext_hint == "csv":
            if not _is_valid_csv_text(text):
                raise UnsupportedFormatError(
                    "File has .csv extension but lacks valid delimited structure"
                )
            detected_mime, detected_ext = "text/csv", "csv"
        else:
            detected_mime, detected_ext = "text/plain", "txt"

    _validate_claimed_metadata(detected_ext, filename, claimed_mime)
    return detected_mime, detected_ext
