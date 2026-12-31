"""Minimal GTK3 desktop app used as the semantic CUA evaluation fixture.

Unlike the Tk fixture, a GTK3 window exports an AT-SPI accessibility tree, so
``get_state`` / ``set_value`` / ``check_state`` work through ``pyatspi`` on
Linux. It has the same command-line contract as ``fixture_app.py`` and keeps
the primary entry focused for keyboard tasks.
"""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

# GTK's AT-SPI bridge is disabled when this is inherited from a headless host.
os.environ.pop("NO_AT_BRIDGE", None)

import gi  # noqa: E402

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

_GEOMETRY_RE = re.compile(r"^(\d+)x(\d+)(?:\+(-?\d+)\+(-?\d+))?$")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sherry GTK CUA semantic fixture")
    parser.add_argument("--output", required=True, help="file written by Save / Ctrl+S")
    parser.add_argument("--title", default="Sherry Notes", help="window/application title")
    parser.add_argument("--initial", default="", help="initial primary-entry text")
    parser.add_argument("--initial-file", default="", help="read initial text from this path")
    parser.add_argument("--ready-file", default="", help="touch this path after the window appears")
    parser.add_argument("--geometry", default="760x480+40+40", help="GTK geometry string")
    return parser.parse_args(argv)


def _apply_geometry(window: Gtk.Window, geometry: str) -> None:
    match = _GEOMETRY_RE.match(geometry.strip())
    if not match:
        window.set_default_size(760, 480)
        return
    width, height = int(match.group(1)), int(match.group(2))
    window.set_default_size(width, height)
    if match.group(3) is not None and match.group(4) is not None:
        window.move(int(match.group(3)), int(match.group(4)))


def main(argv: list[str] | None = None) -> int:
    """Run the GTK fixture main loop until the window closes."""
    args = _parse_args(argv)
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    initial = args.initial
    if args.initial_file:
        initial = Path(args.initial_file).read_text(encoding="utf-8")
    if initial.endswith("\n"):
        initial = initial[:-1]

    # AT-SPI reports the application name; LinuxBackend._find_app matches it.
    GLib.set_prgname(args.title)
    GLib.set_application_name(args.title)

    window = Gtk.Window(title=args.title)
    _apply_geometry(window, args.geometry)
    window.set_border_width(8)

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    header = Gtk.Label(label=args.title, xalign=0)
    status = Gtk.Label(label="Ready", xalign=1)
    save_button = Gtk.Button(label="Save")
    toolbar.pack_start(header, True, True, 0)
    toolbar.pack_end(save_button, False, False, 0)
    root.pack_start(toolbar, False, False, 0)

    title_label = Gtk.Label(label="Title", xalign=0)
    primary = Gtk.Entry()
    primary.set_text(initial)
    primary.get_accessible().set_name("Title")
    primary.set_tooltip_text("Title")
    root.pack_start(title_label, False, False, 0)
    root.pack_start(primary, False, False, 0)

    notes_label = Gtk.Label(label="Notes", xalign=0)
    secondary = Gtk.Entry()
    secondary.get_accessible().set_name("Notes")
    secondary.set_tooltip_text("Notes")
    root.pack_start(notes_label, False, False, 0)
    root.pack_start(secondary, False, False, 0)

    root.pack_end(status, False, False, 0)
    window.add(root)

    def save(*_args: object) -> bool:
        text = primary.get_text()
        if not text and secondary.get_text():
            text = secondary.get_text()
        output.write_text(text, encoding="utf-8")
        status.set_text(f"Saved {output.name}")
        return True

    def on_key(_window: Gtk.Window, event: Gdk.EventKey) -> bool:
        state = event.state & Gtk.accelerator_get_default_mod_mask()
        keyval = event.keyval
        if state == Gdk.ModifierType.CONTROL_MASK and keyval in (Gdk.KEY_s, Gdk.KEY_S):
            save()
            return True
        if state == Gdk.ModifierType.CONTROL_MASK and keyval in (Gdk.KEY_q, Gdk.KEY_Q):
            window.destroy()
            return True
        return False

    save_button.connect("clicked", save)
    window.connect("key-press-event", on_key)
    window.connect("destroy", Gtk.main_quit)

    def mark_ready() -> bool:
        if args.ready_file:
            ready = Path(args.ready_file).expanduser()
            ready.parent.mkdir(parents=True, exist_ok=True)
            ready.write_text("ready\n", encoding="utf-8")
        return False

    window.show_all()
    window.present()
    primary.grab_focus()
    GLib.timeout_add(100, mark_ready)
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
