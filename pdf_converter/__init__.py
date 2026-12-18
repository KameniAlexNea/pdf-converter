"""PDF Converter: convert images to PDF, select pages, and merge documents."""

from typing import Any

from .config import (
    ALLOW_PUBLIC_API,
    ANTIVIRUS_MODE,
    GRADIO_SERVER_NAME,
    GRADIO_SERVER_PORT,
    IMAGE_DPI,
    MAX_FILE_SIZE_BYTES,
    MAX_IMAGE_DIMENSION,
    MAX_IMAGE_PIXELS,
    MAX_OUTPUT_BYTES,
    MAX_PDF_PAGES,
    MAX_TOTAL_PAGES,
    MAX_TOTAL_UPLOAD_BYTES,
    MAX_UPLOAD_FILES,
    MAX_UPLOAD_FILE_SIZE,
    PAGE_SIZE_A4,
    PAGE_SIZE_CHOICES,
    PAGE_SIZE_LETTER,
    PAGE_SIZE_ORIGINAL,
    SUPPORTED_DOCUMENT_EXTENSIONS,
    SUPPORTED_IMAGE_EXTENSIONS,
    format_size,
    gradio_temp_dir,
    logger,
)
from .conversion import (
    collect_documents,
    convert_image_to_pdf,
    merge_paths,
    merge_pdf_files,
    merge_selected_pages,
    parse_page_selection,
    scan_folder_and_merge,
)
from .errors import InputValidationError
from .security import (
    inspect_document,
    probe_image,
    probe_pdf_page_count,
    sanitize_filename,
    sanitize_pdf_filename,
    scan_for_malware,
    sniff_document_type,
)

__all__ = [
    "ALLOW_PUBLIC_API",
    "ANTIVIRUS_MODE",
    "GRADIO_SERVER_NAME",
    "GRADIO_SERVER_PORT",
    "IMAGE_DPI",
    "MAX_FILE_SIZE_BYTES",
    "MAX_IMAGE_DIMENSION",
    "MAX_IMAGE_PIXELS",
    "MAX_OUTPUT_BYTES",
    "MAX_PDF_PAGES",
    "MAX_TOTAL_PAGES",
    "MAX_TOTAL_UPLOAD_BYTES",
    "MAX_UPLOAD_FILES",
    "MAX_UPLOAD_FILE_SIZE",
    "PAGE_SIZE_A4",
    "PAGE_SIZE_CHOICES",
    "PAGE_SIZE_LETTER",
    "PAGE_SIZE_ORIGINAL",
    "SUPPORTED_DOCUMENT_EXTENSIONS",
    "SUPPORTED_IMAGE_EXTENSIONS",
    "InputValidationError",
    "build_parser",
    "collect_documents",
    "convert_image_to_pdf",
    "format_size",
    "gradio_temp_dir",
    "inspect_document",
    "logger",
    "main",
    "merge_paths",
    "merge_pdf_files",
    "merge_selected_pages",
    "parse_page_selection",
    "probe_image",
    "probe_pdf_page_count",
    "run_cli",
    "sanitize_filename",
    "sanitize_pdf_filename",
    "scan_for_malware",
    "scan_folder_and_merge",
    "sniff_document_type",
]

_LAZY_CLI_EXPORTS = {"build_parser", "main", "run_cli"}


def __getattr__(name: str) -> Any:
    if name in _LAZY_CLI_EXPORTS:
        from . import cli

        return getattr(cli, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
