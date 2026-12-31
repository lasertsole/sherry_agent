# Minimal XLSX layout

XLSX is a ZIP with `[Content_Types].xml`, `_rels/.rels`, `xl/workbook.xml`,
`xl/_rels/workbook.xml.rels`, and `xl/worksheets/sheet1.xml`. Cells under
`sheetData` use `r="A1"`; inline strings use `t="inlineStr"` with `<is><t>text</t></is>`.
