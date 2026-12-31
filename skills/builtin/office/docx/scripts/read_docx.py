#!/usr/bin/env python3
"""Extract text from a DOCX file; optionally assert a substring."""

from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path


def extract_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode("utf-8", "replace")
    paragraphs = re.findall(r"<w:p[^>]*>(.*?)</w:p>", xml, flags=re.DOTALL)
    out: list[str] = []
    for paragraph in paragraphs:
        out.append("".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", paragraph, flags=re.DOTALL)))
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read a DOCX file")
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
