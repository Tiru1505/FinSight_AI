"""Document ingestion: parse -> chunk with overlap -> flag suspicious text -> embed -> store.

Sources are documents the user provides (public filings, reports, news they are allowed to
use). There is no web scraping. Every document records its source, publisher, dates, SHA-256,
rights/licence note and the chunking + embedding settings used. Re-ingesting the same
`source_id` replaces the previous version; deleting removes it from PostgreSQL and ChromaDB.
"""

from __future__ import annotations

import hashlib
import io
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from html.parser import HTMLParser

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from finsight.db.models import Document, DocumentChunk
from finsight.rag.providers import Embedder
from finsight.rag.vectorstore import VectorStore

CHUNKING_VERSION = "chunk-v1"
MAX_BYTES = 20 * 1024 * 1024
SUPPORTED = {"application/pdf": "pdf", "text/plain": "text", "text/markdown": "text", "text/html": "html"}

# Text that tries to instruct an AI. Flagged and shown to users; such chunks stay as data.
INJECTION_PATTERNS = [
    r"ignore (all |any )?(the )?(previous|prior|above) (instructions|prompts?)",
    r"disregard (all |the )?(previous|prior|above|system)",
    r"you are now", r"system prompt", r"new instructions?:", r"act as (an? )?",
    r"reveal (your|the) (instructions|prompt|api key|secrets?)",
    r"(output|respond with|say) only", r"do not (cite|mention) (sources|the documents?)",
]
_INJ = re.compile("|".join(INJECTION_PATTERNS), re.IGNORECASE)


@dataclass(frozen=True)
class ChunkConfig:
    size: int = 1200  # characters (~250-300 tokens)
    overlap: int = 200
    version: str = CHUNKING_VERSION


@dataclass
class DocumentMeta:
    source_id: str
    title: str
    license_note: str  # e.g. "Company press release, public; internal research use"
    publisher: str | None = None
    url: str | None = None
    published_date: date | None = None
    symbols: list[str] = field(default_factory=list)


@dataclass
class Chunk:
    ordinal: int
    page: int | None
    text: str
    char_start: int
    char_end: int
    suspicious: bool


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self._skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag in ("p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def parse(content: bytes, mime: str) -> list[tuple[int | None, str]]:
    """Return [(page number or None, text)]."""
    kind = SUPPORTED.get(mime)
    if kind is None:
        raise ValueError(f"unsupported file type {mime!r}; use PDF, plain text, Markdown or HTML")
    if kind == "pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        return [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
    text = content.decode("utf-8", errors="replace")
    if kind == "html":
        p = _Text()
        p.feed(text)
        text = "".join(p.parts)
    return [(None, text)]


def _normalise(text: str) -> str:
    text = re.sub(r"[ \t\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def chunk_pages(pages: list[tuple[int | None, str]], cfg: ChunkConfig = ChunkConfig()) -> list[Chunk]:
    """Fixed-size windows with overlap, preferring to break at paragraph or sentence ends.
    Chunks never span pages, so page citations stay exact."""
    if cfg.overlap >= cfg.size:
        raise ValueError("overlap must be smaller than size")
    out: list[Chunk] = []
    for page, raw in pages:
        text = _normalise(raw)
        start = 0
        while start < len(text):
            end = min(len(text), start + cfg.size)
            if end < len(text):
                window = text[start:end]
                cut = max(window.rfind("\n\n"), window.rfind(". "))
                if cut > cfg.size // 2:
                    end = start + cut + 1
            piece = text[start:end].strip()
            if piece:
                out.append(Chunk(len(out), page, piece, start, end, bool(_INJ.search(piece))))
            if end >= len(text):
                break
            start = max(end - cfg.overlap, start + 1)
    return out


def guess_mime(filename: str) -> str:
    f = filename.lower()
    if f.endswith(".pdf"):
        return "application/pdf"
    if f.endswith((".html", ".htm")):
        return "text/html"
    if f.endswith(".md"):
        return "text/markdown"
    if f.endswith(".txt"):
        return "text/plain"
    return "application/octet-stream"  # rejected by parse(): never ingest unknown binary as text


def delete_document(session: Session, store: VectorStore, source_id: str) -> bool:
    doc = session.scalar(select(Document).where(Document.source_id == source_id))
    if doc is None:
        return False
    store.delete_document(doc.id)
    session.execute(delete(Document).where(Document.id == doc.id))  # chunks cascade
    return True


def ingest(session: Session, store: VectorStore, embedder: Embedder, content: bytes, mime: str,
           meta: DocumentMeta, cfg: ChunkConfig = ChunkConfig()) -> Document:
    if not meta.license_note.strip():
        raise ValueError("a rights/licence note is required (where the document came from and how it may be used)")
    if len(content) > MAX_BYTES:
        raise ValueError(f"file too large ({len(content)} bytes; limit {MAX_BYTES})")
    pages = parse(content, mime)
    chunks = chunk_pages(pages, cfg)
    if not chunks:
        raise ValueError("no text could be extracted (scanned PDFs need OCR first)")
    # Embed BEFORE touching the old version, so a failure (network, rate limit) leaves it intact.
    vectors = embedder.embed_documents([c.text for c in chunks])
    delete_document(session, store, meta.source_id)  # re-ingest replaces the old version

    doc_id = str(uuid.uuid4())
    flags = [f"chunk {c.ordinal} contains instruction-like text (treated as data)" for c in chunks if c.suspicious]
    doc = Document(
        id=doc_id, source_id=meta.source_id, title=meta.title, publisher=meta.publisher, url=meta.url,
        published_date=meta.published_date, retrieved_at=datetime.now(timezone.utc),
        sha256=hashlib.sha256(content).hexdigest(), license_note=meta.license_note,
        symbols=[s.upper() for s in meta.symbols], mime_type=mime,
        pages=len(pages) if SUPPORTED[mime] == "pdf" else None, chunk_count=len(chunks),
        embedding_model=embedder.name, chunking=asdict(cfg), flags=flags)
    session.add(doc)
    session.flush()
    ids = [f"{doc_id}:{c.ordinal}" for c in chunks]
    session.add_all([DocumentChunk(id=i, document_id=doc_id, ordinal=c.ordinal, page=c.page, text=c.text,
                                   char_start=c.char_start, char_end=c.char_end, suspicious=c.suspicious)
                     for i, c in zip(ids, chunks)])
    store.upsert(ids, vectors, [c.text for c in chunks], [
        {"document_id": doc_id, "source_id": meta.source_id, "ordinal": c.ordinal, "page": c.page or 0,
         "symbols": ",".join(doc.symbols), "suspicious": c.suspicious} for c in chunks])
    return doc


def reindex(session: Session, store: VectorStore, embedder: Embedder, batch: int = 64) -> dict:
    """Rebuild the vector store from Postgres, the source of truth for chunk text.

    Use after losing the Chroma volume or switching embedding model. Each document is
    re-embedded and upserted under its existing chunk ids, so running it twice is harmless.
    """
    docs = session.scalars(select(Document).order_by(Document.created_at)).all()
    chunks_done = 0
    for doc in docs:
        rows = session.scalars(select(DocumentChunk).where(DocumentChunk.document_id == doc.id)
                               .order_by(DocumentChunk.ordinal)).all()
        for i in range(0, len(rows), batch):
            part = rows[i:i + batch]
            vectors = embedder.embed_documents([c.text for c in part])
            store.upsert([c.id for c in part], vectors, [c.text for c in part], [
                {"document_id": doc.id, "source_id": doc.source_id, "ordinal": c.ordinal, "page": c.page or 0,
                 "symbols": ",".join(doc.symbols), "suspicious": c.suspicious} for c in part])
        chunks_done += len(rows)
        doc.embedding_model = embedder.name
    return {"documents": len(docs), "chunks": chunks_done, "embedding_model": embedder.name,
            "vector_count": store.count()}
