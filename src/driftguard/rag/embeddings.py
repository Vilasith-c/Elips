"""Fast local embeddings with int8 scalar quantization (4x smaller) & zero-PyTorch ONNX/Model2Vec."""

from __future__ import annotations

import hashlib
import re
from typing import Protocol

import numpy as np

TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+(?:\.[0-9]+)*")


def tokenize(text: str) -> list[str]:
    """Code-aware tokenizer splitting snake_case and camelCase identifiers plus versions."""
    out: list[str] = []
    for raw in TOKEN_RE.findall(text):
        low = raw.lower()
        out.append(low)
        if "_" in low:
            out.extend(p for p in low.split("_") if len(p) > 1)
        else:
            parts = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|\d+", raw)
            if len(parts) > 1:
                out.extend(p.lower() for p in parts if len(p) > 1)
    return out


# --- int8 Scalar Quantization (4x smaller disk/RAM, ~99%+ cosine fidelity) ---

def quantize_int8(vec: np.ndarray) -> bytes:
    """Pack float32 vector into 4-byte float32 scale + int8 quantized components."""
    v = np.asarray(vec, dtype=np.float32)
    max_abs = float(np.max(np.abs(v))) if v.size else 0.0
    scale = np.float32(max_abs / 127.0 if max_abs > 0 else 1.0)
    q = np.clip(np.round(v / scale), -127, 127).astype(np.int8)
    return scale.tobytes() + q.tobytes()


def dequantize_int8(blob: bytes, dim: int) -> np.ndarray:
    """Unpack either int8-quantized blob (4 + dim bytes) or legacy float32 blob (4 * dim bytes)."""
    if len(blob) == 4 + dim:
        scale = float(np.frombuffer(blob[:4], dtype=np.float32)[0])
        q = np.frombuffer(blob[4:], dtype=np.int8)
        return q.astype(np.float32) * scale
    if len(blob) == 4 * dim:
        return np.frombuffer(blob, dtype=np.float32).copy()
    return np.zeros(dim, dtype=np.float32)


class Embedder(Protocol):
    name: str
    dim: int

    def embed(self, text: str) -> np.ndarray: ...
    def embed_batch(self, texts: list[str]) -> np.ndarray: ...


class HashedCodeEmbedder:
    """Fast, deterministic 384-d L2-normalized signed feature-hashing embedder (zero-download offline)."""

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim
        self.name = f"hashed-code-{dim}d"

    def embed(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        toks = tokenize(text)
        if not toks:
            return vec
        features = list(toks)
        for i in range(len(toks) - 1):
            features.append(f"{toks[i]}::{toks[i + 1]}")
        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            weight = 1.25 if "::" in feat else 1.0
            vec[idx] += sign * weight
        norm = float(np.linalg.norm(vec))
        if norm > 0:
            vec /= norm
        return vec

    def embed_batch(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return np.vstack([self.embed(t) for t in texts])


class Model2VecEmbedder:
    """Ultra-fast static distilled embeddings (minishlab/potion-base-8M, ~30 MB, 100x-500x faster CPU)."""

    def __init__(self, model_name: str = "minishlab/potion-base-8M") -> None:
        from model2vec import StaticModel  # type: ignore[import-not-found]

        self._model = StaticModel.from_pretrained(model_name)
        self.name = f"model2vec:{model_name}"
        probe = np.asarray(self._model.encode(["probe"])[0], dtype=np.float32)
        self.dim = int(probe.shape[0])

    def embed(self, text: str) -> np.ndarray:
        arr = np.asarray(self._model.encode([text])[0], dtype=np.float32)
        norm = float(np.linalg.norm(arr))
        return arr / norm if norm > 0 else arr

    def embed_batch(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        mat = np.asarray(self._model.encode(texts), dtype=np.float32)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return mat / norms


class FastEmbedEmbedder:
    """INT8 ONNX neural bi-encoder via fastembed (BAAI/bge-small-en-v1.5, ~33 MB, zero PyTorch)."""

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5") -> None:
        from fastembed import TextEmbedding  # type: ignore[import-not-found]

        self._model = TextEmbedding(model_name=model_name)
        self.name = f"fastembed:{model_name}"
        probe = np.asarray(next(iter(self._model.embed(["probe"]))), dtype=np.float32)
        self.dim = int(probe.shape[0])

    def embed(self, text: str) -> np.ndarray:
        arr = np.asarray(next(iter(self._model.embed([text]))), dtype=np.float32)
        norm = float(np.linalg.norm(arr))
        return arr / norm if norm > 0 else arr

    def embed_batch(self, texts: list[str], batch_size: int = 64) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        vecs = [np.asarray(v, dtype=np.float32) for v in self._model.embed(texts, batch_size=batch_size)]
        mat = np.vstack(vecs)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return mat / norms


class SentenceTransformerEmbedder:
    """Optional Hugging Face Feature Extraction embedder (all-MiniLM-L6-v2 / bge-base / unixcoder)."""

    def __init__(self, model_name: str = "sentence-transformers/all-MiniLM-L6-v2") -> None:
        from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]

        self._model = SentenceTransformer(model_name)
        self.name = model_name
        self.dim = int(self._model.get_sentence_embedding_dimension())

    def embed(self, text: str) -> np.ndarray:
        arr = self._model.encode(text, normalize_embeddings=True)
        return np.asarray(arr, dtype=np.float32)

    def embed_batch(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        arr = self._model.encode(texts, normalize_embeddings=True)
        return np.asarray(arr, dtype=np.float32)


class OnnxCrossEncoderReranker:
    """Fast INT8 ONNX cross-encoder reranker via fastembed (opt-in; off by default)."""

    def __init__(self, model_name: str = "Xenova/ms-marco-MiniLM-L-6-v2") -> None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder  # type: ignore[import-not-found]

        self.model_name = model_name
        self._model = TextCrossEncoder(model_name=model_name)

    def rerank(self, query: str, passages: list[tuple[str, str]]) -> dict[str, float]:
        if not passages:
            return {}
        texts = [txt for _, txt in passages]
        scores = list(self._model.rerank(query, texts))
        return {cid: float(sc) for (cid, _), sc in zip(passages, scores, strict=True)}


class FlashRankReranker:
    """Backward-compatible alias delegating to ONNX cross-encoder."""

    def __init__(self, model_name: str = "Xenova/ms-marco-MiniLM-L-6-v2") -> None:
        self.model_name = model_name
        self._backend = OnnxCrossEncoderReranker(model_name=model_name)

    def rerank(self, query: str, passages: list[tuple[str, str]]) -> dict[str, float]:
        return self._backend.rerank(query, passages)


def select_embedder(preference: str = "auto") -> Embedder:
    """Select the best available lightweight embedder with graceful offline fallback."""
    pref = preference.lower().strip()
    if pref == "hashed":
        return HashedCodeEmbedder()
    if pref == "model2vec":
        return Model2VecEmbedder()
    if pref in {"model2vec-retrieval", "potion-retrieval-32m"}:
        return Model2VecEmbedder("minishlab/potion-retrieval-32M")
    if pref == "fastembed":
        return FastEmbedEmbedder()
    # Auto: prefer cached/installed local Model2Vec or FastEmbed only when explicitly requested
    # Default fast zero-download fallback keeps CI/offline startup instant.
    return HashedCodeEmbedder()


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom == 0.0:
        return 0.0
    return float(np.dot(a, b) / denom)
