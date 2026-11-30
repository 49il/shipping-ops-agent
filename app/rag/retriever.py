"""Retriever SOP dan Regulasi Operasional menggunakan BM25.

Membaca chunk terstruktur dari app.rag.ingest. Hasil di bawah ambang skor
menghasilkan daftar kosong (sehingga sistem tidak berhalusinasi dan menyatakan
informasi tidak ditemukan). Sitasi dikembalikan dalam format [kode dokumen, Bagian N].
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from rank_bm25 import BM25Okapi

from app import config
from app.rag.ingest import DocumentChunk, load_all_chunks

_STOP = frozenset(
    "yang dan di ke dari untuk dengan atau pada adalah itu ini akan dapat sebagai oleh dalam jika setelah "
    "sebelum paling hanya juga tidak sudah apa bagaimana berapa saya kami anda mau ingin tolong mohon "
    "the of to is a in".split()
)

# Kata-kata penanda domain operasional pelayaran (salah satu wajib ada dalam query)
DOMAIN_ANCHORS = frozenset([
    "kontainer", "petikemas", "kapal", "pelabuhan", "dermaga", "bongkar", "muat",
    "kargo", "delay", "keterlambatan", "klaim", "etd", "eta",
    "booking", "spil", "teu", "damage", "surveyor", "stevedoring", "crane",
    "segel", "reefer", "penumpukan", "free", "time", "dispatcher", "tujuan",
    "impor", "ekspor", "surcharge", "lashing", "hatch"
])

# Kata-kata di luar domain pelayaran operasional yang memastikan query OOD ditolak tanpa hasil
OUT_OF_DOMAIN = frozenset([
    "pesawat", "penerbangan", "bandara", "airline", "flight",
    "kereta", "stasiun", "kai", "bus", "terminal bus", "hotel", "penginapan",
    "presiden", "menteri", "gubernur", "pemilu", "pilpres", "artis", "film",
    "bioskop", "cinema", "ojek", "ojol", "grab", "gojek", "sholat", "solat",
    "bitcoin", "crypto", "saham", "resep", "masak", "cuaca", "hujan"
])

# Kamus sinonim/ekspansi istilah pelayaran agar variasi bahasa operasional tertangkap BM25
SYNONYMS: dict[str, str] = {
    "peti kemas": "kontainer",
    "petikemas": "kontainer",
    "penyok": "rusak kerusakan",
    "pecah": "rusak kerusakan",
    "robek": "rusak kerusakan",
    "dibongkar": "bongkar muat",
}


def expand_query(query: str) -> str:
    low = query.lower()
    for phrase, expansion in SYNONYMS.items():
        if phrase in low:
            low = low.replace(phrase, f"{phrase} {expansion}")
    return low


def tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 1 and t not in _STOP]


@lru_cache(maxsize=1)
def _build_index():
    data_dir = config.BASE_DIR / "data"
    chunks = load_all_chunks(data_dir)
    if not chunks:
        return [], None, set()
    corpus = [tokenize(f"{c.kode_dokumen} {c.judul_bagian} {c.teks}") for c in chunks]
    vocab = set().union(*corpus)
    return chunks, BM25Okapi(corpus), vocab


def reset_cache() -> None:
    _build_index.cache_clear()


def search(query: str, k: int = 3, min_score: float = 1.5) -> list[dict]:
    """Cari potongan dokumen paling relevan.

    Mengembalikan list dict berisi:
      - sitasi: mis. '[SOP-OPS-001, Bagian 4]'
      - kode_dokumen: mis. 'SOP-OPS-001'
      - bagian: mis. 'Bagian 4'
      - judul_bagian: mis. 'Kontainer rusak saat bongkar muat'
      - isi: teks potongan
      - skor: skor BM25
    Jika skor teratas di bawah min_score atau query di luar domain, kembalikan list kosong.
    """
    if not query or not query.strip():
        return []

    # 1. Cek out-of-domain keywords (mis. tiket pesawat, presiden, dsb.)
    raw_tokens = re.findall(r"[a-z0-9]+", query.lower())
    if any(tok in OUT_OF_DOMAIN for tok in raw_tokens):
        return []

    chunks, bm25, vocab = _build_index()
    if not chunks or bm25 is None:
        return []

    expanded = expand_query(query)
    terms = tokenize(expanded)
    if not terms:
        return []

    # Query harus memiliki relevansi topik dengan domain pelayaran operasional
    if not any(t in DOMAIN_ANCHORS for t in terms):
        return []

    # Cek overlap kata kunci inti dengan vocab korpus
    meaningful_terms = [t for t in terms if not t.isdigit()]
    if meaningful_terms and not any(t in vocab for t in meaningful_terms):
        return []

    scores = bm25.get_scores(terms)
    ranked = sorted(zip(chunks, scores), key=lambda x: x[1], reverse=True)

    results: list[dict] = []
    for chunk, score in ranked[:k]:
        if score < min_score:
            continue
        results.append({
            "sitasi": chunk.sitasi,
            "kode_dokumen": chunk.kode_dokumen,
            "bagian": chunk.bagian,
            "judul_bagian": chunk.judul_bagian,
            "isi": chunk.teks,
            "skor": round(score, 2),
            "nama_file": chunk.nama_file
        })
    return results
