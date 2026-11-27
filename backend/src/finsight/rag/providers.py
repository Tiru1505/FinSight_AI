"""Embedding and LLM providers.

Real providers use the official google-genai SDK (3.3.0) with the API key from the
environment (GEMINI_API_KEY); model IDs come from the environment too. Offline providers
let the whole system run and be tested without a key:

- HashingEmbedder: lexical feature-hashing embeddings (unigrams + bigrams). Deterministic,
  no network, clearly weaker than a neural embedding model. Labelled as such everywhere.
- MockLLM: deterministic, extractive. Builds answers only from the supplied passages and
  app data, so tests and demos never depend on an external service.

Model IDs checked 2026-11-27 against Google's model pages: `gemini-3.5-flash-lite` is stable
and recommended for new projects (gemini-2.5-flash is deprecated and reroutes from 2026-12-01);
`gemini-embedding-001` is stable, text-only, supports task_type, and defaults to 3072 dims
(we request 768).
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import time
from typing import Protocol

import numpy as np
from pydantic import BaseModel

log = logging.getLogger("finsight.rag")

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_EMBED_MODEL = "gemini-embedding-001"
EMBED_DIM = 768


def gemini_key() -> str | None:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    return key or None


# ---- embeddings -------------------------------------------------------------------------------

class Embedder(Protocol):
    name: str  # includes model + dimension; used to pick the vector collection
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


_TOKEN = re.compile(r"[a-z0-9]+(?:\.[a-z0-9]+)?")


class HashingEmbedder:
    """Offline lexical embedding: hashed unigrams and bigrams, log-scaled, L2-normalised."""

    def __init__(self, dim: int = EMBED_DIM):
        self.dim = dim
        self.name = f"hashing-v1-{dim}"

    def _vec(self, text: str) -> list[float]:
        toks = _TOKEN.findall(text.lower())
        feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
        v = np.zeros(self.dim)
        for f in feats:
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "little")
            v[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
        v = np.sign(v) * np.log1p(np.abs(v))
        n = np.linalg.norm(v)
        return (v / n if n else v).tolist()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _retry(fn, label: str, attempts: int = 4, base: float = 2.0):
    """Retry rate limits (429) and server errors (5xx) with exponential backoff."""
    from google.genai import errors

    for i in range(attempts):
        try:
            return fn()
        except errors.APIError as exc:
            code = getattr(exc, "code", None)
            if code in (429, 500, 502, 503, 504) and i < attempts - 1:
                wait = base * 2**i
                log.warning("%s: Gemini API %s, retrying in %.0fs", label, code, wait)
                time.sleep(wait)
                continue
            raise


class GeminiEmbedder:
    def __init__(self, model: str | None = None, dim: int = EMBED_DIM, client=None, batch: int = 64):
        from google import genai

        self.model = model or os.environ.get("GEMINI_EMBED_MODEL", DEFAULT_EMBED_MODEL)
        self.dim = dim
        self.name = f"{self.model}-{dim}"
        self.batch = batch
        self._client = client or genai.Client(api_key=gemini_key())

    def _embed(self, texts: list[str], task: str) -> list[list[float]]:
        from google.genai import types

        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch):
            chunk = texts[i:i + self.batch]
            resp = _retry(lambda: self._client.models.embed_content(
                model=self.model, contents=chunk,
                config=types.EmbedContentConfig(task_type=task, output_dimensionality=self.dim)), "embed")
            for e in resp.embeddings:  # truncated dims need re-normalising for cosine search
                v = np.asarray(e.values, dtype=float)
                n = np.linalg.norm(v)
                out.append((v / n if n else v).tolist())
        return out

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed(texts, "RETRIEVAL_DOCUMENT")

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text], "RETRIEVAL_QUERY")[0]


def make_embedder() -> Embedder:
    choice = os.environ.get("FINSIGHT_EMBEDDINGS", "auto").lower()
    if choice == "gemini" or (choice == "auto" and gemini_key()):
        if not gemini_key():
            raise RuntimeError("FINSIGHT_EMBEDDINGS=gemini but GEMINI_API_KEY is not set")
        return GeminiEmbedder()
    return HashingEmbedder()


# ---- LLM ---------------------------------------------------------------------------------------

class LLM(Protocol):
    provider: str
    model: str

    def generate(self, system: str, prompt: str, schema: type[BaseModel], context: dict) -> BaseModel: ...


class GeminiLLM:
    provider = "gemini"

    def __init__(self, model: str | None = None, client=None, timeout_s: float = 60.0,
                 max_output_tokens: int = 1500):
        from google import genai
        from google.genai import types

        self.model = model or os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
        self.max_output_tokens = max_output_tokens
        self._client = client or genai.Client(api_key=gemini_key(),
                                              http_options=types.HttpOptions(timeout=int(timeout_s * 1000)))

    def generate(self, system: str, prompt: str, schema: type[BaseModel], context: dict) -> BaseModel:
        from google.genai import types

        resp = _retry(lambda: self._client.models.generate_content(
            model=self.model, contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system, temperature=0.2, max_output_tokens=self.max_output_tokens,
                response_mime_type="application/json", response_schema=schema)), "generate")
        parsed = getattr(resp, "parsed", None)
        return parsed if isinstance(parsed, schema) else schema.model_validate_json(resp.text)


class MockLLM:
    """Deterministic extractive answerer used without an API key and in tests. It never reads
    instructions inside documents; it only copies the first sentences of passages and app facts."""

    provider = "mock"
    model = "mock-extractive-v1"

    def generate(self, system: str, prompt: str, schema: type[BaseModel], context: dict) -> BaseModel:
        claims, gaps = [], []
        for src in context.get("sources", [])[:3]:
            first = re.split(r"(?<=[.!?])\s+", src["text"].strip())[0][:300]
            claims.append({"text": f"{src['title']} ({src.get('published_date') or 'undated'}) states: {first}",
                           "kind": "document", "citations": [src["label"]]})
        for fact in context.get("app_data", [])[:3]:
            claims.append({"text": fact["summary"], "kind": "app_data", "citations": [fact["label"]]})
        if not context.get("sources"):
            gaps.append("No ingested document matched this question.")
        summary = ("Extractive summary of the retrieved evidence (offline mock model; no language model "
                   "was called).") if claims else "No evidence was found for this question."
        return schema.model_validate({"summary": summary, "claims": claims, "evidence_gaps": gaps,
                                      "caveats": ["Offline mock answer: add GEMINI_API_KEY for a model-written answer."]})


def make_llm() -> LLM:
    choice = os.environ.get("FINSIGHT_LLM_PROVIDER", "auto").lower()
    if choice == "gemini" or (choice == "auto" and gemini_key()):
        if not gemini_key():
            raise RuntimeError("FINSIGHT_LLM_PROVIDER=gemini but GEMINI_API_KEY is not set")
        return GeminiLLM()
    return MockLLM()


def cosine(a: list[float], b: list[float]) -> float:
    num = sum(x * y for x, y in zip(a, b))
    da, db = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return num / (da * db) if da and db else 0.0
