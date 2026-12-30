"""Minimal Tk desktop app used as a local CUA evaluation fixture.

The app opens a titled window with a text area and a Save button. Ctrl+S
(or Ctrl+Shift+S) writes the current text to ``--output``; Ctrl+Q closes the
window. A ready file is created once the window is mapped so a runner can wait
without a fixed sleep. The fixture only depends on Tkinter and has no network
or persistence beyond the requested output path.
"""

from __future__ import annotations

import argparse
import tkinter as tk
from pathlib import Path


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sherry desktop CUA fixture app")
    parser.add_argument("--output", required=True, help="file written by Save / Ctrl+S")
    parser.add_argument("--title", default="Sherry Notes", help="window title")
    parser.add_argument("--initial", default="", help="initial text area content")
    parser.add_argument("--initial-file", default="", help="read initial text from this path")
    parser.add_argument("--ready-file", default="", help="touch this path after the window appears")
    parser.add_argument("--geometry", default="760x480+40+40", help="Tk geometry string")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the fixture app's Tk main loop until the window closes."""
    args = _parse_args(argv)
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    initial = args.initial
    if args.initial_file:
        initial = Path(args.initial_file).read_text(encoding="utf-8")

    root = tk.Tk()
    root.title(args.title)
    root.geometry(args.geometry)

    status = tk.StringVar(value="Ready")
    toolbar = tk.Frame(root)
    toolbar.pack(side="top", fill="x")
    tk.Label(toolbar, text=args.title, anchor="w").pack(side="left", padx=8, pady=4)
    tk.Label(toolbar, textvariable=status, anchor="e").pack(side="right", padx=8, pady=4)

    text = tk.Text(root, wrap="word", undo=True)
    text.pack(side="top", fill="both", expand=True)
    if initial:
        text.insert("1.0", initial)

    def save(_event: object | None = None) -> str:
        output.write_text(text.get("1.0", "end-1c"), encoding="utf-8")
        status.set(f"Saved {output.name}")
        return "break"

    def select_all(_event: object | None = None) -> str:
        text.tag_add("sel", "1.0", "end-1c")
        return "break"

    def quit_app(_event: object | None = None) -> str:
        root.destroy()
        return "break"

    button = tk.Button(root, text="Save", command=save)
    button.pack(side="bottom", anchor="e", padx=8, pady=6)
    root.bind("<Control-s>", save)
    root.bind("<Control-a>", select_all)
    root.bind("<Control-q>", quit_app)
    text.focus_set()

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
