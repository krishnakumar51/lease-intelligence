"""Command line entry point: `leaseintel <command>`."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from leaseintel.bootstrap import build_container
from leaseintel.config import get_settings
from leaseintel.domain.models import FactType
from leaseintel.eval.batch import BatchFileError, run_batch
from leaseintel.pipeline import MissingTextError


async def _ingest(args: argparse.Namespace) -> int:
    c = build_container(get_settings())
    try:
        service = c.ingest_service()
        if args.manifest:
            results = await service.ingest_manifest(Path(args.manifest))
            bad = {k: v for k, v in results.items() if v}
            print(f"ingested {len(results) - len(bad)}/{len(results)} documents")
            for k, v in bad.items():
                print(f"  FAILED {k}: {v}")
            return 1 if bad else 0
        print(await service.ingest_url(args.url, args.doc_id))
        return 0
    finally:
        await c.aclose()


FORCE_WARNING = (
    "WARNING: --force redoes every LLM step and replaces all cached profiles and facts, so reviewed "
    "corrections will be overwritten: manual profile and fact corrections and targeted "
    "re-extractions (see DECISIONS.md). data/ is copied to data-backups/ first; nothing is restored "
    "automatically."
)


async def _process(args: argparse.Namespace) -> int:
    c = build_container(get_settings())
    try:
        if args.force:
            print(FORCE_WARNING, flush=True)
        report = await c.pipeline.process(force=args.force)
        if report.backup:
            print(f"data/ as it was before this run: {report.backup}")
        print(
            f"profiled={len(report.profiled)} extracted={len(report.extracted)} "
            f"excluded(not leases)={report.excluded} unlinked={report.unlinked}"
        )
        if report.incomplete or report.failed:
            print(f"INCOMPLETE (re-run to retry): {report.incomplete}  FAILED: {report.failed}")
            return 1
        return 0
    finally:
        await c.aclose()


async def _add(args: argparse.Namespace) -> int:
    """One command to add a document: download, understand, extract, update the graph."""
    c = build_container(get_settings())
    try:
        doc_id = await c.ingest_service().ingest_url(args.url, args.doc_id)
        report = await c.pipeline.process()
        print(f"added {doc_id}; extracted={report.extracted} incomplete={report.incomplete}")
        return 1 if report.incomplete or report.failed else 0
    finally:
        await c.aclose()


async def _reextract(args: argparse.Namespace) -> int:
    types = [FactType(t.strip()) for t in args.types.split(",") if t.strip()]
    c = build_container(get_settings())
    try:
        report = await c.pipeline.reextract(args.doc, types)
        calls = getattr(c.llm, "calls_made", "n/a")
        print(f"{args.doc}: LLM requests={calls} failed windows={report.failed_windows}")
        for f in report.facts:
            print(
                f"  NEW {f.type.value} = {f.value!r} from={f.effective_from} "
                f"to={f.effective_to} chars {f.span.char_start}-{f.span.char_end}"
            )
            print(f"      quote: {f.span.quote!r}")
        for reason, raw in report.rejected:
            print(f"  REJECTED ({reason}): {raw}")
        if not report.complete:
            print("INCOMPLETE: nothing was written")
            return 1
        found = {f.type for f in report.facts}
        for t in types:
            if t not in found:
                print(f"  no verified {t.value}: cached facts of this type left unchanged")
        return 0
    finally:
        await c.aclose()


async def _eval(args: argparse.Namespace) -> int:
    c = build_container(get_settings())
    try:
        await c.pipeline.sync_graph() if get_settings().graph_backend == "memory" else None
        try:
            answers = await run_batch(c.agent, Path(args.questions), Path(args.output))
        except BatchFileError as exc:
            print(f"{args.questions}: {exc}")
            return 1
        counts: dict[str, int] = {}
        for a in answers:
            counts[a.status] = counts.get(a.status, 0) + 1
        print(f"wrote {len(answers)} answers to {args.output}: {counts}")
        for a in answers:
            if a.error:
                print(f"  ERROR {a.question_id}: {a.error}")
        return 0
    finally:
        await c.aclose()


async def _sync(_: argparse.Namespace) -> int:
    c = build_container(get_settings())
    try:
        link = await c.pipeline.sync_graph()
        print(f"graph loaded: {len(link.leases)} leases")
        return 0
    finally:
        await c.aclose()


async def _check_graph(_: argparse.Namespace) -> int:
    c = build_container(get_settings())
    try:
        try:
            ok = await c.graph.ping()
        except RuntimeError as exc:
            print(exc)
            return 1
        print("graph reachable" if ok else "graph NOT reachable (check NEO4J_URI / password)")
        return 0 if ok else 1
    finally:
        await c.aclose()


SECRET_SETTINGS = {"llm_api_key", "neo4j_password", "admin_token"}
# not secrets, but shown the same way: what is spent and paid stays off a shared screen
BUDGET_SETTINGS = {"llm_max_budget_usd", "llm_price_in_per_mtok", "llm_price_out_per_mtok"}


def _mask(value: str) -> str:
    if not value:
        return "(not set)"
    # showing 4 characters of a very short secret would reveal too much of it
    hint = f" {value[:2]}...{value[-2:]}" if len(value) >= 8 else ""
    return f"length={len(value)}{hint}"


async def _check_config(_: argparse.Namespace) -> int:
    """Show what was actually loaded, without building clients or revealing secrets."""
    for name, value in get_settings():
        hidden = name in SECRET_SETTINGS | BUDGET_SETTINGS
        shown = _mask("" if value is None else str(value)) if hidden else repr(value)
        print(f"{name.upper()}: {shown}")
    return 0


async def _run(args: argparse.Namespace) -> int:
    try:
        return await args.fn(args)
    except MissingTextError as exc:  # any command that loads the graph
        print(exc)
        return 1


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="leaseintel")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("ingest", help="download + clean documents from a manifest CSV or one URL")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--manifest")
    g.add_argument("--url")
    p.add_argument("--doc-id")
    p.set_defaults(fn=_ingest)

    p = sub.add_parser("process", help="understand, extract and load the graph (incremental)")
    p.add_argument(
        "--force",
        action="store_true",
        help="redo every LLM stage; overwrites reviewed corrections (data/ is backed up first)",
    )
    p.set_defaults(fn=_process)

    p = sub.add_parser("add", help="add ONE new filing by URL end to end")
    p.add_argument("url")
    p.add_argument("--doc-id")
    p.set_defaults(fn=_add)

    p = sub.add_parser("reextract", help="redo some fact types for one document")
    p.add_argument("--doc", required=True)
    p.add_argument("--types", required=True, help="comma-separated fact types")
    p.set_defaults(fn=_reextract)

    p = sub.add_parser("eval", help="answer a CSV of questions into a JSONL file")
    p.add_argument("questions")
    p.add_argument("output")
    p.set_defaults(fn=_eval)

    sub.add_parser(
        "sync-graph", help="reload the graph from cached profiles and facts"
    ).set_defaults(fn=_sync)
    sub.add_parser("check-graph", help="test the Neo4j connection").set_defaults(fn=_check_graph)

    sub.add_parser("check-config", help="show loaded settings (secrets masked)").set_defaults(
        fn=_check_config
    )

    p = sub.add_parser("serve", help="run the API")
    p.add_argument("--host", default="0.0.0.0")  # noqa: S104 - container default
    p.add_argument("--port", type=int, default=8000)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    if args.cmd == "serve":
        import uvicorn

        uvicorn.run(
            "leaseintel.api.app:create_default_app", factory=True, host=args.host, port=args.port
        )
        return
    sys.exit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
