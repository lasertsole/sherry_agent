---
name: pptx
description: Create and inspect PowerPoint PPTX decks with the pptx skill scripts; use for slides, pitch decks, and presentation exports.
when_to_use: "When the user asks to create, read, or edit a PowerPoint .pptx deck, slides, or a presentation."
when_not_to_use: "For Word documents use docx; for spreadsheets use xlsx; for PDF reports use pdf."
---

# PPTX

Run the bundled scripts from this skill directory:

- Create a slide deck: `python scripts/create_pptx.py --output <file.pptx> --title "<Title>" --bullet "<text>"` (repeat `--bullet`).
  The script builds a flat ODP source and converts it with LibreOffice (`soffice --headless --convert-to pptx`).
- Inspect a deck: `python scripts/read_pptx.py <file.pptx>` prints slide text (parses `ppt/slides/slide*.xml`).

Verify the saved `ppt/slides` content with `read_pptx.py`; if LibreOffice is
not installed, report the missing `soffice` dependency instead of fabricating a
corrupt file.
