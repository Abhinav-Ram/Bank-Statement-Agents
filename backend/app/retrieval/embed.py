"""Text embeddings for the chunk index and queries.

local  : fastembed (ONNX on CPU) — default; statement text never leaves the machine.
openai : any OpenAI-compatible /embeddings endpoint (EMBED_BASE_URL / EMBED_API_KEY).
Tests use FakeEmbedder (deterministic, no model, no network).

bge models expect a query prefix for retrieval; `embed_query` adds it for the local provider.
"""

from __future__ import annotations

import hashlib
import math
import re
from functools import lru_cache
from typing import Protocol

from app.config import Settings, get_settings

BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class Embedder(Protocol):
    dim: int

    def embed_docs(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class LocalEmbedder:
    def __init__(self, s: Settings):
        from fastembed import TextEmbedding

        self.model = TextEmbedding(s.embed_model, cache_dir=str(s.embed_cache_dir))
        self.dim = s.embed_dim
        self.prefix = BGE_QUERY_PREFIX if "bge" in s.embed_model.lower() else ""

    def embed_docs(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self.model.embed(texts, batch_size=64)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self.model.embed([self.prefix + text]))).tolist()


class RemoteEmbedder:
    def __init__(self, s: Settings):
        from app.llm.client import LLMClient

        self.client = LLMClient(s)
        self.dim = s.embed_dim

    def embed_docs(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for k in range(0, len(texts), 64):
            out += self.client.embed(texts[k:k + 64])
        return out

    def embed_query(self, text: str) -> list[float]:
        return self.client.embed([text])[0]


class FakeEmbedder:
    """Deterministic bag of hashed character trigrams, L2-normalised. Similar strings get similar
    vectors, which is enough to exercise the index and the fusion logic in tests."""

    def __init__(self, dim: int = 384):
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        t = f"  {re.sub(r'[^a-z0-9 ]', ' ', text.lower())}  "
        for i in range(len(t) - 2):
            h = int(hashlib.md5(t[i:i + 3].encode()).hexdigest()[:8], 16)
            v[h % self.dim] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed_docs(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


@lru_cache
def _cached(provider: str, model: str) -> Embedder:
    s = get_settings()
    return LocalEmbedder(s) if provider == "local" else RemoteEmbedder(s)


def get_embedder() -> Embedder:
    s = get_settings()
    if s.embed_provider == "fake":
        return FakeEmbedder(s.embed_dim)
    e = _cached(s.embed_provider, s.embed_model)
    if e.dim != 384:
        raise ValueError("chunks.embedding is vector(384); change the schema for other sizes")
    return e
