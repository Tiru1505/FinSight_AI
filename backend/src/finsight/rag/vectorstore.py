"""Vector store boundary. ChromaDB in normal use; an in-memory store for tests.

One collection per embedding model and dimension (e.g. `finsight_chunks__gemini-embedding-001-768`),
so vectors from different models are never mixed. ChromaDB is an index only: chunk text and
metadata are mirrored in PostgreSQL, and numbers never come from vector search.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Protocol

from finsight.rag.providers import cosine


@dataclass
class Hit:
    chunk_id: str
    score: float  # cosine similarity, higher is closer
    metadata: dict


class VectorStore(Protocol):
    def upsert(self, ids: list[str], embeddings: list[list[float]], texts: list[str], metadatas: list[dict]) -> None: ...

    def query(self, embedding: list[float], k: int) -> list[Hit]: ...

    def delete_document(self, document_id: str) -> None: ...

    def count(self) -> int: ...


def collection_name(embedder_name: str) -> str:
    return "finsight_chunks__" + re.sub(r"[^a-zA-Z0-9._-]", "-", embedder_name)[:50]


class InMemoryStore:
    def __init__(self):
        self.rows: dict[str, tuple[list[float], str, dict]] = {}

    def upsert(self, ids, embeddings, texts, metadatas):
        for i, e, t, m in zip(ids, embeddings, texts, metadatas):
            self.rows[i] = (e, t, m)

    def query(self, embedding, k):
        scored = [Hit(i, cosine(embedding, e), m) for i, (e, _, m) in self.rows.items()]
        return sorted(scored, key=lambda h: -h.score)[:k]

    def delete_document(self, document_id):
        for i in [i for i, (_, _, m) in self.rows.items() if m.get("document_id") == document_id]:
            del self.rows[i]

    def count(self):
        return len(self.rows)


class ChromaStore:
    def __init__(self, embedder_name: str, host: str | None = None, port: int | None = None, client=None):
        import chromadb

        self.client = client or chromadb.HttpClient(host=host or os.environ.get("CHROMA_HOST", "127.0.0.1"),
                                                    port=int(port or os.environ.get("CHROMA_PORT", 8001)))
        self.collection = self.client.get_or_create_collection(
            collection_name(embedder_name), metadata={"hnsw:space": "cosine", "embedder": embedder_name})

    def upsert(self, ids, embeddings, texts, metadatas):
        if ids:
            self.collection.upsert(ids=ids, embeddings=embeddings, documents=texts, metadatas=metadatas)

    def query(self, embedding, k):
        n = self.collection.count()
        if n == 0:
            return []
        res = self.collection.query(query_embeddings=[embedding], n_results=min(k, n),
                                    include=["metadatas", "distances"])
        return [Hit(i, 1.0 - float(d), m or {}) for i, d, m in
                zip(res["ids"][0], res["distances"][0], res["metadatas"][0])]

    def delete_document(self, document_id):
        self.collection.delete(where={"document_id": document_id})

    def count(self):
        return self.collection.count()
