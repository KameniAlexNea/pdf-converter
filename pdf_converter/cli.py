import argparse
import sys
from pathlib import Path
from typing import Sequence

from .conversion import merge_paths


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Merge images and PDF files into one PDF.",
    )
    parser.add_argument(
        "inputs",
        nargs="+",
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
    return parser


def run_cli(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        output = merge_paths(args.inputs, args.output)
    except (FileNotFoundError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    print(f"Merged document created at: {output}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run_cli(sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    raise SystemExit(main())
