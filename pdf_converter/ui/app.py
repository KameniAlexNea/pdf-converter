import gradio as gr

from ..config import (
    ALLOW_PUBLIC_API,
    GRADIO_SERVER_NAME,
    GRADIO_SERVER_PORT,
    MAX_FILE_SIZE_BYTES,
    MAX_UPLOAD_FILES,
    MAX_UPLOAD_FILE_SIZE,
    PAGE_SIZE_CHOICES,
    PAGE_SIZE_ORIGINAL,
    format_size,
)
from .content import (
    APP_CSS,
    FOOTER_HTML,
    HELP_JS,
    PAGE_HINT_HTML,
    RESULT_EMPTY_HTML,
    _build_app_icon,
    _hero_html,
    _step_html,
)
from .handlers import (
    build_docs_summary,
    clear_all,
    merge_documents_handler,
    move_selected_down,
    move_selected_up,
    on_files_change,
    on_table_input,
    on_table_select,
    sort_by_name,
)

# ---------------------------------------------------------------------------
# Interface content, styles and layout
# ---------------------------------------------------------------------------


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
