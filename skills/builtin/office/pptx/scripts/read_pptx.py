#!/usr/bin/env python3
"""Extract slide text from a PPTX file."""

from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path


def extract_text(path: Path) -> str:
    out: list[str] = []
    with zipfile.ZipFile(path) as archive:
        slides = sorted(
            name for name in archive.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", name)
        )
        for name in slides:
            xml = archive.read(name).decode("utf-8", "replace")
            runs = re.findall(r"<a:t[^>]*>(.*?)</a:t>", xml, flags=re.DOTALL)
            out.append(f"--- {name} ---\n" + "\n".join(runs))
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read a PPTX file")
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
