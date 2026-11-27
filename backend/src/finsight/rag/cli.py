"""Manage research documents and ask questions from the terminal.

    finsight-docs add report.pdf --source-id infy-q2-fy27 --title "Infosys Q2 FY27 results" \\
        --publisher Infosys --published 2026-10-16 --symbols INFY.NS \\
        --license "Company press release, public; personal research use" [--url https://...]
    finsight-docs list
    finsight-docs delete infy-q2-fy27
    finsight-docs ask "What did Infosys say about guidance?"
    finsight-docs reindex      # rebuild Chroma vectors from the chunks stored in Postgres

Add only documents you're allowed to use. Gemini is used when GEMINI_API_KEY is set in
.env; otherwise offline hashing embeddings and an extractive mock answerer are used.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from sqlalchemy import select


def main(argv: list[str] | None = None) -> int:
    from finsight.db.models import Document
    from finsight.db.session import make_engine, make_session_factory
    from finsight.rag.assistant import answer_question
    from finsight.rag.ingest import DocumentMeta, delete_document, guess_mime, ingest, reindex
    from finsight.rag.providers import make_embedder, make_llm
    from finsight.rag.vectorstore import ChromaStore

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("path", type=Path)
    a.add_argument("--source-id", required=True)
    a.add_argument("--title", required=True)
    a.add_argument("--license", required=True, dest="license_note")
    a.add_argument("--publisher")
    a.add_argument("--url")
    a.add_argument("--published", type=date.fromisoformat)
    a.add_argument("--symbols", default="")
    sub.add_parser("list")
    d = sub.add_parser("delete")
    d.add_argument("source_id")
    sub.add_parser("reindex")
    q = sub.add_parser("ask")
    q.add_argument("question")
    args = p.parse_args(argv)

    factory = make_session_factory(make_engine())
    embedder = make_embedder()
    store = ChromaStore(embedder.name)
    if args.cmd == "add":
        meta = DocumentMeta(source_id=args.source_id, title=args.title, license_note=args.license_note,
                            publisher=args.publisher, url=args.url, published_date=args.published,
                            symbols=[s.strip() for s in args.symbols.split(",") if s.strip()])
        with factory.begin() as s:
            doc = ingest(s, store, embedder, args.path.read_bytes(), guess_mime(args.path.name), meta)
            print(f"ingested {doc.source_id}: {doc.chunk_count} chunks, embeddings {doc.embedding_model}")
            for f in doc.flags:
                print("  flag:", f)
    elif args.cmd == "list":
        with factory() as s:
            for doc in s.scalars(select(Document).order_by(Document.created_at)).all():
                print(f"{doc.source_id:<30} {doc.published_date or 'undated':<11} {doc.chunk_count:>4} chunks  "
                      f"{','.join(doc.symbols):<14} {doc.title}")
    elif args.cmd == "delete":
        with factory.begin() as s:
            print("deleted" if delete_document(s, store, args.source_id) else "not found")
    elif args.cmd == "reindex":
        with factory.begin() as s:
            print(json.dumps(reindex(s, store, embedder)))
    else:
        with factory.begin() as s:
            r = answer_question(s, store, embedder, make_llm(), args.question)
        print(json.dumps({k: r[k] for k in ("answer", "warnings", "provider", "model")}, indent=2))
        for src in r["sources"]:
            print(f"  [{src['label']}] {src['title']} ({src['published_date']}) p.{src['page'] or '-'}"
                  f"{'  (cited)' if src['cited'] else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
