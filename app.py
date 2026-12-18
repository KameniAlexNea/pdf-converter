"""Backwards-compatible entry point for PDF Converter.

The implementation lives in the :mod:`pdf_converter` package:

- ``pdf_converter.cli`` – command-line interface (`run_cli`, `main`)
- ``pdf_converter.config`` – environment-driven settings and limits
- ``pdf_converter.security`` – upload validation, malware scanning, path confinement
- ``pdf_converter.conversion`` – image conversion and PDF merging
- ``pdf_converter.ui`` – Gradio interface (content, handlers, layout)
"""


import sys

from pdf_converter.cli import main, run_cli
from pdf_converter.config import (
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
    _PAGE_DIMENSIONS_INCHES,
    _parse_size,
    format_size,
    gradio_temp_dir,
    logger,
)
from pdf_converter.conversion import (
    _entries_from_file_paths,
    _flatten_to_rgb,
    _report_progress,
    collect_documents,
    convert_image_to_pdf,
    merge_paths,
    merge_pdf_files,
    merge_selected_pages,
    parse_page_selection,
    scan_folder_and_merge,
)
from pdf_converter.errors import InputValidationError
from pdf_converter.security import (
    _find_clamav,
    _resolve_input_path,
    _safe_name,
    inspect_document,
    probe_image,
    probe_pdf_page_count,
    sanitize_filename,
    sanitize_pdf_filename,
    scan_for_malware,
    sniff_document_type,
)
from pdf_converter.ui.app import build_interface, launch_gradio_interface
from pdf_converter.ui.content import (
    APP_CSS,
    FOOTER_HTML,
    HELP_JS,
    PAGE_HINT_HTML,
    RESULT_EMPTY_HTML,
    _build_app_icon,
    _hero_html,
    _page_examples_html,
    _security_html,
    _step_html,
)
from pdf_converter.ui.handlers import (
    _coerce_bool,
    _extract_row_index,
    _files_value,
    _normalize_uploaded_files,
    _result_success_html,
    _run_merge,
    _status_html,
    _table_rows,
    build_docs_summary,
    clear_all,
    docs_table_rows,
    merge_documents_handler,
    move_selected,
    move_selected_down,
    move_selected_up,
    on_files_change,
    on_table_input,
    on_table_select,
    sort_by_name,
)

_gradio_temp_dir = gradio_temp_dir

__all__ = [
    "ALLOW_PUBLIC_API",
    "ANTIVIRUS_MODE",
    "APP_CSS",
    "FOOTER_HTML",
    "GRADIO_SERVER_NAME",
    "GRADIO_SERVER_PORT",
    "HELP_JS",
    "IMAGE_DPI",
    "InputValidationError",
    "MAX_FILE_SIZE_BYTES",
    "MAX_IMAGE_DIMENSION",
    "MAX_IMAGE_PIXELS",
    "MAX_OUTPUT_BYTES",
    "MAX_PDF_PAGES",
    "MAX_TOTAL_PAGES",
    "MAX_TOTAL_UPLOAD_BYTES",
    "MAX_UPLOAD_FILES",
    "MAX_UPLOAD_FILE_SIZE",
    "PAGE_HINT_HTML",
    "PAGE_SIZE_A4",
    "PAGE_SIZE_CHOICES",
    "PAGE_SIZE_LETTER",
    "PAGE_SIZE_ORIGINAL",
    "RESULT_EMPTY_HTML",
    "SUPPORTED_DOCUMENT_EXTENSIONS",
    "SUPPORTED_IMAGE_EXTENSIONS",
    "_PAGE_DIMENSIONS_INCHES",
    "_build_app_icon",
    "_coerce_bool",
    "_entries_from_file_paths",
    "_extract_row_index",
    "_files_value",
    "_find_clamav",
    "_flatten_to_rgb",
    "_gradio_temp_dir",
    "_hero_html",
    "_normalize_uploaded_files",
    "_page_examples_html",
    "_parse_size",
    "_report_progress",
    "_resolve_input_path",
    "_result_success_html",
    "_run_merge",
    "_safe_name",
    "_security_html",
    "_status_html",
    "_step_html",
    "_table_rows",
    "build_docs_summary",
    "build_interface",
    "clear_all",
    "collect_documents",
    "convert_image_to_pdf",
    "docs_table_rows",
    "format_size",
    "gradio_temp_dir",
    "inspect_document",
    "launch_gradio_interface",
    "logger",
    "main",
    "merge_documents_handler",
    "merge_paths",
    "merge_pdf_files",
    "merge_selected_pages",
    "move_selected",
    "move_selected_down",
    "move_selected_up",
    "on_files_change",
    "on_table_input",
    "on_table_select",
    "parse_page_selection",
    "probe_image",
    "probe_pdf_page_count",
    "run_cli",
    "sanitize_filename",
    "sanitize_pdf_filename",
    "scan_folder_and_merge",
    "scan_for_malware",
    "sniff_document_type",
    "sort_by_name",
]


if __name__ == "__main__":
    if sys.argv[1:]:
        sys.exit(run_cli(sys.argv[1:]))
    sys.exit(launch_gradio_interface())
