"""Command-line entry point for code_wiki.

Usage::

    python -m skills.builtin.code_wiki --repo-root . --target wiki/demo \
        --link-style markdown --chapter-mode --clean --incremental
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.tools.code_intel import CodeIndexer  # noqa: E402
from config.features.agent_side import CODE_INTEL  # noqa: E402
from skills.builtin.code_wiki.scripts.core import export_wiki_from_index  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Index a repository and export a code_wiki")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--db-path", type=Path, default=None)
    parser.add_argument("--repo-name", default="")
    parser.add_argument("--target", type=Path, default=None, help="explicit output root")
    parser.add_argument("--allow-repo-target", action="store_true")
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--link-style", choices=("markdown", "wikilink"), default="markdown")
    parser.add_argument("--chapter-mode", action="store_true")
    parser.add_argument("--incremental", action="store_true")
    parser.add_argument("--force", action="store_true", help="force a full reindex")
    parser.add_argument("--tenant", default=None)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root = args.repo_root.expanduser().resolve()
    if not repo_root.is_dir():
        print(f"repo root is not a directory: {repo_root}", file=sys.stderr)  # noqa: T201
        return 2
    db_path = args.db_path or repo_root / ".codeintel" / "index.db"
    repo_name = args.repo_name or repo_root.name

    index = CodeIndexer(str(db_path), CODE_INTEL).index_directory(repo_root, force=args.force)
    try:
        result = export_wiki_from_index(
            repo_name,
            str(db_path),
            index_truncated=index.truncated,
            tenant=args.tenant,
            output_root=args.target,
            allow_repo_target=args.allow_repo_target,
            link_style=args.link_style,
            chapter_mode=args.chapter_mode,
            clean=args.clean,
            incremental=args.incremental,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)  # noqa: T201
        return 2

    payload = {
        "index": {
            "errors": index.errors,
            "truncated": index.truncated,
            "db_path": str(db_path),
        },
        "export": result,
    }
    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, default=str))  # noqa: T201
    elif result.get("fallback"):
        print(f"code_wiki fallback: {result.get('reason')}")  # noqa: T201
    else:
        print(  # noqa: T201
            f"code_wiki exported {len(result.get('files', []))} files for {repo_name} "
            f"to {result.get('source_path')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
