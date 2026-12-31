# Minimal DOCX layout

A Word document is a ZIP with `[Content_Types].xml`, `_rels/.rels`,
`word/document.xml`, and `word/_rels/document.xml.rels`. Text lives in
`w:p`/`w:r`/`w:t` elements under `w:body`; `create_docx.py` writes the minimal
valid package and `read_docx.py` extracts those text runs.
