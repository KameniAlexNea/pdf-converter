from __future__ import annotations

import argparse
import html as html_lib
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Any, Sequence

import gradio as gr
from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter

logger = logging.getLogger("pdf_converter")
if not logger.handlers:
    _log_handler = logging.StreamHandler()
    _log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(_log_handler)
    logger.setLevel(logging.INFO)

SUPPORTED_IMAGE_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".bmp",
    ".gif",
    ".tif",
    ".tiff",
    ".webp",
}
SUPPORTED_DOCUMENT_EXTENSIONS = {".pdf"} | SUPPORTED_IMAGE_EXTENSIONS
GRADIO_SERVER_NAME = os.getenv("GRADIO_SERVER_NAME", "0.0.0.0")
GRADIO_SERVER_PORT = int(os.getenv("GRADIO_SERVER_PORT", "7860"))
MAX_UPLOAD_FILE_SIZE = os.getenv("GRADIO_MAX_FILE_SIZE", "50mb")


def _parse_size(value: str | int, default: int) -> int:
    if isinstance(value, int):
        return value
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kmgt]?)(?:i?b)?\s*", str(value).lower())
    if not match:
        return default
    number = float(match.group(1))
    unit = match.group(2)
    return int(number * {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}[unit])


MAX_FILE_SIZE_BYTES = _parse_size(MAX_UPLOAD_FILE_SIZE, 50 * 1024**2)
MAX_TOTAL_UPLOAD_BYTES = _parse_size(os.getenv("MAX_TOTAL_UPLOAD_SIZE", "200mb"), 200 * 1024**2)
MAX_UPLOAD_FILES = int(os.getenv("MAX_UPLOAD_FILES", "50"))
MAX_PDF_PAGES = int(os.getenv("MAX_PDF_PAGES", "2000"))
MAX_TOTAL_PAGES = int(os.getenv("MAX_TOTAL_PAGES", "3000"))
MAX_IMAGE_PIXELS = int(os.getenv("MAX_IMAGE_PIXELS", "40000000"))
MAX_IMAGE_DIMENSION = int(os.getenv("MAX_IMAGE_DIMENSION", "12000"))
MAX_OUTPUT_BYTES = _parse_size(os.getenv("MAX_OUTPUT_SIZE", "500mb"), 500 * 1024**2)
ANTIVIRUS_MODE = os.getenv("ANTIVIRUS_SCAN", "auto").strip().lower()
ALLOW_PUBLIC_API = os.getenv("PDF_CONVERTER_PUBLIC_API", "0").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}

# Guard Pillow against decompression bombs globally as a second line of defence.
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

IMAGE_DPI = 150
PAGE_SIZE_ORIGINAL = "Original (fit image)"
PAGE_SIZE_A4 = "A4"
PAGE_SIZE_LETTER = "US Letter"
PAGE_SIZE_CHOICES = [PAGE_SIZE_ORIGINAL, PAGE_SIZE_A4, PAGE_SIZE_LETTER]
_PAGE_DIMENSIONS_INCHES = {
    PAGE_SIZE_A4: (8.27, 11.69),
    PAGE_SIZE_LETTER: (8.5, 11.0),
}


class InputValidationError(ValueError):
    """Raised when user supplied input is unsafe or invalid."""


def _gradio_temp_dir() -> Path:
    return Path(
        os.getenv("GRADIO_TEMP_DIR")
        or (Path(tempfile.gettempdir()) / "gradio")
    ).resolve()


def format_size(num_bytes: int) -> str:
    value = float(max(int(num_bytes), 0))
    unit = "B"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            break
        value /= 1024
    return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"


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
        allowed_root = _gradio_temp_dir()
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


# ---------------------------------------------------------------------------
# Page selection & PDF assembly
# ---------------------------------------------------------------------------


def parse_page_selection(
    text: str | None,
    total_pages: int,
    *,
    document_name: str = "document",
) -> list[int]:
    """Parse selections like 'all', '1-3, 5', '8-1' (reverse) or 'none'."""
    raw = (text or "").strip().lower()
    if raw in {"", "all", "*"}:
        return list(range(1, total_pages + 1))
    if raw in {"none", "-", "0"}:
        return []
    raw = re.sub(r"\s*-\s*", "-", raw)
    tokens = [token for token in re.split(r"[,;\s]+", raw) if token]
    selected: list[int] = []
    seen: set[int] = set()
    for token in tokens:
        match = re.fullmatch(r"(\d+)-(\d+)", token)
        if match:
            start, end = int(match.group(1)), int(match.group(2))
            if not (1 <= start <= total_pages and 1 <= end <= total_pages):
                raise InputValidationError(
                    f"Page range '{token}' in '{document_name}' is outside 1-{total_pages}."
                )
            step = 1 if start <= end else -1
            values = range(start, end + step, step)
        elif token.isdigit():
            value = int(token)
            if not (1 <= value <= total_pages):
                raise InputValidationError(
                    f"Page {value} in '{document_name}' is outside 1-{total_pages}."
                )
            values = [value]
        else:
            raise InputValidationError(
                f"Invalid page selection '{token}' for '{document_name}'. "
                "Use values like 'all', '1-3, 5', '8-1' or 'none'."
            )
        for value in values:
            if value not in seen:
                seen.add(value)
                selected.append(value)
    return selected


def collect_documents(folder: Path, *, exclude: Path | None = None) -> list[Path]:
    folder = Path(folder)
    if not folder.exists():
        raise FileNotFoundError(f"Folder does not exist: {folder}")

    documents: list[Path] = []
    for candidate in sorted(folder.iterdir(), key=lambda item: item.name.lower()):
        if not candidate.is_file():
            continue
        if exclude is not None and candidate.resolve() == exclude.resolve():
            continue
        if candidate.suffix.lower() in SUPPORTED_DOCUMENT_EXTENSIONS:
            documents.append(candidate)
    return documents


def _flatten_to_rgb(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image.copy()
    if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def convert_image_to_pdf(
    image_path: Path,
    output_pdf_path: Path,
    page_size: str = PAGE_SIZE_ORIGINAL,
) -> Path:
    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)
    display_name = Path(image_path).name
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(image_path) as image:
                image.seek(0)
                transposed = ImageOps.exif_transpose(image)
                width, height = transposed.size
                if (
                    width <= 0
                    or height <= 0
                    or width * height > MAX_IMAGE_PIXELS
                    or max(width, height) > MAX_IMAGE_DIMENSION
                ):
                    raise InputValidationError(
                        f"'{display_name}' exceeds the maximum allowed image resolution."
                    )
                rgb_image = _flatten_to_rgb(transposed)
                if page_size in _PAGE_DIMENSIONS_INCHES:
                    page_width_in, page_height_in = _PAGE_DIMENSIONS_INCHES[page_size]
                    if rgb_image.width > rgb_image.height:
                        page_width_in, page_height_in = page_height_in, page_width_in
                    page_width = int(page_width_in * IMAGE_DPI)
                    page_height = int(page_height_in * IMAGE_DPI)
                    margin = max(12, int(min(page_width, page_height) * 0.05))
                    canvas = Image.new("RGB", (page_width, page_height), (255, 255, 255))
                    fitted = rgb_image.copy()
                    fitted.thumbnail(
                        (page_width - 2 * margin, page_height - 2 * margin),
                        Image.Resampling.LANCZOS,
                    )
                    canvas.paste(fitted, ((page_width - fitted.width) // 2, (page_height - fitted.height) // 2))
                    canvas.save(output_pdf_path, format="PDF", resolution=IMAGE_DPI)
                else:
                    rgb_image.save(output_pdf_path, format="PDF")
    except InputValidationError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise InputValidationError(f"'{display_name}' exceeds the maximum allowed image resolution.")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise InputValidationError(f"Could not read image '{display_name}'. The file appears to be corrupted.")
    return output_pdf_path


def merge_pdf_files(pdf_paths: Sequence[Path], output_pdf_path: Path) -> Path:
    if not pdf_paths:
        raise ValueError("No PDF files to merge.")

    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)

    writer = PdfWriter()
    try:
        for pdf_path in pdf_paths:
            with PdfReader(str(pdf_path)) as reader:
                for page in reader.pages:
                    writer.add_page(page)
        with output_pdf_path.open("wb") as output_file:
            writer.write(output_file)
    finally:
        writer.close()

    return output_pdf_path


def _report_progress(progress: Any, fraction: float, description: str) -> None:
    if progress is None:
        return
    try:
        progress(min(max(fraction, 0.0), 1.0), desc=description)
    except Exception:
        pass


def merge_selected_pages(
    entries: Sequence[dict[str, Any]],
    output_pdf_path: Path | str,
    page_size: str = PAGE_SIZE_ORIGINAL,
    progress: Any = None,
) -> dict[str, int]:
    """Merge entries (in order) respecting each entry's selected page numbers."""
    if not entries:
        raise InputValidationError("No pages selected to merge.")

    output_pdf_path = Path(output_pdf_path)
    work_dir = Path(tempfile.mkdtemp(prefix="pdf-converter-work-"))
    writer = PdfWriter()
    total_written = 0
    try:
        for index, entry in enumerate(entries):
            name = str(entry.get("name") or "document")
            selected_pages = list(entry.get("pages") or [])
            if not selected_pages:
                continue
            _report_progress(
                progress,
                0.05 + 0.85 * (index / max(len(entries), 1)),
                f"Processing {name}…",
            )
            try:
                if entry.get("kind") == "pdf":
                    with PdfReader(str(entry["path"])) as reader:
                        if getattr(reader, "is_encrypted", False):
                            raise InputValidationError(
                                f"'{name}' is password-protected and cannot be processed."
                            )
                        page_count = len(reader.pages)
                        for page_number in selected_pages:
                            if not (1 <= page_number <= page_count):
                                raise InputValidationError(
                                    f"Page {page_number} is out of range for '{name}' (1-{page_count})."
                                )
                            if total_written >= MAX_TOTAL_PAGES:
                                raise InputValidationError(
                                    f"The merge exceeds the limit of {MAX_TOTAL_PAGES} total pages."
                                )
                            writer.add_page(reader.pages[page_number - 1])
                            total_written += 1
                else:
                    temp_pdf = work_dir / f"image_{index:04d}.pdf"
                    convert_image_to_pdf(Path(str(entry["path"])), temp_pdf, page_size)
                    with PdfReader(str(temp_pdf)) as reader:
                        for page in reader.pages:
                            if total_written >= MAX_TOTAL_PAGES:
                                raise InputValidationError(
                                    f"The merge exceeds the limit of {MAX_TOTAL_PAGES} total pages."
                                )
                            writer.add_page(page)
                            total_written += 1
            except InputValidationError:
                raise
            except Exception:
                raise InputValidationError(
                    f"Could not read '{name}'. The file appears to be corrupted or unsupported."
                )
        if total_written == 0:
            raise InputValidationError("No pages selected to merge.")
        _report_progress(progress, 0.95, "Writing final PDF…")
        output_pdf_path.parent.mkdir(parents=True, exist_ok=True)
        with output_pdf_path.open("wb") as output_file:
            writer.write(output_file)
    finally:
        writer.close()
        shutil.rmtree(work_dir, ignore_errors=True)

    output_size = output_pdf_path.stat().st_size
    if output_size > MAX_OUTPUT_BYTES:
        output_pdf_path.unlink(missing_ok=True)
        raise InputValidationError(
            f"The merged PDF is larger than the {format_size(MAX_OUTPUT_BYTES)} output limit."
        )
    _report_progress(progress, 1.0, "Done")
    return {"pages": total_written, "size": output_size}


def _entries_from_file_paths(files: Sequence[Path]) -> list[dict[str, Any]]:
    if len(files) > MAX_UPLOAD_FILES:
        raise ValueError(
            f"Too many files ({len(files)}). The limit is {MAX_UPLOAD_FILES} files per merge."
        )
    entries: list[dict[str, Any]] = []
    total_size = 0
    for file_path in files:
        info = inspect_document(file_path, confine=False, scan=True)
        total_size += int(info["size"])
        if total_size > MAX_TOTAL_UPLOAD_BYTES:
            raise ValueError(
                f"Total input size exceeds the {format_size(MAX_TOTAL_UPLOAD_BYTES)} limit."
            )
        entries.append({**info, "pages": list(range(1, int(info["pages"]) + 1))})
    return entries


def scan_folder_and_merge(folder: Path, output_path: Path | str = "merged_document.pdf") -> Path:
    folder = Path(folder)
    output_path = Path(output_path)
    target_output = output_path if output_path.is_absolute() else folder / output_path
    documents = collect_documents(folder, exclude=target_output)
    if not documents:
        raise ValueError(f"No PDF or image files found in: {folder}")
    entries = _entries_from_file_paths(documents)
    merge_selected_pages(entries, target_output, PAGE_SIZE_ORIGINAL)
    return target_output


def merge_paths(paths: Sequence[Path], output_path: Path) -> Path:
    if not paths:
        raise ValueError("No input paths provided.")

    if len(paths) == 1 and Path(paths[0]).is_dir():
        return scan_folder_and_merge(Path(paths[0]), output_path)

    missing_paths = [path for path in paths if not Path(path).exists()]
    if missing_paths:
        missing = ", ".join(str(path) for path in missing_paths)
        raise FileNotFoundError(f"Input path(s) do not exist: {missing}")

    files = [Path(path) for path in paths if Path(path).is_file()]
    if not files:
        raise ValueError("No input files found.")
    entries = _entries_from_file_paths(files)
    merge_selected_pages(entries, Path(output_path), PAGE_SIZE_ORIGINAL)
    return Path(output_path)


def _normalize_uploaded_files(files: Any) -> list[Path]:
    if files is None:
        return []
    if isinstance(files, (str, Path)):
        items = [files]
    elif isinstance(files, (list, tuple)):
        items = list(files)
    else:
        items = [files]

    normalized: list[Path] = []
    for item in items:
        if item is None:
            continue
        candidate: Path | None = None
        if isinstance(item, (str, Path)):
            candidate = Path(item)
        elif isinstance(item, dict):
            value = item.get("path") or item.get("name")
            if value:
                candidate = Path(str(value))
        else:
            value = getattr(item, "path", None) or getattr(item, "name", None)
            if value:
                candidate = Path(str(value))
        if candidate is not None:
            try:
                if candidate.exists():
                    normalized.append(candidate)
            except OSError:
                continue
    return normalized


# ---------------------------------------------------------------------------
# UI state helpers
# ---------------------------------------------------------------------------


def docs_table_rows(docs: list[dict[str, Any]]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for doc in docs:
        error = doc.get("error")
        kind = str(doc.get("kind") or "unknown")
        if kind == "pdf":
            kind_label = "PDF"
        elif kind in {"unknown", "invalid"}:
            kind_label = "Unsupported"
        else:
            kind_label = kind.upper()
        pages = int(doc.get("pages") or 0)
        rows.append(
            [
                bool(doc.get("include", True)) and not error,
                str(doc.get("name", "")),
                kind_label,
                str(pages) if pages and not error else "—",
                str(doc.get("selection") or "all") if not error else "—",
            ]
        )
    return rows


def _files_value(docs: list[dict[str, Any]]) -> list[str]:
    return [str(doc["path"]) for doc in docs if doc.get("path")]


def _table_rows(value: Any) -> list[list[Any]]:
    if value is None:
        return []
    if hasattr(value, "itertuples"):
        try:
            return [list(row) for row in value.itertuples(index=False, name=None)]
        except Exception:
            pass
    if hasattr(value, "tolist"):
        try:
            return [list(row) for row in value.tolist()]
        except Exception:
            pass
    if isinstance(value, list):
        return [list(row) if isinstance(row, (list, tuple)) else [row] for row in value]
    return []


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"true", "1", "yes", "on"}


def _extract_row_index(index: Any) -> int | None:
    if isinstance(index, (list, tuple)):
        if not index:
            return None
        index = index[0]
    try:
        return int(index)
    except (TypeError, ValueError):
        return None


def _status_html(message_html: str, *, tone: str = "info", escape: bool = True) -> str:
    if not message_html:
        return ""
    text = html_lib.escape(message_html) if escape else message_html
    css = "pc-note"
    if tone == "warn":
        css += " pc-note-warn"
    elif tone == "ok":
        css += " pc-note-ok"
    return f'<div class="{css}">{text}</div>'


def build_docs_summary(docs: list[dict[str, Any]]) -> str:
    if not docs:
        return _status_html("No files uploaded yet. Add images and/or PDFs to begin.")
    valid = [doc for doc in docs if not doc.get("error")]
    invalid = [doc for doc in docs if doc.get("error")]
    total_pages = sum(int(doc.get("pages") or 0) for doc in valid)
    total_size = sum(int(doc.get("size") or 0) for doc in valid)
    doc_word = "document" if len(valid) == 1 else "documents"
    page_word = "page" if total_pages == 1 else "pages"
    summary = _status_html(
        f"<strong>{len(valid)}</strong> {doc_word} · {total_pages} {page_word} · "
        f"{format_size(total_size)} total",
        escape=False,
    )
    if invalid:
        items = "".join(
            f"<li><strong>{html_lib.escape(str(doc.get('name', 'file')))}</strong> — "
            f"{html_lib.escape(str(doc.get('error') or 'Rejected'))}</li>"
            for doc in invalid
        )
        summary += f'<div class="pc-warning"><strong>⚠ Rejected uploads</strong><ul>{items}</ul></div>'
    return summary


def on_files_change(files: Any, state: list[dict[str, Any]] | None):
    paths = _normalize_uploaded_files(files)
    previous = {str(doc.get("path")): doc for doc in (state or []) if doc.get("path")}
    docs: list[dict[str, Any]] = []
    total_size = 0
    for index, path in enumerate(paths):
        try:
            resolved_key = str(path.resolve())
        except (OSError, RuntimeError):
            resolved_key = str(path)
        existing = previous.get(resolved_key)
        if existing is not None and not existing.get("error"):
            doc = dict(existing)
        else:
            doc = {
                "path": resolved_key,
                "name": path.name or "document",
                "kind": "unknown",
                "pages": 0,
                "size": 0,
                "selection": "all",
                "include": True,
                "error": None,
            }
            try:
                info = inspect_document(path, confine=True, scan=True)
                doc.update(info)
            except InputValidationError as exc:
                doc["kind"] = "invalid"
                doc["include"] = False
                doc["error"] = str(exc)
                doc["name"] = path.name or "file"
        if doc.get("error"):
            docs.append(doc)
            continue
        if index >= MAX_UPLOAD_FILES:
            doc["error"] = f"Only the first {MAX_UPLOAD_FILES} files can be processed."
            doc["include"] = False
            doc["kind"] = "invalid"
        elif total_size + int(doc.get("size") or 0) > MAX_TOTAL_UPLOAD_BYTES:
            doc["error"] = (
                f"Adding '{doc['name']}' would exceed the "
                f"{format_size(MAX_TOTAL_UPLOAD_BYTES)} total upload limit."
            )
            doc["include"] = False
            doc["kind"] = "invalid"
        else:
            total_size += int(doc.get("size") or 0)
        docs.append(doc)

    status = (
        _status_html(
            "Click a row to select it, then use ↑ / ↓ to reorder. "
            "Drag files in the upload box to reorder too."
        )
        if docs
        else ""
    )
    return (
        docs,
        docs_table_rows(docs),
        build_docs_summary(docs),
        None,
        status,
    )


def on_table_input(value: Any, state: list[dict[str, Any]] | None):
    docs = [dict(doc) for doc in (state or [])]
    rows = _table_rows(value)
    if not docs or not rows:
        return docs, build_docs_summary(docs), gr.skip()
    warnings_found: list[str] = []
    for index, doc in enumerate(docs):
        if index >= len(rows):
            break
        row = rows[index]
        if len(row) < 5 or doc.get("error"):
            continue
        include = _coerce_bool(row[0])
        selection_raw = "" if row[4] is None else str(row[4]).strip()
        selection = selection_raw or "all"
        doc["include"] = include
        doc["selection"] = selection
        try:
            parse_page_selection(
                selection,
                int(doc.get("pages") or 0),
                document_name=str(doc.get("name") or "document"),
            )
        except InputValidationError as exc:
            warnings_found.append(str(exc))
    if warnings_found:
        message = "<br>".join(f"⚠ {html_lib.escape(item)}" for item in warnings_found)
        status = _status_html(message, tone="warn", escape=False)
    else:
        status = _status_html(
            "Page selection saved. Use 'all' for every page, e.g. 1-3, 5 or 8-1.",
            tone="info",
        )
    return docs, build_docs_summary(docs), status


def on_table_select(
    evt: gr.SelectData,
    state: list[dict[str, Any]] | None,
    selected_row: int | None,
):
    docs = state or []
    row = _extract_row_index(evt.index)
    if row is None or row < 0 or row >= len(docs):
        return None, _status_html("No row selected.")
    doc = docs[row]
    name = html_lib.escape(str(doc.get("name", "document")))
    return row, _status_html(
        f"Row {row + 1} selected: <strong>{name}</strong>. Use ↑ / ↓ to move it.",
        escape=False,
    )


def move_selected(delta: int, state: list[dict[str, Any]] | None, selected_row: int | None):
    docs = [dict(doc) for doc in (state or [])]
    if not docs or selected_row is None:
        return (
            docs,
            gr.skip(),
            gr.skip(),
            build_docs_summary(docs),
            None,
            _status_html("Select a row in the table first, then move it.", tone="warn"),
        )
    try:
        row = int(selected_row)
    except (TypeError, ValueError):
        row = -1
    if row < 0 or row >= len(docs):
        return (
            docs,
            gr.skip(),
            gr.skip(),
            build_docs_summary(docs),
            None,
            _status_html("Selected row is no longer available. Click a row to select it.", tone="warn"),
        )
    target = row + delta
    if target < 0 or target >= len(docs):
        return (
            docs,
            gr.skip(),
            gr.skip(),
            build_docs_summary(docs),
            row,
            _status_html("Already at the edge of the list.", tone="warn"),
        )
    docs[row], docs[target] = docs[target], docs[row]
    name = html_lib.escape(str(docs[target].get("name", "document")))
    direction = "up" if delta < 0 else "down"
    return (
        docs,
        docs_table_rows(docs),
        _files_value(docs),
        build_docs_summary(docs),
        target,
        _status_html(
            f"Moved <strong>{name}</strong> {direction} to position {target + 1}.",
            escape=False,
            tone="ok",
        ),
    )


def move_selected_up(state, selected_row):
    return move_selected(-1, state, selected_row)


def move_selected_down(state, selected_row):
    return move_selected(1, state, selected_row)


def sort_by_name(state: list[dict[str, Any]] | None):
    docs = [dict(doc) for doc in (state or [])]
    if not docs:
        return (
            docs,
            gr.skip(),
            gr.skip(),
            build_docs_summary(docs),
            None,
            _status_html("Nothing to sort yet."),
        )
    docs.sort(key=lambda doc: (str(doc.get("name", "")).lower(), str(doc.get("path", ""))))
    return (
        docs,
        docs_table_rows(docs),
        _files_value(docs),
        build_docs_summary(docs),
        None,
        _status_html("Sorted documents by name (A → Z).", tone="ok"),
    )


def clear_all():
    return (
        None,
        [],
        [],
        build_docs_summary([]),
        None,
        "",
        None,
        RESULT_EMPTY_HTML,
    )


def _result_success_html(filename: str, doc_count: int, page_count: int, size_bytes: int) -> str:
    doc_word = "document" if doc_count == 1 else "documents"
    page_word = "page" if page_count == 1 else "pages"
    return (
        '<div class="pc-success">'
        '<div class="pc-success-title">✓ Merge complete</div>'
        f'<div class="pc-success-body"><strong>{html_lib.escape(filename)}</strong><br>'
        f"{doc_count} {doc_word} · {page_count} {page_word} · {format_size(size_bytes)}</div>"
        "</div>"
    )


def _run_merge(
    state: list[dict[str, Any]] | None,
    output_name: str | None,
    page_size: str | None,
    progress: Any,
) -> tuple[str, str]:
    docs = state or []
    if not docs:
        raise InputValidationError("Please upload at least one image or PDF first.")
    if page_size not in PAGE_SIZE_CHOICES:
        page_size = PAGE_SIZE_ORIGINAL

    entries: list[dict[str, Any]] = []
    planned_pages = 0
    total_size = 0
    for doc in docs:
        if doc.get("error"):
            if doc.get("include"):
                raise InputValidationError(str(doc["error"]))
            continue
        if not doc.get("include", True):
            continue
        path_value = doc.get("path")
        if not path_value:
            raise InputValidationError(
                "One of the uploaded files is no longer available. Please upload it again."
            )
        path = Path(str(path_value))
        info = inspect_document(path, confine=True, scan=False)
        total_size += int(info["size"])
        if total_size > MAX_TOTAL_UPLOAD_BYTES:
            raise InputValidationError(
                f"Selected files exceed the {format_size(MAX_TOTAL_UPLOAD_BYTES)} total upload limit."
            )
        pages = parse_page_selection(
            doc.get("selection"),
            int(info["pages"]),
            document_name=str(info["name"]),
        )
        if not pages:
            continue
        planned_pages += len(pages)
        if planned_pages > MAX_TOTAL_PAGES:
            raise InputValidationError(
                f"The selection exceeds the limit of {MAX_TOTAL_PAGES} total pages. "
                "Reduce the selected pages."
            )
        entries.append(
            {
                "path": path,
                "name": str(info["name"]),
                "kind": str(info["kind"]),
                "pages": pages,
            }
        )
    if not entries:
        raise InputValidationError(
            "No pages selected. Include at least one document with one or more pages."
        )

    output_filename = sanitize_pdf_filename(output_name)
    output_root = _gradio_temp_dir() / "outputs"
    output_root.mkdir(parents=True, exist_ok=True)
    output_dir = Path(tempfile.mkdtemp(prefix="pdf-converter-out-", dir=output_root))
    output_path = output_dir / output_filename
    try:
        stats = merge_selected_pages(entries, output_path, page_size, progress=progress)
    except Exception:
        shutil.rmtree(output_dir, ignore_errors=True)
        raise
    return (
        str(output_path),
        _result_success_html(output_filename, len(entries), int(stats["pages"]), int(stats["size"])),
    )


def merge_documents_handler(
    state: list[dict[str, Any]] | None,
    output_name: str | None,
    page_size: str | None,
    progress: gr.Progress = gr.Progress(),
):
    try:
        return _run_merge(state, output_name, page_size, progress)
    except InputValidationError as exc:
        raise gr.Error(str(exc), duration=10)
    except gr.Error:
        raise
    except Exception:
        logger.exception("Unexpected error during merge")
        raise gr.Error(
            "Something went wrong while creating your PDF. Please try again or use different files.",
            duration=10,
        )


# ---------------------------------------------------------------------------
# Interface content, styles and layout
# ---------------------------------------------------------------------------

HELP_JS = """
const openBtn = element.querySelector('[data-pc-help-open]');
const dialog = element.querySelector('[data-pc-help-dialog]');
const closeBtn = element.querySelector('[data-pc-help-close]');
if (openBtn && dialog) {
  openBtn.addEventListener('click', () => {
    if (dialog.showModal) { dialog.showModal(); } else { dialog.setAttribute('open', ''); }
  });
}
if (closeBtn && dialog) {
  closeBtn.addEventListener('click', () => {
    if (dialog.close) { dialog.close(); } else { dialog.removeAttribute('open'); }
  });
}
if (dialog) {
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog) {
      if (dialog.close) { dialog.close(); } else { dialog.removeAttribute('open'); }
    }
  });
  dialog.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      if (dialog.close) { dialog.close(); } else { dialog.removeAttribute('open'); }
    }
  });
}
const tabs = element.querySelectorAll('[data-pc-tab]');
tabs.forEach((tab) => {
  tab.addEventListener('click', () => {
    const target = tab.getAttribute('data-pc-tab');
    tabs.forEach((item) => item.classList.toggle('is-active', item === tab));
    element.querySelectorAll('[data-pc-panel]').forEach((panel) => {
      panel.style.display = panel.getAttribute('data-pc-panel') === target ? 'block' : 'none';
    });
  });
});
"""

RESULT_EMPTY_HTML = (
    '<div class="pc-result-empty">Your merged PDF will appear here.<br>'
    "<span>Click <strong>Merge into PDF</strong> once your documents are arranged.</span></div>"
)

PAGE_HINT_HTML = (
    '<div class="pc-hint"><strong>Select pages syntax:</strong> '
    "<code>all</code> (default) · <code>1-3</code> · <code>1,4,6-8</code> · "
    "<code>8-1</code> (reverse) · <code>none</code>. "
    "Click a row to select it, then move it with ↑ / ↓ or drag files in the upload box.</div>"
)

FOOTER_HTML = """
<div class="pc-footer">
  Made by <strong>KameniAlexNea</strong> ·
  <a href="https://github.com/KameniAlexNea/pdf-converter" target="_blank" rel="noopener noreferrer">
    github.com/KameniAlexNea/pdf-converter
  </a>
</div>
"""

APP_CSS = """
body {
  background-color: var(--background-fill-secondary);
  background-image:
    radial-gradient(900px 420px at 6% -6%, rgba(99, 102, 241, 0.18), transparent 62%),
    radial-gradient(820px 420px at 98% -4%, rgba(14, 165, 233, 0.15), transparent 60%);
  background-attachment: fixed;
}

.gradio-container {
  max-width: 1240px !important;
  margin: 0 auto !important;
  padding: 22px 18px 30px !important;
  background: transparent !important;
}

.pc-hero {
  position: relative;
  overflow: hidden;
  border-radius: 22px;
  padding: 30px 34px 28px;
  color: #fff;
  background:
    radial-gradient(520px 220px at 92% 10%, rgba(255, 255, 255, 0.18), transparent 70%),
    linear-gradient(128deg, #4338ca 0%, #6d28d9 48%, #0284c7 100%);
  box-shadow: 0 24px 48px -26px rgba(67, 56, 202, 0.75);
  margin-bottom: 18px;
}
.pc-hero h1 {
  margin: 6px 0 8px !important;
  font-size: 2.05rem !important;
  line-height: 1.15 !important;
  font-weight: 800 !important;
  letter-spacing: -0.02em;
  color: #fff !important;
}
.pc-hero-kicker {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.78rem;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  opacity: 0.9;
}
.pc-hero-sub {
  margin: 0;
  max-width: 640px;
  font-size: 0.98rem;
  line-height: 1.55;
  color: rgba(255, 255, 255, 0.92) !important;
}
.pc-hero-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 16px;
}
.pc-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 12px;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 600;
  background: rgba(255, 255, 255, 0.16);
  border: 1px solid rgba(255, 255, 255, 0.28);
  backdrop-filter: blur(4px);
}

.pc-layout { align-items: flex-start; gap: 28px !important; }
.pc-col { gap: 26px !important; }

/* Sections sit directly on the page — no outer card border or background */
.pc-card {
  background: transparent !important;
  border: none !important;
  border-radius: 0 !important;
  box-shadow: none !important;
  padding: 0 !important;
  gap: 10px !important;
}
.pc-card .styler {
  background: transparent !important;
}

.pc-step {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin: 0 0 2px;
}
.pc-step-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: 9px;
  background: linear-gradient(135deg, #4f46e5, #7c3aed);
  color: #fff;
  font-size: 0.8rem;
  font-weight: 800;
  box-shadow: 0 6px 14px -6px rgba(79, 70, 229, 0.65);
  flex: none;
}
.pc-step-title { font-size: 1.02rem; font-weight: 700; color: var(--body-text-color); }
.pc-step-sub { font-size: 0.84rem; color: var(--body-text-color-subdued); }

.pc-upload {
  border: 2px dashed rgba(99, 102, 241, 0.45) !important;
  border-radius: 14px !important;
  background: var(--background-fill-secondary) !important;
}
.pc-upload:hover { border-color: rgba(99, 102, 241, 0.85) !important; }

.pc-table { border-radius: 14px !important; overflow: hidden; }
.pc-toolbar { gap: 8px !important; }
.pc-toolbar button { flex: 1 1 0; min-width: 110px; }

.pc-hint {
  font-size: 0.82rem;
  color: var(--body-text-color-subdued);
  line-height: 1.5;
}
.pc-hint code {
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--background-fill-secondary);
  border: 1px solid var(--border-color-primary);
  font-size: 0.78rem;
}

.pc-status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 8px 12px;
  border-radius: 11px;
  background: var(--background-fill-secondary);
  border: 1px solid var(--border-color-primary);
  font-size: 0.86rem;
  color: var(--body-text-color-subdued);
  line-height: 1.45;
}
.pc-status strong { color: var(--body-text-color); }

.pc-warning {
  margin-top: 8px;
  padding: 10px 12px;
  border-radius: 11px;
  background: rgba(245, 158, 11, 0.12);
  border: 1px solid rgba(245, 158, 11, 0.4);
  color: #b45309;
  font-size: 0.84rem;
}
.dark .pc-warning { color: #fcd34d; }
.pc-warning ul { margin: 6px 0 0; padding-left: 18px; }

.pc-note {
  padding: 8px 12px;
  border-radius: 10px;
  font-size: 0.84rem;
  color: var(--body-text-color-subdued);
  background: var(--background-fill-secondary);
  border: 1px solid var(--border-color-primary);
  line-height: 1.45;
}
.pc-note-warn {
  background: rgba(245, 158, 11, 0.12);
  border-color: rgba(245, 158, 11, 0.4);
  color: #b45309;
}
.dark .pc-note-warn { color: #fcd34d; }
.pc-note-ok {
  background: rgba(16, 185, 129, 0.12);
  border-color: rgba(16, 185, 129, 0.4);
  color: #047857;
}
.dark .pc-note-ok { color: #6ee7b7; }

.pc-actions { gap: 10px !important; }
.pc-merge-btn {
  flex: 2 1 0;
  background: linear-gradient(135deg, #4f46e5, #7c3aed) !important;
  border: none !important;
  color: #fff !important;
  font-weight: 700 !important;
  box-shadow: 0 14px 26px -14px rgba(79, 70, 229, 0.7) !important;
}
.pc-merge-btn:hover { filter: brightness(1.07); }

.pc-result-file { border-radius: 14px !important; }
.pc-result-empty {
  padding: 18px 16px;
  border-radius: 14px;
  border: 2px dashed var(--border-color-primary);
  text-align: center;
  color: var(--body-text-color-subdued);
  font-size: 0.9rem;
  line-height: 1.55;
}
.pc-result-empty span { font-size: 0.82rem; opacity: 0.85; }

.pc-success {
  padding: 14px 16px;
  border-radius: 14px;
  background: rgba(16, 185, 129, 0.12);
  border: 1px solid rgba(16, 185, 129, 0.4);
}
.pc-success-title { font-weight: 800; color: #047857; margin-bottom: 4px; }
.dark .pc-success-title { color: #6ee7b7; }
.pc-success-body { font-size: 0.88rem; color: var(--body-text-color); line-height: 1.5; }

.pc-help-trigger {
  position: absolute;
  top: 20px;
  right: 22px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 14px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.35);
  background: rgba(255, 255, 255, 0.14);
  color: #fff;
  font-size: 0.82rem;
  font-weight: 600;
  cursor: pointer;
  backdrop-filter: blur(4px);
  transition: background 0.15s ease, border-color 0.15s ease;
}
.pc-help-trigger:hover {
  background: rgba(255, 255, 255, 0.24);
  border-color: rgba(255, 255, 255, 0.55);
}
.pc-help-dialog {
  width: min(640px, calc(100vw - 32px));
  max-height: min(78vh, 720px);
  padding: 0;
  border: 1px solid var(--border-color-primary);
  border-radius: 18px;
  background: var(--background-fill-primary);
  color: var(--body-text-color);
  box-shadow: 0 40px 80px -30px rgba(2, 6, 23, 0.65);
  overflow: hidden;
}
.pc-help-dialog::backdrop {
  background: rgba(2, 6, 23, 0.62);
  backdrop-filter: blur(3px);
}
.pc-help-dialog[open] {
  display: flex;
  flex-direction: column;
}
.pc-help-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 20px 12px;
}
.pc-help-title {
  font-size: 1.08rem;
  font-weight: 800;
  color: var(--body-text-color);
}
.pc-help-sub {
  font-size: 0.82rem;
  color: var(--body-text-color-subdued);
  margin-top: 2px;
}
.pc-help-close {
  border: none;
  background: var(--background-fill-secondary);
  color: var(--body-text-color);
  width: 30px;
  height: 30px;
  border-radius: 9px;
  cursor: pointer;
  font-size: 0.85rem;
}
.pc-help-close:hover { filter: brightness(1.1); }
.pc-help-tabs {
  display: flex;
  gap: 6px;
  padding: 0 20px 10px;
  border-bottom: 1px solid var(--border-color-primary);
}
.pc-help-tab {
  border: none;
  background: transparent;
  color: var(--body-text-color-subdued);
  font-size: 0.86rem;
  font-weight: 600;
  padding: 7px 12px;
  border-radius: 10px;
  cursor: pointer;
}
.pc-help-tab:hover {
  background: var(--background-fill-secondary);
  color: var(--body-text-color);
}
.pc-help-tab.is-active {
  background: rgba(99, 102, 241, 0.16);
  color: var(--body-text-color);
}
.pc-help-panel {
  padding: 14px 20px 20px;
  overflow-y: auto;
  font-size: 0.88rem;
  line-height: 1.65;
  color: var(--body-text-color-subdued);
}
.pc-info-list {
  margin: 4px 0 0;
  padding-left: 18px;
  font-size: 0.86rem;
  line-height: 1.65;
  color: var(--body-text-color-subdued);
}
.pc-info-list strong { color: var(--body-text-color); }
.pc-info-title {
  font-size: 0.88rem;
  font-weight: 700;
  color: var(--body-text-color);
  margin: 10px 0 2px;
}
.pc-info-list code {
  padding: 1px 5px;
  border-radius: 6px;
  background: var(--background-fill-secondary);
  border: 1px solid var(--border-color-primary);
  font-size: 0.78rem;
}

.pc-footer {
  margin-top: 22px;
  text-align: center;
  font-size: 0.82rem;
  color: var(--body-text-color-subdued);
  line-height: 1.6;
}
.pc-footer a { color: var(--link-text-color); text-decoration: none; }
.pc-footer a:hover { text-decoration: underline; }

@media (max-width: 760px) {
  .pc-hero { padding: 22px 20px; }
  .pc-hero h1 { font-size: 1.65rem !important; }
  .gradio-container { padding: 12px 10px 24px !important; }
}

@media (max-width: 560px) {
  .pc-help-trigger { position: static; margin-bottom: 10px; }
}
"""


def _build_app_icon() -> Path | None:
    """Generate the app favicon at runtime so it works in the single-file container."""
    try:
        icon_dir = Path(tempfile.gettempdir()) / "pdf-converter-assets"
        icon_dir.mkdir(parents=True, exist_ok=True)
        icon_path = icon_dir / "favicon.png"
        if icon_path.exists():
            return icon_path

        size = 256
        grad_size = 64
        gradient = Image.new("RGB", (grad_size, grad_size))
        pixels = gradient.load()
        colors = ((67, 56, 202), (109, 40, 217), (2, 132, 199))
        for y in range(grad_size):
            for x in range(grad_size):
                t = (x + y) / (2 * (grad_size - 1))
                if t < 0.5:
                    u = t / 0.5
                    start, end = colors[0], colors[1]
                else:
                    u = (t - 0.5) / 0.5
                    start, end = colors[1], colors[2]
                pixels[x, y] = tuple(int(start[i] + (end[i] - start[i]) * u) for i in range(3))
        gradient = gradient.resize((size, size), Image.Resampling.BICUBIC)

        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle((8, 8, size - 8, size - 8), radius=56, fill=255)
        canvas.paste(gradient, (0, 0), mask)

        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((98, 46, 190, 194), radius=14, fill=(224, 231, 255, 235))
        draw.rounded_rectangle((68, 64, 160, 212), radius=14, fill=(255, 255, 255, 255))
        draw.polygon([(134, 64), (160, 64), (160, 90)], fill=(199, 210, 254, 255))
        draw.rounded_rectangle((86, 116, 142, 126), radius=5, fill=(79, 70, 229, 255))
        draw.rounded_rectangle((86, 140, 142, 150), radius=5, fill=(124, 58, 237, 255))
        draw.rounded_rectangle((86, 164, 124, 174), radius=5, fill=(14, 165, 233, 255))
        canvas.save(icon_path, format="PNG")
        return icon_path
    except Exception as exc:
        logger.warning("Could not generate favicon: %s", exc)
        return None


def _hero_html() -> str:
    return f"""
<div class="pc-hero">
  <button type="button" class="pc-help-trigger" data-pc-help-open>📖 Help &amp; security</button>
  <div class="pc-hero-kicker">🌐 Online PDF toolkit</div>
  <h1>PDF Converter</h1>
  <p class="pc-hero-sub">
    Combine images and PDFs into a single document. Reorder files, pick exactly which
    pages to include from each document, and download one clean PDF.
  </p>
  <div class="pc-hero-badges">
    <span class="pc-badge">🔒 Processed on this server</span>
    <span class="pc-badge">🔀 Reorder documents</span>
    <span class="pc-badge">📑 Select pages per document</span>
  </div>
</div>
<dialog class="pc-help-dialog" data-pc-help-dialog aria-label="Help and security information">
  <div class="pc-help-head">
    <div>
      <div class="pc-help-title">Help &amp; security</div>
      <div class="pc-help-sub">Page selection syntax, limits and protections</div>
    </div>
    <button type="button" class="pc-help-close" data-pc-help-close aria-label="Close">✕</button>
  </div>
  <div class="pc-help-tabs" role="tablist">
    <button type="button" class="pc-help-tab is-active" data-pc-tab="examples">Page selection</button>
    <button type="button" class="pc-help-tab" data-pc-tab="security">Privacy &amp; security</button>
  </div>
  <div class="pc-help-panel" data-pc-panel="examples">{_page_examples_html()}</div>
  <div class="pc-help-panel" data-pc-panel="security" style="display:none">{_security_html()}</div>
</dialog>
"""


def _step_html(number: int, title: str, subtitle: str = "") -> str:
    sub = f'<span class="pc-step-sub">{html_lib.escape(subtitle)}</span>' if subtitle else ""
    return (
        f'<div class="pc-step"><span class="pc-step-num">{number}</span>'
        f'<span class="pc-step-title">{html_lib.escape(title)}</span>{sub}</div>'
    )


def _page_examples_html() -> str:
    return (
        '<div class="pc-info-title">Per-document page selection</div>'
        '<ul class="pc-info-list">'
        "<li><code>all</code> — include every page (default)</li>"
        "<li><code>1-3</code> — pages 1 through 3</li>"
        "<li><code>1,4,6-8</code> — mix single pages and ranges, in that order</li>"
        "<li><code>8-1</code> — ranges work backwards to reverse pages</li>"
        "<li><code>none</code> — skip the document (or untick <strong>Include</strong>)</li>"
        "</ul>"
        '<div class="pc-info-title">How ordering works</div>'
        '<ul class="pc-info-list">'
        "<li>Drag files in the upload box, or select a table row and use "
        "<strong>↑ Move up</strong> / <strong>↓ Move down</strong>.</li>"
        "<li>Documents merge from top to bottom; selected pages keep the order you list them.</li>"
        "</ul>"
    )


def _security_html() -> str:
    scanner = _find_clamav()
    if scanner:
        malware_line = (
            f"<strong>Malware scanning:</strong> ClamAV detected "
            f"(<code>{html_lib.escape(Path(scanner).name)}</code>) — uploads are scanned before processing."
        )
    else:
        malware_line = (
            "<strong>Malware scanning:</strong> ClamAV is not installed on this host, so files are "
            "validated structurally and parsed with safe readers only (uploaded content is never executed)."
        )
    api_state = "enabled" if ALLOW_PUBLIC_API else "disabled"
    return (
        '<div class="pc-info-title">Protections in place</div>'
        '<ul class="pc-info-list">'
        "<li>File types are verified by <strong>content signature</strong>, not just the extension.</li>"
        "<li>Uploads are confined to an isolated temp folder, use sanitized names, and are purged automatically.</li>"
        "<li>Images are guarded against <strong>decompression bombs</strong>; corrupt files are rejected.</li>"
        "<li>Password-protected PDFs are rejected and PDF parsing errors are handled safely.</li>"
        f"<li>{malware_line}</li>"
        f"<li>Server-side error details are hidden from the browser; the programmatic API is {api_state}.</li>"
        "</ul>"
        '<div class="pc-info-title">Current limits</div>'
        '<ul class="pc-info-list">'
        f"<li>Maximum <strong>{MAX_UPLOAD_FILES}</strong> files per merge</li>"
        f"<li>Maximum <strong>{format_size(MAX_FILE_SIZE_BYTES)}</strong> per file and "
        f"<strong>{format_size(MAX_TOTAL_UPLOAD_BYTES)}</strong> total</li>"
        f"<li>Maximum <strong>{MAX_PDF_PAGES}</strong> pages per PDF and "
        f"<strong>{MAX_TOTAL_PAGES}</strong> merged pages</li>"
        f"<li>Images up to <strong>{MAX_IMAGE_PIXELS:,}</strong> pixels and "
        f"<strong>{MAX_IMAGE_DIMENSION:,} px</strong> per side</li>"
        f"<li>Output PDF capped at <strong>{format_size(MAX_OUTPUT_BYTES)}</strong></li>"
        "</ul>"
    )


def build_interface() -> gr.Blocks:
    api_name = None if ALLOW_PUBLIC_API else False

    with gr.Blocks(
        title="PDF Converter",
        fill_width=True,
        delete_cache=(60, 3600),
    ) as demo:
        docs_state = gr.State([])
        selected_row_state = gr.State(None)

        gr.HTML(
            _hero_html(),
            js_on_load=HELP_JS,
            apply_default_css=False,
            padding=False,
        )

        with gr.Row(elem_classes="pc-layout"):
            with gr.Column(scale=7, min_width=420, elem_classes="pc-col"):
                with gr.Group(elem_classes="pc-card"):
                    gr.HTML(
                        _step_html(1, "Upload your files", "Images and PDFs — drop them or click to browse"),
                        apply_default_css=False,
                        padding=False,
                    )
                    files_input = gr.File(
                        label="Upload images and PDFs",
                        file_count="multiple",
                        file_types=[
                            ".png",
                            ".jpg",
                            ".jpeg",
                            ".bmp",
                            ".gif",
                            ".tif",
                            ".tiff",
                            ".webp",
                            ".pdf",
                        ],
                        type="filepath",
                        allow_reordering=True,
                        height=200,
                        elem_classes="pc-upload",
                    )
                    gr.HTML(
                        f'<div class="pc-hint">Supported: PDF, PNG, JPG, JPEG, BMP, GIF, TIFF, WEBP · '
                        f"up to {MAX_UPLOAD_FILES} files · {format_size(MAX_FILE_SIZE_BYTES)} per file</div>",
                        apply_default_css=False,
                        padding=False,
                    )

                with gr.Group(elem_classes="pc-card"):
                    gr.HTML(
                        _step_html(2, "Arrange order & select pages", "Table order = merge order"),
                        apply_default_css=False,
                        padding=False,
                    )
                    documents_table = gr.Dataframe(
                        value=[],
                        headers=["Include", "Document", "Type", "Pages", "Select pages"],
                        datatype=["bool", "str", "str", "str", "str"],
                        static_columns=[1, 2, 3],
                        interactive=True,
                        label="Documents",
                        show_label=False,
                        max_height=320,
                        column_widths=["10%", "36%", "12%", "10%", "32%"],
                        elem_classes="pc-table",
                    )
                    with gr.Row(elem_classes="pc-toolbar"):
                        move_up_btn = gr.Button("↑ Move up", size="sm", variant="secondary")
                        move_down_btn = gr.Button("↓ Move down", size="sm", variant="secondary")
                        sort_btn = gr.Button("Sort A → Z", size="sm", variant="secondary")
                    docs_summary = gr.HTML(
                        build_docs_summary([]),
                        apply_default_css=False,
                        padding=False,
                    )
                    row_status = gr.HTML("", apply_default_css=False, padding=False)
                    gr.HTML(PAGE_HINT_HTML, apply_default_css=False, padding=False)

                with gr.Group(elem_classes="pc-card"):
                    gr.HTML(_step_html(3, "Output & merge"), apply_default_css=False, padding=False)
                    with gr.Row():
                        output_name = gr.Textbox(
                            label="Output filename",
                            value="merged_document.pdf",
                            placeholder="merged_document.pdf",
                            info="Only the file name is used; paths are ignored.",
                        )
                        page_size = gr.Dropdown(
                            label="Image page size",
                            choices=PAGE_SIZE_CHOICES,
                            value=PAGE_SIZE_ORIGINAL,
                            info="Applies to images. PDFs keep their original page size.",
                        )
                    with gr.Row(elem_classes="pc-actions"):
                        merge_btn = gr.Button(
                            "Merge into PDF",
                            variant="primary",
                            size="lg",
                            elem_classes="pc-merge-btn",
                        )
                        clear_btn = gr.Button("Clear all", variant="secondary", size="lg")

            with gr.Column(scale=5, min_width=320, elem_classes="pc-col"):
                with gr.Group(elem_classes="pc-card"):
                    gr.HTML(_step_html(4, "Download result"), apply_default_css=False, padding=False)
                    result_file = gr.File(
                        label="Merged PDF",
                        interactive=False,
                        elem_classes="pc-result-file",
                    )
                    result_summary = gr.HTML(
                        RESULT_EMPTY_HTML,
                        apply_default_css=False,
                        padding=False,
                    )

        gr.HTML(FOOTER_HTML, apply_default_css=False, padding=False)

        files_input.change(
            fn=on_files_change,
            inputs=[files_input, docs_state],
            outputs=[docs_state, documents_table, docs_summary, selected_row_state, row_status],
            show_progress="hidden",
            api_name=api_name,
        )
        documents_table.input(
            fn=on_table_input,
            inputs=[documents_table, docs_state],
            outputs=[docs_state, docs_summary, row_status],
            show_progress="hidden",
            api_name=api_name,
        )
        documents_table.select(
            fn=on_table_select,
            inputs=[docs_state, selected_row_state],
            outputs=[selected_row_state, row_status],
            show_progress="hidden",
            api_name=api_name,
        )
        move_up_btn.click(
            fn=move_selected_up,
            inputs=[docs_state, selected_row_state],
            outputs=[docs_state, documents_table, files_input, docs_summary, selected_row_state, row_status],
            show_progress="hidden",
            api_name=api_name,
        )
        move_down_btn.click(
            fn=move_selected_down,
            inputs=[docs_state, selected_row_state],
            outputs=[docs_state, documents_table, files_input, docs_summary, selected_row_state, row_status],
            show_progress="hidden",
            api_name=api_name,
        )
        sort_btn.click(
            fn=sort_by_name,
            inputs=[docs_state],
            outputs=[docs_state, documents_table, files_input, docs_summary, selected_row_state, row_status],
            show_progress="hidden",
            api_name=api_name,
        )
        merge_btn.click(
            fn=merge_documents_handler,
            inputs=[docs_state, output_name, page_size],
            outputs=[result_file, result_summary],
            api_name=api_name,
        )
        clear_btn.click(
            fn=clear_all,
            inputs=None,
            outputs=[
                files_input,
                docs_state,
                documents_table,
                docs_summary,
                selected_row_state,
                row_status,
                result_file,
                result_summary,
            ],
            show_progress="hidden",
            api_name=api_name,
        )

    return demo


def launch_gradio_interface() -> int:
    theme = gr.themes.Soft(
        primary_hue="indigo",
        secondary_hue="violet",
        neutral_hue="slate",
    )
    demo = build_interface()
    demo.queue(
        max_size=20,
        default_concurrency_limit=2,
        api_open=ALLOW_PUBLIC_API,
    )
    favicon_path = _build_app_icon()
    demo.launch(
        server_name=GRADIO_SERVER_NAME,
        server_port=GRADIO_SERVER_PORT,
        max_file_size=MAX_UPLOAD_FILE_SIZE,
        show_error=False,
        footer_links=["settings", "gradio"],
        theme=theme,
        css=APP_CSS,
        favicon_path=str(favicon_path) if favicon_path else None,
    )
    return 0


def run_cli(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Merge images and PDF files into one PDF. "
            "By default (no input paths), this script launches the Gradio app."
        ),
    )
    parser.add_argument(
        "inputs",
        nargs="*",
        type=Path,
        help="Either one folder path to scan, or one/more files to merge in the given order.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("merged_document.pdf"),
        help="Destination PDF path. Relative paths are resolved against the current working directory.",
    )
    parser.add_argument(
        "--gradio",
        action="store_true",
        help="Launch the Gradio web app explicitly.",
    )
    args = parser.parse_args(argv)

    if args.gradio or not args.inputs:
        return launch_gradio_interface()

    try:
        output = merge_paths(args.inputs, args.output)
    except (FileNotFoundError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    print(f"Merged document created at: {output}")
    return 0


if __name__ == "__main__":
    if sys.argv[1:]:
        sys.exit(run_cli(sys.argv[1:]))
    sys.exit(launch_gradio_interface())
