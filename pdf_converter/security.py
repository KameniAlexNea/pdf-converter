import re
import shutil
import subprocess
import warnings
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader

from .config import (
    ANTIVIRUS_MODE,
    MAX_FILE_SIZE_BYTES,
    MAX_IMAGE_DIMENSION,
    MAX_IMAGE_PIXELS,
    MAX_PDF_PAGES,
    format_size,
    gradio_temp_dir,
    logger,
)
from .errors import InputValidationError

# ---------------------------------------------------------------------------
# Security helpers: file validation, malware scanning, path confinement
# ---------------------------------------------------------------------------


def _find_clamav() -> str | None:
    if ANTIVIRUS_MODE in {"off", "0", "false", "no"}:
        return None
    for executable in ("clamdscan", "clamscan"):
        found = shutil.which(executable)
        if found:
            return found
    return None


def scan_for_malware(path: Path, display_name: str) -> None:
    scanner = _find_clamav()
    if not scanner:
        return
    command = [scanner, "--no-summary", "--infected", "--quiet", str(path)]
    try:
        result = subprocess.run(command, capture_output=True, timeout=60, check=False, text=True)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Antivirus scan unavailable for %s: %s", display_name, exc)
        return
    if result.returncode == 1:
        raise InputValidationError(f"'{display_name}' was flagged as malware by ClamAV and was rejected.")
    if result.returncode != 0:
        logger.warning(
            "ClamAV returned code %s for %s: %s",
            result.returncode,
            display_name,
            (result.stderr or "").strip()[:300],
        )


def _safe_name(path: Path) -> str:
    return path.name or "file"


def _resolve_input_path(path: Path, *, confine: bool) -> Path:
    try:
        exists = path.exists()
    except OSError:
        exists = False
    if not exists:
        raise InputValidationError(f"File not found: '{_safe_name(path)}'.")
    if path.is_symlink():
        raise InputValidationError(f"'{_safe_name(path)}' is a symbolic link, which is not allowed.")
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        raise InputValidationError(f"Could not access '{_safe_name(path)}'.")
    if confine:
        allowed_root = gradio_temp_dir()
        if not resolved.is_relative_to(allowed_root):
            raise InputValidationError("Uploaded file is outside the allowed upload area and was rejected.")
    if not resolved.is_file():
        raise InputValidationError(f"'{_safe_name(resolved)}' is not a regular file.")
    return resolved


def sniff_document_type(path: Path) -> str | None:
    try:
        with path.open("rb") as handle:
            head = handle.read(1024)
    except OSError:
        return None
    if b"%PDF-" in head:
        return "pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head.startswith(b"BM"):
        return "bmp"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def probe_image(path: Path, name: str) -> tuple[int, int]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as image:
                width, height = image.size
                image.verify()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise InputValidationError(f"'{name}' exceeds the maximum allowed image resolution.")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise InputValidationError(f"'{name}' is not a valid image file.")
    if width <= 0 or height <= 0:
        raise InputValidationError(f"'{name}' has invalid image dimensions.")
    if width * height > MAX_IMAGE_PIXELS or max(width, height) > MAX_IMAGE_DIMENSION:
        raise InputValidationError(
            f"'{name}' is {width}×{height}px, above the allowed image resolution limit."
        )
    return width, height


def probe_pdf_page_count(path: Path, name: str) -> int:
    reader: PdfReader | None = None
    try:
        reader = PdfReader(str(path))
        if getattr(reader, "is_encrypted", False):
            raise InputValidationError(
                f"'{name}' is password-protected. Encrypted PDFs are not supported."
            )
        page_count = len(reader.pages)
    except InputValidationError:
        raise
    except Exception:
        raise InputValidationError(f"'{name}' is not a valid PDF file or is corrupted.")
    finally:
        if reader is not None:
            try:
                reader.close()
            except Exception:
                pass
    if page_count <= 0:
        raise InputValidationError(f"'{name}' contains no pages.")
    if page_count > MAX_PDF_PAGES:
        raise InputValidationError(
            f"'{name}' has {page_count} pages; the limit is {MAX_PDF_PAGES} pages per document."
        )
    return page_count


def inspect_document(path: Path, *, confine: bool = True, scan: bool = True) -> dict[str, Any]:
    resolved = _resolve_input_path(Path(path), confine=confine)
    name = resolved.name or "document"
    try:
        size = resolved.stat().st_size
    except OSError:
        raise InputValidationError(f"Could not read '{name}'.")
    if size <= 0:
        raise InputValidationError(f"'{name}' is empty.")
    if size > MAX_FILE_SIZE_BYTES:
        raise InputValidationError(
            f"'{name}' is {format_size(size)}, above the {format_size(MAX_FILE_SIZE_BYTES)} per-file limit."
        )
    if scan:
        scan_for_malware(resolved, name)
    kind = sniff_document_type(resolved)
    if kind is None:
        raise InputValidationError(
            f"'{name}' is not a supported PDF or image file (content verification failed)."
        )
    if kind == "pdf":
        pages = probe_pdf_page_count(resolved, name)
    else:
        probe_image(resolved, name)
        pages = 1
    return {"path": str(resolved), "name": name, "kind": kind, "pages": pages, "size": size}


def sanitize_filename(name: str | None, fallback: str = "document.pdf") -> str:
    raw = str(name or "").replace("\\", "/").split("/")[-1]
    raw = raw.replace("\x00", "")
    raw = re.sub(r"[^\w\s.\-()]+", "_", raw, flags=re.UNICODE)
    raw = re.sub(r"\s+", " ", raw).strip(" .")
    if len(raw) > 120:
        stem, dot, ext = raw.rpartition(".")
        if dot and len(ext) <= 10:
            raw = f"{stem[: 120 - len(ext) - 1]}.{ext}"
        else:
            raw = raw[:120]
    return raw or fallback


def sanitize_pdf_filename(name: str | None) -> str:
    cleaned = sanitize_filename(name, fallback="merged_document.pdf")
    if not cleaned.lower().endswith(".pdf"):
        cleaned = f"{cleaned}.pdf"
    if cleaned.strip(" .") in {"", ".pdf", "pdf"}:
        return "merged_document.pdf"
    return cleaned

