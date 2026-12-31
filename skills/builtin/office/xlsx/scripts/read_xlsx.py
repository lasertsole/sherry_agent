#!/usr/bin/env python3
"""Read cell values from a minimal XLSX workbook."""

from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path


def extract_cells(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("xl/worksheets/sheet1.xml").decode("utf-8", "replace")
    cells: dict[str, str] = {}
    for ref, body in re.findall(r'<c r="([A-Z]+[0-9]+)"[^>]*>(.*?)</c>', xml, flags=re.DOTALL):
        inline = re.search(r"<t[^>]*>(.*?)</t>", body, flags=re.DOTALL)
        value = re.search(r"<v>(.*?)</v>", body, flags=re.DOTALL)
        cells[ref] = inline.group(1) if inline else (value.group(1) if value else "")
    return cells


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read an XLSX workbook")
    parser.add_argument("path")
    parser.add_argument("--contains", default="")
    args = parser.parse_args(argv)
    cells = extract_cells(Path(args.path))
    text = "\n".join(f"{ref}={value}" for ref, value in sorted(cells.items()))
    print(text)
    if args.contains and args.contains not in text:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
