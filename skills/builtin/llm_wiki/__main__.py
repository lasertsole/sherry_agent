"""Command-line entry point: python -m skills.builtin.llm_wiki."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from loguru import logger

from skills.builtin.llm_wiki.scripts import (
    build_wiki_graph,
    communities,
    detect_contradictions,
    enrich_entity_pages,
    explain,
    export_wiki,
    god_nodes,
    init_wiki,
    lint_wiki,
    path,
    query_graph,
    rebuild_index,
    reset_wiki_namespace,
    rotate_log,
    save_binary_source,
    save_source,
    search_wiki,
    set_wiki_namespace,
)
from skills.builtin.llm_wiki.scripts.export import MODES as EXPORT_MODES
from skills.builtin.llm_wiki.scripts.search import _format_lint_report

HIGH_KEYS = ("errors", "broken_links", "frontmatter_issues")


def _print_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, default=str))  # noqa: T201


def _add_tenant(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--tenant", default=None, help="optional wiki tenant id")
    parser.add_argument("--name", default=None, help="optional isolated wiki namespace")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m skills.builtin.llm_wiki")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", help="initialise the wiki tree")
    _add_tenant(init)

    ingest = subparsers.add_parser("ingest", help="ingest a raw source")
    ingest.add_argument("--file", required=True, type=Path)
    ingest.add_argument("--category", default="articles")
    ingest.add_argument("--filename", default=None)
    ingest.add_argument("--binary", action="store_true")
    ingest.add_argument("--content-type", default="text/plain")
    _add_tenant(ingest)

    search = subparsers.add_parser("search", help="search pages by keyword")
    search.add_argument("keyword")
    search.add_argument("--type", dest="page_type", default=None)
    search.add_argument("--tag", default=None)
    search.add_argument("--confidence", default=None)
    search.add_argument("--limit", type=int, default=20)
    _add_tenant(search)

    lint = subparsers.add_parser("lint", help="run the wiki health check")
    lint.add_argument("--format", choices=("dict", "text", "markdown"), default="dict")
    lint.add_argument("--strict", action="store_true")
    _add_tenant(lint)

    graph = subparsers.add_parser("graph", help="graph queries")
    graph_commands = graph.add_subparsers(dest="graph_command", required=True)

    graph_build = graph_commands.add_parser("build")
    graph_build.add_argument("--force", action="store_true")
    graph_build.add_argument("--mentions-link-only", action="store_true")
    _add_tenant(graph_build)

    graph_query = graph_commands.add_parser("query")
    graph_query.add_argument("question")
    _add_tenant(graph_query)

    graph_path = graph_commands.add_parser("path")
    graph_path.add_argument("source")
    graph_path.add_argument("target")
    _add_tenant(graph_path)

    graph_god = graph_commands.add_parser("god")
    graph_god.add_argument("limit", nargs="?", type=int, default=10)
    _add_tenant(graph_god)

    graph_explain = graph_commands.add_parser("explain")
    graph_explain.add_argument("name")
    _add_tenant(graph_explain)

    graph_communities = graph_commands.add_parser("communities")
    _add_tenant(graph_communities)

    index = subparsers.add_parser("index", help="index maintenance")
    index_commands = index.add_subparsers(dest="index_command", required=True)
    index_rebuild = index_commands.add_parser("rebuild")
    _add_tenant(index_rebuild)

    log = subparsers.add_parser("log", help="log maintenance")
    log_commands = log.add_subparsers(dest="log_command", required=True)
    log_rotate = log_commands.add_parser("rotate")
    _add_tenant(log_rotate)

    contradictions = subparsers.add_parser("contradictions", help="contradiction detection")
    contradiction_commands = contradictions.add_subparsers(
        dest="contradictions_command", required=True
    )
    contradiction_detect = contradiction_commands.add_parser("detect")
    contradiction_detect.add_argument("--dry-run", action="store_true")
    _add_tenant(contradiction_detect)

    enrich = subparsers.add_parser("enrich", help="expand auto-generated entity pages")
    enrich.add_argument("--max-pages", type=int, default=20)
    _add_tenant(enrich)

    export = subparsers.add_parser("export", help="export the wiki")
    export.add_argument("--target", type=Path, default=None)
    export.add_argument("--mode", choices=EXPORT_MODES, default="github")
    export.add_argument("--clean", action="store_true")
    export.add_argument("--include-raw", action="store_true")
    _add_tenant(export)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logger.debug(
        "llm_wiki CLI: command={} namespace={}",
        getattr(args, "command", None),
        getattr(args, "name", None),
    )
    try:
        token = set_wiki_namespace(getattr(args, "name", None))
    except ValueError as exc:
        logger.warning("llm_wiki CLI: invalid namespace rejected: {}", exc)
        _print_json({"success": False, "error": str(exc)})
        return 2
    try:
        result = _dispatch(args)
        logger.debug("llm_wiki CLI: command {} completed with {}", args.command, result)
        return result
    except Exception as exc:  # noqa: BLE001 - CLI always returns a structured result
        logger.error("llm_wiki CLI: command {} failed: {}", args.command, exc)
        _print_json({"success": False, "error": str(exc)})
        return 1
    finally:
        reset_wiki_namespace(token)


def _dispatch(args: argparse.Namespace) -> int:
    command = args.command

    if command == "init":
        _print_json(init_wiki(tenant=args.tenant))
    elif command == "ingest":
        try:
            payload = (
                args.file.read_bytes() if args.binary else args.file.read_text(encoding="utf-8")
            )
        except OSError as exc:
            logger.error("llm_wiki CLI: cannot read ingest source {}: {}", args.file, exc)
            _print_json({"success": False, "error": str(exc)})
            return 1
        if args.binary:
            _print_json(
                save_binary_source(
                    payload,
                    args.content_type,
                    filename=args.filename,
                    tenant=args.tenant,
                )
            )
        else:
            _print_json(
                save_source(
                    payload,
                    args.category,
                    filename=args.filename,
                    tenant=args.tenant,
                )
            )
    elif command == "search":
        _print_json(
            search_wiki(
                args.keyword,
                tenant=args.tenant,
                type=args.page_type,
                tag=args.tag,
                confidence=args.confidence,
                limit=args.limit,
            )
        )
    elif command == "lint":
        report = lint_wiki(tenant=args.tenant, format="dict")
        if args.format == "dict":
            _print_json(report)
        else:
            print(_format_lint_report(report, args.format))  # noqa: T201
        high = sum(len(report.get(key) or []) for key in HIGH_KEYS)
        if args.strict and high:
            print(  # noqa: T201
                f"llm_wiki lint: {high} High-severity finding(s)", file=sys.stderr
            )
            return 1
    elif command == "graph":
        if args.graph_command == "build":
            _print_json(
                build_wiki_graph(
                    force=args.force,
                    tenant=args.tenant,
                    mentions_link_only=args.mentions_link_only,
                )
            )
        elif args.graph_command == "query":
            _print_json(asdict(query_graph(args.question, tenant=args.tenant)))
        elif args.graph_command == "path":
            _print_json(asdict(path(args.source, args.target, tenant=args.tenant)))
        elif args.graph_command == "god":
            _print_json([asdict(item) for item in god_nodes(args.limit, tenant=args.tenant)])
        elif args.graph_command == "explain":
            _print_json(asdict(explain(args.name, tenant=args.tenant)))
        elif args.graph_command == "communities":
            _print_json([asdict(item) for item in communities(tenant=args.tenant)])
    elif command == "index":
        _print_json(rebuild_index(tenant=args.tenant))
    elif command == "log":
        _print_json(rotate_log(tenant=args.tenant))
    elif command == "contradictions":
        _print_json(detect_contradictions(tenant=args.tenant, dry_run=args.dry_run))
    elif command == "enrich":
        _print_json(enrich_entity_pages(tenant=args.tenant, max_pages=args.max_pages))
    elif command == "export":
        _print_json(
            export_wiki(
                tenant=args.tenant,
                target=args.target,
                mode=args.mode,
                clean=args.clean,
                include_raw=args.include_raw,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
