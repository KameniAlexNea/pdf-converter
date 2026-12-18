import html as html_lib
import shutil
import tempfile
from pathlib import Path
from typing import Any

import gradio as gr

from ..config import (
    MAX_TOTAL_PAGES,
    MAX_TOTAL_UPLOAD_BYTES,
    MAX_UPLOAD_FILES,
    PAGE_SIZE_CHOICES,
    PAGE_SIZE_ORIGINAL,
    format_size,
    gradio_temp_dir,
    logger,
)
from ..conversion import merge_selected_pages, parse_page_selection
from ..errors import InputValidationError
from ..security import inspect_document, sanitize_pdf_filename
from .content import RESULT_EMPTY_HTML

# ---------------------------------------------------------------------------
# UI state helpers
# ---------------------------------------------------------------------------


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
    output_root = gradio_temp_dir() / "outputs"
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
