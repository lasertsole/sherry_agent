---
name: xlsx
description: Create and read Excel XLSX workbooks with the xlsx skill scripts; use for spreadsheets, tables, formulas, and ledger exports.
when_to_use: "When the user asks to create, read, or edit an Excel .xlsx workbook, spreadsheet, table, or ledger."
when_not_to_use: "For Word documents use docx; for slides use pptx; for PDF reports use pdf; for quick CSV only, plain text may suffice."
---

# XLSX

Run the bundled scripts from this skill directory:

- Create a workbook: `python scripts/create_xlsx.py --output <file.xlsx> --sheet Sheet1 --row "A1=Item" --row "B1=Value"`
  (`--row` accepts `A1=value` or `A1=number`; repeat for each cell; `--csv` imports a CSV file).
- Read a workbook: `python scripts/read_xlsx.py <file.xlsx> [--contains TEXT]`

The output is a valid OOXML workbook with inline string cells; use
`read_xlsx.py` to verify the saved artifact.
