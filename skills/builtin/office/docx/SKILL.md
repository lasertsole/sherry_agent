---
name: docx
description: Create and read Word DOCX documents with the docx skill scripts; use for Word deliverables, reports, and document edits.
when_to_use: "When the user asks to create, read, or edit a Word .docx document or a report/brief in Word format."
when_not_to_use: "For plain Markdown/notes; for spreadsheets use xlsx; for slides use pptx; for PDF use pdf."
---

# DOCX

Use the bundled scripts from this skill directory (or run them with the
workspace output path):

- Create a document with a title and paragraphs:
  `python scripts/create_docx.py --output <file.docx> --title "<Title>" --paragraph "<text>"`
  (repeat `--paragraph`; `--from-text` reads paragraphs from a UTF-8 text file).
- Read a document:
  `python scripts/read_docx.py <file.docx> [--contains TEXT]`

The output is a valid OOXML DOCX; keep edits inside the workspace and verify
the resulting file with `read_docx.py` before reporting completion. See
`references/ooxml-minimal.md` for the package layout when a tool needs to
inspect or repair the ZIP.
