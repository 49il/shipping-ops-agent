"""Retriever SOP: BM25 atas potongan per bagian ("## SOP-xx Judul") dari file markdown.

Hasil di bawah SOP_MIN_SCORE dibuang, sehingga pertanyaan di luar cakupan menghasilkan daftar kosong
(agent lalu menjawab "tidak tahu" dan menawarkan eskalasi).
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from rank_bm25 import BM25Okapi

from app import config

_HEAD = re.compile(r"^##\s+(SOP-\d+)\s+(.+?)\s*$")
_STOP = frozenset(
    "yang dan di ke dari untuk dengan atau pada adalah itu ini akan dapat sebagai oleh dalam jika setelah "
    "sebelum paling hanya juga tidak sudah apa bagaimana berapa saya kami anda mau ingin tolong mohon "
    "the of to is a in".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 1 and t not in _STOP]


@lru_cache(maxsize=4)
def _build(path: str):
    p = Path(path)
    if not p.exists():
        return [], None
    chunks: list[dict] = []
    current: dict | None = None
    for line in p.read_text(encoding="utf-8").splitlines():
        m = _HEAD.match(line)
        if m:
            current = {"id": m.group(1), "judul": f"{m.group(1)} {m.group(2)}", "baris": []}
            chunks.append(current)
        elif current is not None and line.strip():
            current["baris"].append(line.strip())
    if not chunks:
        return [], None
    for c in chunks:
        c["teks"] = " ".join(c.pop("baris"))
    return chunks, BM25Okapi([tokenize(c["judul"] + " " + c["teks"]) for c in chunks])


def reset_cache() -> None:
    _build.cache_clear()


def search(query: str, k: int = 3, min_score: float | None = None) -> list[dict]:
    chunks, bm25 = _build(str(config.SOP_FILE))
    terms = tokenize(query)
    if not chunks or bm25 is None or not terms:
        return []
    threshold = config.SOP_MIN_SCORE if min_score is None else min_score
    ranked = sorted(zip(chunks, bm25.get_scores(terms)), key=lambda x: x[1], reverse=True)
    return [
        {"id": c["id"], "judul": c["judul"], "teks": c["teks"], "skor": float(s)}
        for c, s in ranked[:k]
        if s >= threshold
    ]
