from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from threading import Lock
from typing import Any, Dict, Optional, Tuple

import httpx
import numpy as np

from .config import OLLAMA_BASE_URL, OLLAMA_CHAT_MODEL, OLLAMA_EMBED_MODEL


class OllamaError(RuntimeError):
    pass


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class OllamaClient:
    base_url: str = OLLAMA_BASE_URL
    chat_model: str = OLLAMA_CHAT_MODEL
    embed_model: str = OLLAMA_EMBED_MODEL
    timeout_s: float = 300.0
    transport: Optional[httpx.BaseTransport] = None  # for tests

    # ---- Telemetry (affichable côté UI) ----
    in_flight: int = 0
    last_ok_at: Optional[str] = None
    last_error: Optional[str] = None
    last_call: Optional[Dict[str, Any]] = None

    # ---- Internal cache/locks ----
    _lock: Lock = field(default_factory=Lock, repr=False)
    _tags_cache: Optional[Dict[str, Any]] = field(default=None, repr=False)
    _tags_cache_at: float = field(default=0.0, repr=False)

    def _client(self, timeout_s: Optional[float] = None) -> httpx.Client:
        return httpx.Client(timeout=(timeout_s or self.timeout_s), transport=self.transport)

    def _begin_call(self) -> float:
        with self._lock:
            self.in_flight += 1
        return time.perf_counter()

    def _end_call(self, kind: str, t0: float, ok: bool, err: Optional[str] = None) -> int:
        ms = int((time.perf_counter() - t0) * 1000)
        with self._lock:
            self.in_flight = max(0, int(self.in_flight) - 1)
            self.last_call = {"kind": kind, "ms": ms, "at": _now_iso()}
            if ok:
                self.last_ok_at = _now_iso()
                self.last_error = None
            else:
                self.last_error = (err or "unknown error")[:500]
        return ms

    def models_dir(self) -> str:
        return (os.environ.get("OLLAMA_MODELS") or "").strip()

    def tags(self, refresh: bool = False, max_age_s: float = 15.0) -> Dict[str, Any]:
        now = time.time()
        if not refresh and self._tags_cache and (now - self._tags_cache_at) < max_age_s:
            return self._tags_cache

        t0 = self._begin_call()
        try:
            with self._client(timeout_s=5.0) as c:
                r = c.get(f"{self.base_url}/api/tags")
                r.raise_for_status()
                data = r.json()
                self._tags_cache = data
                self._tags_cache_at = now
                self._end_call("tags", t0, ok=True)
                return data
        except Exception as e:
            self._end_call("tags", t0, ok=False, err=str(e))
            raise

    def available(self) -> bool:
        try:
            self.tags(refresh=False, max_age_s=10.0)
            return True
        except Exception:
            return False

    def embed(self, text: str) -> np.ndarray:
        """Retourne un vecteur d'embedding (np.float32).

        Compat:
        - API moderne (recommandée): POST /api/embed avec {model, input}
        - API legacy (fallback):      POST /api/embeddings avec {model, prompt} si /api/embed renvoie 404
        """
        text = (text or "").strip()
        if not text:
            return np.zeros((768,), dtype=np.float32)

        t0 = self._begin_call()
        try:
            with self._client() as c:
                emb = None

                # 1) API moderne: /api/embed
                try:
                    payload = {"model": self.embed_model, "input": text}
                    r = c.post(f"{self.base_url}/api/embed", json=payload)
                    if r.status_code == 404:
                        raise httpx.HTTPStatusError("404", request=r.request, response=r)
                    r.raise_for_status()
                    data = r.json()
                    embs = data.get("embeddings")
                    if isinstance(embs, list) and embs:
                        emb = embs[0]
                except httpx.HTTPStatusError as e:
                    if e.response is not None and e.response.status_code == 404:
                        # 2) Fallback: /api/embeddings (legacy)
                        payload = {"model": self.embed_model, "prompt": text}
                        r = c.post(f"{self.base_url}/api/embeddings", json=payload)
                        r.raise_for_status()
                        data = r.json()
                        emb = data.get("embedding")
                    else:
                        raise

                if not emb:
                    raise OllamaError("Réponse embeddings invalide")

                self._end_call("embed", t0, ok=True)
                return np.array(emb, dtype=np.float32)

        except Exception as e:
            self._end_call("embed", t0, ok=False, err=str(e))
            raise OllamaError(str(e))

    def embed_many(self, texts: list[str]) -> list[np.ndarray]:
        """
        Retourne une liste de vecteurs d'embeddings (np.float32).

        - API moderne: un seul POST /api/embed avec input=[...]
        - Fallback legacy: /api/embeddings (une requête par texte)
        """
        raw = [("" if t is None else str(t)).strip() for t in (texts or [])]
        if not raw:
            return []

        idx_nonempty = [i for i, t in enumerate(raw) if t]
        out: list[np.ndarray] = [np.zeros((768,), dtype=np.float32) for _ in raw]
        if not idx_nonempty:
            return out

        inputs = [raw[i] for i in idx_nonempty]
        t0 = self._begin_call()
        try:
            with self._client() as c:
                vecs: list[np.ndarray] = []
                try:
                    payload = {"model": self.embed_model, "input": inputs}
                    r = c.post(f"{self.base_url}/api/embed", json=payload)
                    if r.status_code == 404:
                        raise httpx.HTTPStatusError("404", request=r.request, response=r)
                    r.raise_for_status()
                    data = r.json()
                    embs = data.get("embeddings")
                    if not isinstance(embs, list) or not embs:
                        raise OllamaError("RÃ©ponse embeddings invalide")
                    vecs = [np.array(e, dtype=np.float32) for e in embs[: len(inputs)]]
                    if len(vecs) < len(inputs):
                        raise OllamaError("RÃ©ponse embeddings incomplÃ¨te")
                except httpx.HTTPStatusError as e:
                    if e.response is None or e.response.status_code != 404:
                        raise
                    for txt in inputs:
                        payload = {"model": self.embed_model, "prompt": txt}
                        r = c.post(f"{self.base_url}/api/embeddings", json=payload)
                        r.raise_for_status()
                        data = r.json()
                        emb = data.get("embedding")
                        if not emb:
                            raise OllamaError("RÃ©ponse embeddings invalide")
                        vecs.append(np.array(emb, dtype=np.float32))

                for idx, v in zip(idx_nonempty, vecs):
                    out[idx] = v

                self._end_call("embed_many", t0, ok=True)
                return out
        except Exception as e:
            self._end_call("embed_many", t0, ok=False, err=str(e))
            raise OllamaError(str(e))

    def generate(self, system: str, prompt: str, temperature: float = 0.2) -> str:
        payload = {
            "model": self.chat_model,
            "system": system,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": float(temperature)},
        }
        t0 = self._begin_call()
        try:
            with self._client() as c:
                r = c.post(f"{self.base_url}/api/generate", json=payload)
                r.raise_for_status()
                data = r.json()
                self._end_call("generate", t0, ok=True)
                return (data.get("response") or "").strip()
        except Exception as e:
            self._end_call("generate", t0, ok=False, err=str(e))
            raise OllamaError(str(e))

    def selftest(self) -> Dict[str, Any]:
        """Exécute un vrai appel Ollama (embeddings) et renvoie latence/dim."""
        t0 = time.perf_counter()
        ok = False
        err = None
        try:
            v = self.embed("ping")
            ok = True
            ms = int((time.perf_counter() - t0) * 1000)
            return {"ok": True, "kind": "embed", "ms": ms, "dim": int(v.size), "model": self.embed_model}
        except Exception as e:
            err = str(e)
            ms = int((time.perf_counter() - t0) * 1000)
            return {"ok": False, "kind": "embed", "ms": ms, "error": err[:500]}

    def status(self) -> Dict[str, Any]:
        reachable = self.available()
        tags = None
        models_count = None
        if reachable:
            try:
                tags = self.tags(refresh=False, max_age_s=30.0)
                models_count = len(tags.get("models", []) or [])
            except Exception:
                pass

        with self._lock:
            return {
                "reachable": bool(reachable),
                "ollama_base_url": self.base_url,
                "chat_model": self.chat_model,
                "embed_model": self.embed_model,
                "models_count": models_count,
                "models_dir": self.models_dir(),
                "last_ok_at": self.last_ok_at,
                "last_error": self.last_error,
                "in_flight": int(self.in_flight),
                "last_call": self.last_call,
            }


def parse_strict_json(raw: str) -> Dict[str, Any]:
    """
    Extrait un JSON d'une réponse LLM. Best-effort.
    """
    raw = (raw or "").strip()
    m = re.search(r"\{.*\}", raw, flags=re.S)
    jtxt = m.group(0) if m else raw
    return json.loads(jtxt)


def classify_email_topic(client: OllamaClient, topic: str, email: Dict[str, Any]) -> Dict[str, Any]:
    system = (
        "Tu es un assistant de triage d'emails. "
        "Détermine si l'email est pertinent pour un thème donné. "
        "Réponds STRICTEMENT en JSON avec les clés: label (0/1), score (0.0-1.0), rationale (<=200 caractères)."
    )

    text = (
        f"THEME: {topic}\n"
        f"SUBJECT: {email.get('subject','')}\n"
        f"FROM: {email.get('sender','')}\n"
        f"TO: {email.get('to_','')}\n"
        f"DATE: {email.get('date','')}\n"
        f"SNIPPET: {email.get('snippet','')}\n"
        f"BODY_PREVIEW:\n{(email.get('body') or '')[:1200]}\n"
    )

    raw = client.generate(system=system, prompt=text)

    try:
        data = parse_strict_json(raw)
        label = 1 if int(data.get("label", 0)) else 0
        score = float(data.get("score", 0.0))
        rationale = str(data.get("rationale", "")).strip()[:200]
        score = max(0.0, min(1.0, score))
        return {"label": label, "score": score, "rationale": rationale}
    except Exception:
        return {"label": 0, "score": 0.0, "rationale": raw[:200]}


def normalize(v: np.ndarray) -> np.ndarray:
    v = v.astype(np.float32)
    n = float(np.linalg.norm(v) + 1e-12)
    return v / n
