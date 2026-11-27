"""Research assistant and document routes.

Documents are uploaded by the local user (no scraping). The assistant answers from retrieved
passages plus read-only app data, with validated citations. Providers come from the
environment: Gemini when GEMINI_API_KEY is set, otherwise the offline mock + hashing
embeddings (clearly labelled). Secrets never reach the browser.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Path, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finsight.api.deps import get_session, require_admin, require_api_key
from finsight.core.errors import ApiError
from finsight.db.models import Document
from finsight.rag.assistant import MAX_QUESTION_CHARS, answer_question
from finsight.rag.ingest import MAX_BYTES, SUPPORTED, DocumentMeta, delete_document, guess_mime, ingest
from finsight.rag.providers import gemini_key, make_embedder, make_llm

router = APIRouter(prefix="/api/v1", tags=["assistant"], dependencies=[Depends(require_api_key)])
SessionDep = Annotated[Session, Depends(get_session)]
SOURCE_ID = r"^[A-Za-z0-9._\-]{1,128}$"


class QueryIn(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    symbols: list[str] | None = Field(default=None, max_length=8)


def _rag(request: Request):
    """Embedder, LLM and vector store, created once per API process."""
    st = request.app.state
    if getattr(st, "rag", None) is None:
        from finsight.rag.vectorstore import ChromaStore
        embedder = make_embedder()
        try:
            store = ChromaStore(embedder.name)
        except Exception as exc:
            raise ApiError(503, "vector_store_unavailable",
                           "ChromaDB is not reachable. Start it with `docker compose up -d chroma`.") from exc
        st.rag = (embedder, make_llm(), store)
    return st.rag


def _doc_out(d: Document) -> dict:
    return {"source_id": d.source_id, "title": d.title, "publisher": d.publisher, "url": d.url,
            "published_date": str(d.published_date) if d.published_date else None,
            "retrieved_at": d.retrieved_at.isoformat(), "sha256": d.sha256, "license_note": d.license_note,
            "symbols": d.symbols, "mime_type": d.mime_type, "pages": d.pages, "chunk_count": d.chunk_count,
            "embedding_model": d.embedding_model, "chunking": d.chunking, "flags": d.flags}


@router.get("/assistant/status", summary="Which providers are active (no secrets)")
def status(request: Request, session: SessionDep) -> dict:
    try:
        embedder, llm, store = _rag(request)
        chroma, n_vectors = "ok", store.count()
    except ApiError as exc:
        return {"provider": None, "model": None, "embedding_model": None, "gemini_key_configured": bool(gemini_key()),
                "vector_store": exc.message, "documents": session.scalar(select(func.count()).select_from(Document)),
                "vectors": None}
    return {"provider": llm.provider, "model": llm.model, "embedding_model": embedder.name,
            "gemini_key_configured": bool(gemini_key()), "vector_store": chroma,
            "documents": session.scalar(select(func.count()).select_from(Document)), "vectors": n_vectors}


@router.post("/assistant/query", summary="Ask a grounded research question")
def query(request: Request, session: SessionDep, body: QueryIn) -> dict:
    embedder, llm, store = _rag(request)
    try:
        result = answer_question(session, store, embedder, llm, body.question, body.symbols)
    except ValueError as exc:
        raise ApiError(400, "invalid_question", str(exc)) from exc
    except Exception as exc:  # provider failure: explicit error, never a made-up answer
        session.rollback()
        code = getattr(exc, "code", None)
        if code == 429:
            raise ApiError(429, "rate_limited", "The Gemini API rate limit was reached. Try again shortly.") from exc
        raise ApiError(502, "llm_unavailable", f"The language model call failed ({type(exc).__name__}).") from exc
    session.commit()
    return result


@router.get("/documents", summary="Ingested documents (optionally for one symbol)")
def list_documents(session: SessionDep, symbol: Annotated[str | None, Query(max_length=32)] = None) -> dict:
    docs = session.scalars(select(Document).order_by(Document.published_date.desc().nullslast(),
                                                     Document.created_at.desc())).all()
    if symbol:
        docs = [d for d in docs if symbol.upper() in d.symbols]
    return {"items": [_doc_out(d) for d in docs]}


@router.post("/documents", status_code=201, summary="Upload a document you are allowed to use",
             dependencies=[Depends(require_admin)])
async def upload_document(
    request: Request, session: SessionDep,
    file: UploadFile = File(...),
    source_id: str = Form(..., pattern=SOURCE_ID),
    title: str = Form(..., min_length=1, max_length=512),
    license_note: str = Form(..., min_length=3, max_length=1024),
    publisher: str | None = Form(None, max_length=256),
    url: str | None = Form(None, max_length=1024),
    published_date: date | None = Form(None),
    symbols: str = Form("", max_length=200, description="comma-separated, e.g. AAPL,MSFT"),
) -> dict:
    content = await file.read(MAX_BYTES + 1)
    mime = file.content_type if file.content_type in SUPPORTED else guess_mime(file.filename or "")
    meta = DocumentMeta(source_id=source_id, title=title, license_note=license_note, publisher=publisher, url=url,
                        published_date=published_date, symbols=[s.strip() for s in symbols.split(",") if s.strip()])
    embedder, _, store = _rag(request)
    try:
        doc = ingest(session, store, embedder, content, mime, meta)
    except ValueError as exc:
        session.rollback()
        raise ApiError(400, "invalid_document", str(exc)) from exc
    session.commit()
    return _doc_out(doc)


@router.delete("/documents/{source_id}", summary="Delete a document and its vectors",
               dependencies=[Depends(require_admin)])
def remove_document(request: Request, session: SessionDep,
                    source_id: Annotated[str, Path(pattern=SOURCE_ID)]) -> dict:
    _, _, store = _rag(request)
    if not delete_document(session, store, source_id):
        raise ApiError(404, "not_found", f"No document with source_id {source_id!r}.")
    session.commit()
    return {"deleted": source_id}
