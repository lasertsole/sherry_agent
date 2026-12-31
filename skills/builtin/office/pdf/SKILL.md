---
name: pdf
description: Create and inspect PDF reports with the pdf skill scripts; use for PDF deliverables, summaries, and printable office documents.
when_to_use: "When the user asks to create, read, or edit a PDF report, invoice, or printable document."
when_not_to_use: "For editable Word documents use docx; for spreadsheets use xlsx; for slides use pptx."
---

# PDF

Run the bundled scripts from this skill directory:

- Create a text PDF: `python scripts/create_pdf.py --output <file.pdf> --title "<Title>" --line "<text>"` (repeat `--line`).
- Extract text: `python scripts/extract_pdf_text.py <file.pdf> [--contains TEXT]`

Verify the generated artifact with `extract_pdf_text.py`; the minimal writer
uses an uncompressed PDF content stream so text checks work without extra
libraries.
