#!/usr/bin/env python3
"""Create a .pptx deck via a flat ODP source and LibreOffice conversion."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a PPTX via LibreOffice")
    parser.add_argument("--output", required=True)
    parser.add_argument("--title", default="Presentation")
    parser.add_argument("--bullet", action="append", default=[])
    args = parser.parse_args(argv)
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice is None:
        raise SystemExit("soffice/libreoffice is required to build PPTX")
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    paragraphs = "".join(f"<text:p>{escape(item)}</text:p>" for item in [args.title, *args.bullet])
    fodp = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
        'xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0" '
        'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'office:version="1.3" office:mimetype="application/vnd.oasis.opendocument.presentation">'
        "<office:body><office:presentation>"
        '<draw:page draw:name="page1"><draw:frame draw:style-name="fr1" '
        'svg:x="2cm" svg:y="2cm" svg:width="24cm" svg:height="14cm">'
        f"<draw:text-box>{paragraphs}</draw:text-box></draw:frame></draw:page>"
        "</office:presentation></office:body></office:document>"
    )
    with tempfile.TemporaryDirectory(prefix="sherry-pptx-") as tmp:
        source = Path(tmp) / "deck.fodp"
        source.write_text(fodp, encoding="utf-8")
        completed = subprocess.run(
            [soffice, "--headless", "--convert-to", "pptx", "--outdir", tmp, str(source)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        built = Path(tmp) / "deck.pptx"
        if completed.returncode != 0 or not built.is_file():
            raise SystemExit(
                f"LibreOffice PPTX conversion failed: {completed.stdout[-400:]} {completed.stderr[-400:]}"
            )
        shutil.copyfile(built, output)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
