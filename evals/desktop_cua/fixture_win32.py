"""Native Win32 fixture for Windows UIA desktop CUA evaluation.

The window uses plain Win32 STATIC/EDIT/BUTTON controls so ``pywinauto`` UIA
can enumerate names/values, call ``set_edit_text``, click Save, and verify
visibility. The CLI matches the Linux/macOS fixtures.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_GEOMETRY_RE = re.compile(r"^(\d+)x(\d+)(?:\+(-?\d+)\+(-?\d+))?$")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sherry Win32 CUA fixture")
    parser.add_argument("--output", required=True, help="file written by Save / Ctrl+S")
    parser.add_argument("--title", default="Sherry Notes", help="window title")
    parser.add_argument("--initial", default="", help="initial title-field text")
    parser.add_argument("--initial-file", default="", help="read initial text from this path")
    parser.add_argument("--ready-file", default="", help="touch this path after the window appears")
    parser.add_argument("--geometry", default="760x480+40+40", help="window geometry")
    return parser.parse_args(argv)


def _run(args: argparse.Namespace) -> int:
    if not sys.platform.startswith("win"):
        raise SystemExit("evals.desktop_cua.fixture_win32 requires Windows")

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    wndproc_type = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        wintypes.HWND,
        wintypes.UINT,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    )

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", wndproc_type),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HANDLE),
            ("hIcon", wintypes.HANDLE),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HANDLE),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HANDLE),
        ]

    class ACCEL(ctypes.Structure):
        _fields_ = [
            ("fVirt", wintypes.BYTE),
            ("key", wintypes.WORD),
            ("cmd", wintypes.WORD),
        ]

    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    initial = args.initial
    if args.initial_file:
        initial = Path(args.initial_file).read_text(encoding="utf-8")
    if initial.endswith("\n"):
        initial = initial[:-1]
    ready = Path(args.ready_file).expanduser() if args.ready_file else None

    hinstance = kernel32.GetModuleHandleW(None)
    kernel32.GetModuleHandleW.restype = wintypes.HANDLE
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.LoadCursorW.restype = wintypes.HANDLE
    user32.LoadCursorW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]

    controls: dict[str, int] = {}

    def read_text(handle: int) -> str:
        length = int(user32.GetWindowTextLengthW(handle))
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(handle, buffer, length + 1)
        return buffer.value

    def save() -> None:
        text = read_text(controls["primary"])
        if not text:
            text = read_text(controls["secondary"])
        output.write_text(text, encoding="utf-8")
        user32.SetWindowTextW(controls["status"], f"Saved {output.name}")

    class_name = f"SherryCuaFixture{id(args)}"

    def wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == 0x0111:  # WM_COMMAND
            command = int(wparam) & 0xFFFF
            if command == 1001:
                save()
                return 0
            if command == 1002:
                user32.DestroyWindow(hwnd)
                return 0
        if msg == 0x0002:  # WM_DESTROY
            user32.PostQuitMessage(0)
            return 0
        return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    proc = wndproc_type(wndproc)
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = proc
    wc.hInstance = hinstance
    wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))
    wc.lpszClassName = class_name
    if not user32.RegisterClassExW(ctypes.byref(wc)):
        raise RuntimeError("RegisterClassExW failed")

    match = _GEOMETRY_RE.match(args.geometry.strip())
    width, height, left, top = 760, 480, 40, 40
    if match:
        width, height = int(match.group(1)), int(match.group(2))
        if match.group(3) is not None and match.group(4) is not None:
            left, top = int(match.group(3)), int(match.group(4))
    style = 0x00CF0000 | 0x10000000  # WS_OVERLAPPEDWINDOW | WS_VISIBLE
    hwnd = user32.CreateWindowExW(
        0,
        class_name,
        args.title,
        style,
        left,
        top,
        width,
        height,
        None,
        None,
        hinstance,
        None,
    )
    if not hwnd:
        raise RuntimeError("CreateWindowExW failed")

    child_style = 0x40000000 | 0x10000000  # WS_CHILD | WS_VISIBLE

    def make(
        text: str, class_name: str, x: int, y: int, w: int, h: int, style: int, ident: int
    ) -> int:
        handle = user32.CreateWindowExW(
            0,
            class_name,
            text,
            style,
            x,
            y,
            w,
            h,
            hwnd,
            ident,
            hinstance,
            None,
        )
        return int(handle or 0)

    make(args.title, "STATIC", 12, 12, 320, 20, child_style, 0)
    make("Title", "STATIC", 12, 40, 320, 20, child_style, 0)
    controls["primary"] = make(
        initial, "EDIT", 12, 62, 320, 24, child_style | 0x00800000 | 0x0080 | 0x00010000, 101
    )
    make("Notes", "STATIC", 12, 96, 320, 20, child_style, 0)
    controls["secondary"] = make(
        "", "EDIT", 12, 118, 320, 24, child_style | 0x00800000 | 0x0080 | 0x00010000, 102
    )
    controls["save"] = make("Save", "BUTTON", 252, 154, 80, 28, child_style | 0x00010000, 103)
    controls["status"] = make("Ready", "STATIC", 12, 190, 320, 20, child_style, 104)

    accelerators = (ACCEL * 2)(
        ACCEL(0x01 | 0x02, ord("S"), 1001),
        ACCEL(0x01 | 0x02, ord("Q"), 1002),
    )
    haccel = user32.CreateAcceleratorTableW(accelerators, 2)

    user32.ShowWindow(hwnd, 5)
    user32.UpdateWindow(hwnd)
    user32.SetFocus(controls["primary"])
    if ready is not None:
        ready.parent.mkdir(parents=True, exist_ok=True)
        ready.write_text("ready\n", encoding="utf-8")

    msg = wintypes.MSG()
    while int(user32.GetMessageW(ctypes.byref(msg), None, 0, 0)) > 0:
        if not user32.TranslateAcceleratorW(hwnd, haccel, ctypes.byref(msg)):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    user32.DestroyAcceleratorTable(haccel)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the Windows fixture."""
    return _run(_parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
