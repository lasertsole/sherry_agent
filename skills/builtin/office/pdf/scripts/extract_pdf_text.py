#!/usr/bin/env python3
"""Extract literal text operators from a simple PDF file."""

from __future__ import annotations

import argparse
import re
from pathlib import Path


def extract_text(path: Path) -> str:
    raw = path.read_bytes().decode("latin-1", "replace")
    runs = re.findall(r"\((.*?)\)\s*Tj", raw)
    return "\n".join(
        run.replace(r"\(", "(").replace(r"\)", ")").replace("\\\\", "\\") for run in runs
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract text from a PDF")
    parser.add_argument("path")
    parser.add_argument("--contains", default="")
    args = parser.parse_args(argv)
    text = extract_text(Path(args.path))
    print(text)
    if args.contains and args.contains not in text:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
