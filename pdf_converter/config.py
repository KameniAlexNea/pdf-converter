import logging
import os
import re
import tempfile
from pathlib import Path

from PIL import Image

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


def gradio_temp_dir() -> Path:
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
