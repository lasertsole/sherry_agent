"""Tk/Aqua fixture for macOS Accessibility desktop CUA evaluation.

macOS exposes the Tk window and its text controls through the Cocoa
accessibility tree used by ``atomacos``. The CLI matches the Linux/Windows
fixtures so the same semantic task definitions run on all three platforms.
"""

from __future__ import annotations

import argparse
import re
import tkinter as tk
from pathlib import Path

_GEOMETRY_RE = re.compile(r"^(\d+)x(\d+)(?:\+(-?\d+)\+(-?\d+))?$")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sherry macOS CUA fixture")
    parser.add_argument("--output", required=True, help="file written by Save / Ctrl+S")
    parser.add_argument("--title", default="Sherry Notes", help="window title")
    parser.add_argument("--initial", default="", help="initial title-field text")
    parser.add_argument("--initial-file", default="", help="read initial text from this path")
    parser.add_argument("--ready-file", default="", help="touch this path after the window appears")
    parser.add_argument("--geometry", default="760x480+40+40", help="window geometry")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the macOS fixture."""
    args = _parse_args(argv)
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    initial = args.initial
    if args.initial_file:
        initial = Path(args.initial_file).read_text(encoding="utf-8")
    if initial.endswith("\n"):
        initial = initial[:-1]

    root = tk.Tk()
    root.title(args.title)
    match = _GEOMETRY_RE.match(args.geometry.strip())
    if match:
        width, height = int(match.group(1)), int(match.group(2))
        left = int(match.group(3) or 0) if match.group(3) is not None else 0
        top = int(match.group(4) or 0) if match.group(4) is not None else 0
        root.geometry(f"{width}x{height}+{left}+{top}")
    else:
        root.geometry("760x480+40+40")

    status = tk.StringVar(value="Ready")
    header = tk.Frame(root)
    header.pack(side="top", fill="x")
    tk.Label(header, text=args.title, anchor="w").pack(side="left", padx=8, pady=4)
    tk.Label(header, textvariable=status, anchor="e").pack(side="right", padx=8, pady=4)

    tk.Label(root, text="Title", anchor="w").pack(fill="x", padx=8)
    primary = tk.Entry(root)
    primary.insert(0, initial)
    primary.pack(fill="x", padx=8, pady=(0, 6))
    tk.Label(root, text="Notes", anchor="w").pack(fill="x", padx=8)
    secondary = tk.Entry(root)
    secondary.pack(fill="x", padx=8, pady=(0, 6))

    def save(_event: object | None = None) -> str:
        text = primary.get()
        if not text:
            text = secondary.get()
        output.write_text(text, encoding="utf-8")
        status.set(f"Saved {output.name}")
        return "break"

    def quit_app(_event: object | None = None) -> str:
        root.destroy()
        return "break"

    tk.Button(root, text="Save", command=save).pack(side="bottom", anchor="e", padx=8, pady=6)
    root.bind("<Control-s>", save)
    root.bind("<Control-q>", quit_app)
    primary.focus_set()

    def mark_ready() -> None:
        if args.ready_file:
            ready = Path(args.ready_file).expanduser()
            ready.parent.mkdir(parents=True, exist_ok=True)
            ready.write_text("ready\n", encoding="utf-8")

    root.after(100, mark_ready)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
