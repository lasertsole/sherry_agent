#!/usr/bin/env python3
"""Create a minimal valid OOXML .xlsx workbook from cell assignments or CSV."""

from __future__ import annotations

import argparse
import csv
import re
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

_CELL_RE = re.compile(r"^([A-Z]+[0-9]+)=(.*)$")


def _column_index(cell: str) -> int:
    letters = re.match(r"[A-Z]+", cell).group(0)  # type: ignore[union-attr]
    index = 0
    for letter in letters:
        index = index * 26 + ord(letter) - ord("A") + 1
    return index


def _row_number(cell: str) -> int:
    return int(re.search(r"[0-9]+$", cell).group(0))  # type: ignore[union-attr]


def build_xlsx(output: Path, sheet: str, cells: dict[str, str]) -> None:
    rows: dict[int, list[tuple[int, str, str]]] = {}
    for cell, value in cells.items():
        row_num = _row_number(cell)
        rows.setdefault(row_num, []).append((_column_index(cell), cell, value))
    row_xml = []
    for row_num in sorted(rows):
        entries = sorted(rows[row_num])
        cell_xml = []
        for _col, ref, value in entries:
            if re.fullmatch(r"-?\d+(?:\.\d+)?", value.strip()):
                cell_xml.append(f'<c r="{ref}"><v>{value.strip()}</v></c>')
            else:
                cell_xml.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(value)}</t></is></c>')
        row_xml.append(f'<row r="{row_num}">{"".join(cell_xml)}</row>')
    worksheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(row_xml)}</sheetData></worksheet>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{escape(sheet)}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/worksheets/sheet1.xml", worksheet)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a minimal XLSX workbook")
    parser.add_argument("--output", required=True)
    parser.add_argument("--sheet", default="Sheet1")
    parser.add_argument("--row", action="append", default=[], help="A1=value cell assignment")
    parser.add_argument("--csv", default="", help="import a CSV file into columns A, B, ...")
    args = parser.parse_args(argv)
    cells: dict[str, str] = {}
    if args.csv:
        for r_index, row in enumerate(
            csv.reader(Path(args.csv).read_text(encoding="utf-8").splitlines()), 1
        ):
            for c_index, value in enumerate(row):
                col = ""
                n = c_index + 1
                while n:
                    n, rem = divmod(n - 1, 26)
                    col = chr(ord("A") + rem) + col
                cells[f"{col}{r_index}"] = value
    for item in args.row:
        match = _CELL_RE.match(item)
        if not match:
            raise SystemExit(f"invalid --row {item!r}; use A1=value")
        cells[match.group(1)] = match.group(2)
    build_xlsx(Path(args.output), args.sheet, cells)
    print(Path(args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
