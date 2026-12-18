# PDF Converter

A small Python utility that scans a folder for images and PDF files, converts supported image files to PDF, and merges everything into a single PDF document.

## Features

- Scans a target folder for supported image types and existing PDFs
- Converts common image formats such as PNG, JPG, JPEG, BMP, GIF, TIFF, and WebP to PDF
- Merges all input files into one output PDF in filename order
- Keeps the generated temporary files cleanly isolated while processing
- Provides a reusable Python package, a Gradio web UI, and a dedicated command-line interface

## Supported input files

- PDF: `.pdf`
- Images: `.png`, `.jpg`, `.jpeg`, `.bmp`, `.gif`, `.tif`, `.tiff`, `.webp`

## Installation

1. Clone the repository.
2. Create and activate a virtual environment if desired.
3. Install the required dependencies:

```bash
uv sync
```

## Usage

### Gradio web UI

Launch the interface with no input paths:

```bash
python app.py
```

### Command-line interface

The CLI is implemented in `pdf_converter/cli.py` and can be run directly:

```bash
python -m pdf_converter.cli /path/to/folder -o /path/to/output.pdf
python -m pdf_converter.cli page1.png page2.jpg existing.pdf -o merged.pdf
```

The [app.py](./app.py) entry point remains available as a backwards-compatible wrapper:

```bash
python app.py /path/to/folder -o /path/to/output.pdf
```

If `-o` is omitted, the output file defaults to `merged_document.pdf` in the scanned folder
(folder mode) or in the current working directory (file-list mode).

## Example

If a folder contains:

- `page1.png`
- `page2.jpg`
- `existing.pdf`

The script will convert `page1.png` and `page2.jpg` to temporary PDFs, include `existing.pdf`, and merge them into a single PDF document.

## Project layout

- `app.py`: backwards-compatible Gradio + CLI entry point
- `pdf_converter/`: installable Python package
  - `cli.py`: argument parser and command-line entry points
  - `config.py`: environment-driven settings, limits and size formatting
  - `errors.py`: input validation error type
  - `security.py`: upload validation, path confinement, malware scanning and filename sanitization
  - `conversion.py`: page selection parsing, image-to-PDF conversion and PDF merging
  - `ui/`: Gradio interface
    - `app.py`: Blocks layout and server launch
    - `handlers.py`: UI event handlers and merge flow
    - `content.py`: CSS, JavaScript and HTML content

## Running tests

```bash
pytest -q
```
