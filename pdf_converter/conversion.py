import re
import shutil
import tempfile
import warnings
from pathlib import Path
from typing import Any, Sequence

from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter

from .config import (
    IMAGE_DPI,
    MAX_IMAGE_DIMENSION,
    MAX_IMAGE_PIXELS,
    MAX_OUTPUT_BYTES,
    MAX_TOTAL_PAGES,
    MAX_TOTAL_UPLOAD_BYTES,
    MAX_UPLOAD_FILES,
    PAGE_SIZE_ORIGINAL,
    SUPPORTED_DOCUMENT_EXTENSIONS,
    _PAGE_DIMENSIONS_INCHES,
    format_size,
)
from .errors import InputValidationError
from .security import inspect_document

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
