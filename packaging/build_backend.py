"""Build the desktop backend tree (PyInstaller onedir) for the unified installer.

    uv sync
    uv pip install pyinstaller
    uv run --no-sync python packaging/build_backend.py

Writes ``client/src-tauri/sherry-backend/`` — the executable, its ``_internal``
tree, the shipped data files and a ``VERSION`` marker. ``pnpm tauri build`` then
packs that tree through ``bundle.resources`` into the platform installer; there
is no separate backend archive or first-run download.

The ``VERSION`` marker holds the installer's own version
(``client/src-tauri/tauri.conf.json``, the field the shell reports as
``package_info().version``); a tree whose marker differs from this build is not
started. Do not derive it from a git tag or a branch name — the shell compares
it against the version it was built with.

ONEDIR on purpose: the dependency tree is measured in gigabytes, so a onefile
build would unpack it on every launch.

Per-OS by construction — PyInstaller cannot cross-compile: run this on each
target (Linux/Windows/macOS) right before ``tauri build`` there.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = ROOT / "client" / "src-tauri"
APP_DIR = DIST_DIR / "sherry-backend"
WORK_DIR = ROOT / "build" / "pyinstaller"
TAURI_CONF = DIST_DIR / "tauri.conf.json"

#: Ship data the backend reads from the code tree (the rest of the runtime tree
#: is user data and lives in SHERRY_HOME). ``source:dest`` pairs, relative to the
#: repo root; dest paths are where the loader/dir config expects them —
#: ``skills/builtin`` and ``workspace/template`` are read by ``config/path``
#: (ROOT_DIR = the bundle root), so the bundle must mirror the checkout layout.
DATA = (
    ("skills", "skills"),  # builtin playbooks (auto/plugins live in APP_HOME)
    ("workspace/template", "workspace/template"),  # persona seeds for first run
    ("plugins", "plugins"),  # channel adapters
    ("sherry.jsonc", "sherry.jsonc"),
    # The tracked .env (non-secret app config) and the two config templates a
    # first run seeds into APP_HOME as .models / .network.
    (".env", ".env"),
    (".models.example", ".models.example"),
    (".network.example", ".network.example"),
    ("context_engine", "context_engine"),  # read by path, not imported
    ("config/model_capabilities.json", "config/model_capabilities.json"),  # media catalog
)

#: Packages whose data files PyInstaller's built-in hooks miss. ``botpy`` is the
#: QQ channel SDK imported lazily by ``plugins/channels/qq``; a frozen process
#: cannot install it at runtime, so it must be collected here. ``wasmtime`` is
#: also listed so its package data is copied, but its native library needs the
#: explicit ``--add-binary`` below — see :func:`wasmtime_binary_args`.
COLLECT_ALL = (
    "robyn",
    "sniffio",
    "httpx",
    "websockets",
    "onnxruntime",
    "botpy",
    "wasmtime",
)

#: Imported LAZILY inside a function (the load gate's sampler), so the freezer's
#: static analysis cannot see them from the entry point. ``psutil`` also ships a
#: per-platform C extension, which a missing hidden import would break at
#: runtime rather than at build time — the desktop workflow's packaging smoke
#: step imports and calls it in the frozen tree for exactly that reason.
HIDDEN_IMPORTS = ("psutil",)

#: OUR packages, collected whole. They resolve parts of themselves through
#: ``importlib.import_module`` (``models/__init__`` and ``models/LLMs/__init__``
#: expose lazy attributes that way, and the tool packages build tools lazily), so
#: the freezer cannot see every module from the entry point alone — the first
#: frozen runs died on ``No module named 'models.LLMs.auxiliary_llm'``.
COLLECT_SUBMODULES = (
    "agent",
    "bus",
    "channels",
    "config",
    "context_engine",
    "logs",
    "models",
    "plugins",
    "pub",
    "runtime",
    "vendor",
    "server",
    "skills",
    "workspace",
)

#: Static analysers that only a subagent feature needs; excluding them keeps the
#: bundle from dragging every tree-sitter grammar's sources in twice. ``tests``
#: and ``evals`` are also excluded so PyInstaller can never pull the repository's
#: suites into a release.
EXCLUDES = (
    "tkinter",
    "matplotlib",
    "IPython",
    "jupyter",
    "pytest",
    "tests",
    "evals",
    "pandas.tests",
)


def add_data_args(data: tuple[tuple[str, str], ...] = DATA, *, root: Path = ROOT) -> list[str]:
    """PyInstaller ``--add-data`` args for the shipped payload.

    ``--add-data``'s destination is a DIRECTORY. Passing the filename as the
    destination (``.models.example:.models.example``) copies the file into a
    directory of that name (``_internal/.models.example/.models.example``), so
    the first-run seeder sees a directory and skips it — the 0.1.9 config-tab
    bug. A file therefore goes to the bundle root (``.``); a directory keeps
    its destination path.
    """
    args: list[str] = []
    for source, dest in data:
        src = root / source
        if not src.exists():
            raise FileNotFoundError(f"shipped data source not found: {src}")
        target = "." if src.is_file() else dest
        args += ["--add-data", f"{src}{os.pathsep}{target}"]
    return args


def wasmtime_binary_args() -> list[str]:
    """PyInstaller ``--add-binary`` args for wasmtime's ctypes-loaded library.

    ``wasmtime._ffi`` builds the library path at runtime as
    ``<package>/<sys.platform>-<machine>/<libname>`` and loads it with
    ``cdll.LoadLibrary``. ``--collect-all wasmtime`` copies the Python modules
    but not that native payload (observed on 0.1.16: the frozen backend died on
    ``linux-aarch64/_libwasmtime.so``), so pin it explicitly.
    """
    try:
        import wasmtime
    except ImportError as exc:  # pragma: no cover - the build env depends on it
        raise RuntimeError("wasmtime is required to build the backend tree") from exc

    package_dir = Path(wasmtime.__file__).resolve().parent
    libs = sorted(
        path
        for path in package_dir.rglob("*")
        if path.is_file()
        and (path.name.startswith("_libwasmtime.") or path.name == "_wasmtime.dll")
    )
    if not libs:
        raise RuntimeError(f"no wasmtime native library found under {package_dir}")

    args: list[str] = []
    for lib in libs:
        dest = Path("wasmtime") / lib.parent.relative_to(package_dir)
        args += ["--add-binary", f"{lib}{os.pathsep}{dest}"]
    return args


def installer_version() -> str:
    """The version the Tauri installer reports — ``tauri.conf.json``'s ``version``.

    The shell refuses a bundled backend when this differs from the tree's
    ``VERSION`` marker, and the value it compares against is the config the
    installer was built from, so the marker must come from the same field.
    """
    data = json.loads(TAURI_CONF.read_text(encoding="utf-8"))
    version = str(data.get("version", "")).strip()
    return version or "0.0.0"


def write_version_marker(app_dir: Path, version: str | None = None) -> Path:
    """Write ``VERSION`` into the built tree and return its path."""
    marker = app_dir / "VERSION"
    marker.write_text(f"{version or installer_version()}\n", encoding="utf-8")
    return marker


def main() -> int:
    # The directory is a generated artifact: wipe it (PyInstaller's --noconfirm
    # removes it anyway) and re-copy the tracked README afterwards — the doc's
    # home is this directory's README.md, next to the scripts it documents.
    if APP_DIR.is_symlink():
        print(f"refusing: {APP_DIR} is a symlink", file=sys.stderr)
        return 1
    if APP_DIR.exists():
        shutil.rmtree(APP_DIR)
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    # A symlinked resource target is a data-loss trap: ``tauri-build``'s
    # build-time resource copy truncates each destination before reading its
    # source, so ``target/release/sherry-backend -> here`` makes it empty this
    # tree file by file (observed once: 7,634 zero-byte files).
    stale_link = DIST_DIR / "target" / "release" / "sherry-backend"
    if stale_link.is_symlink():
        stale_link.unlink()
        print(f"removed stale symlink {stale_link} — it would truncate the tree")

    args: list[str] = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        "sherry-backend",
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(WORK_DIR),
        "--specpath",
        str(WORK_DIR),
        "--log-level",
        "WARN",
    ]
    args += add_data_args()
    args += wasmtime_binary_args()
    for package in COLLECT_ALL:
        args += ["--collect-all", package]
    for package in COLLECT_SUBMODULES:
        args += ["--collect-submodules", package]
    for module in HIDDEN_IMPORTS:
        args += ["--hidden-import", module]
    for module in EXCLUDES:
        args += ["--exclude-module", module]
    args.append(str(ROOT / "packaging" / "backend_entry.py"))

    print("building:", " ".join(args[:12]), "…")
    result = subprocess.run(args, cwd=ROOT, check=False)
    if result.returncode != 0:
        return result.returncode

    exe = APP_DIR / ("sherry-backend.exe" if sys.platform == "win32" else "sherry-backend")
    if not exe.is_file():
        print(f"expected the executable at {exe}", file=sys.stderr)
        return 1
    # The version marker the shell compares against its own build version.
    version = installer_version()
    write_version_marker(APP_DIR, version)
    # Ship the doc with the artifact (PyInstaller wiped the directory).
    shutil.copy2(ROOT / "packaging" / "README.md", APP_DIR / "README.md")
    # Release hygiene: the frozen tree must not carry the repo's test suite,
    # docs, or generated wiki. The same guard runs in the desktop workflow for
    # the SPA; see packaging/check_release.py.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from check_release import audit_backend  # local import: this file is a script

    leaks = audit_backend(APP_DIR)
    if leaks:
        print("refusing: the release tree contains tests/evals/docs/wiki payload:", file=sys.stderr)
        for leak in leaks[:50]:
            print(f"  {leak}", file=sys.stderr)
        if len(leaks) > 50:
            print(f"  … and {len(leaks) - 50} more", file=sys.stderr)
        return 1
    total = sum(f.stat().st_size for f in APP_DIR.rglob("*") if f.is_file())
    print(f"ok: {exe} ({total / (1024**3):.2f} GiB, VERSION={version})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
