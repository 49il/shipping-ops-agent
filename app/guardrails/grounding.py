"""Pengecekan grounding: angka pada jawaban harus berasal dari hasil tool/RAG atau pesan pengguna."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Angka tidak boleh menempel pada huruf/angka/tanda hubung/garis miring (nomor kontainer, ID booking, dsb.),
# kecuali awalan mata uang "Rp" (mis. "Rp5.400.000"). Lookbehind juga menolak titik/koma agar angka bertitik
# ribuan tidak terpotong dan terbaca sebagian ("5.400.000" -> "400.000").
_NUM = re.compile(
    r"(?:(?<![\w\-/.,])|(?<=[Rr][Pp]))"
    r"(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)"
    r"(?!\w)"
)
_ISO_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
MIN_CHECKED = 10  # angka kecil (hitungan, nomor urut) tidak diperiksa
MIN_OPERAND = 100  # operand minimal untuk pemeriksaan angka turunan (lihat _derivable)
MAX_DERIVE_EVIDENCE = 40  # bukti dengan lebih banyak angka dari ini tidak dipakai untuk menurunkan angka

# Normalisasi format tulisan model sebelum angka diekstrak. Model asli sering memakai spasi tak-putus (U+00A0, U+202F)
# dan tanda hubung khusus (U+2011), menulis "40 ft" / "UN 3480" bila data menulis "40ft" / "UN3480", dan memakai spasi
# sebagai pemisah ribuan ("28 000"). Itu perbedaan penulisan, bukan angka karangan.
_SPACES = re.compile(r"[\u00a0\u2007\u2009\u200a\u202f\u2060]")
_DASHES = re.compile(r"[\u2010-\u2015\u2212]")
_UN_ID = re.compile(r"\bUN[\s\-]?(?=\d)")
_UNIT_FT = re.compile(r"(?<=\d)\s+(?=(?:ft|feet)\b)", re.IGNORECASE)
_SPACE_THOUSANDS = re.compile(r"(?<![\w.,])\d{1,3}(?: \d{3})+(?!\w|[.,]\d)")


def _normalize(text: str) -> str:
    text = _DASHES.sub("-", _SPACES.sub(" ", text))
    text = _UN_ID.sub("UN", text)
    text = _UNIT_FT.sub("", text)
    return _SPACE_THOUSANDS.sub(lambda m: m.group().replace(" ", ""), text)


@dataclass
class GroundingResult:
    grounded: bool
    ungrounded: list[float] = field(default_factory=list)


def _to_float(token: str) -> float:
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", token):
        return float(re.sub(r"[.,]", "", token))
    return float(token.replace(",", "."))


def extract_numbers(text: str) -> set[float]:
    text = _normalize(text)
    nums = {round(_to_float(t), 2) for t in _NUM.findall(text)}
    for y, m, d in _ISO_DATE.findall(text):  # tanggal ISO -> komponen (mis. "3 Desember 2026")
        nums.update({float(y), float(int(m)), float(int(d))})
    return nums


def _derivable(n: float, evidence_nums: set[float]) -> bool:
    """Angka hasil hitungan sederhana (+, -, x, /) dari dua angka bukti, mis. selisih berat atau tarif per kg.

    Model asli sering menjabarkan perhitungan ("240.000 / 2.000 kg = 120 per kg"). Itu bukan angka karangan selama
    persis bisa diturunkan dari data. Dibatasi pada operand >= 100 dan bukti yang tidak terlalu banyak angka, supaya
    kebetulan numerik pada teks panjang (mis. potongan SOP) tidak meloloskan angka karangan.
    """
    ops = sorted(x for x in evidence_nums if x >= MIN_OPERAND)
    if len(ops) > MAX_DERIVE_EVIDENCE:
        return False
    for a in ops:
        for b in ops:
            if a == b:
                continue
            if n in (round(a * b, 2), round(a + b, 2), round(abs(a - b), 2), round(a / b, 2)):
                return True
    return False


def check(answer: str, evidence: list[str]) -> GroundingResult:
    evidence_nums: set[float] = set()
    for chunk in evidence:
        evidence_nums |= extract_numbers(chunk)
    bad: list[float] = []
    for n in sorted(extract_numbers(answer)):
        if n < MIN_CHECKED or n in evidence_nums:
            continue
        # bentuk singkat: "12,5 juta" / "850 ribu"
        if round(n * 1_000_000, 2) in evidence_nums or round(n * 1_000, 2) in evidence_nums:
            continue
        if _derivable(n, evidence_nums):
            continue
        bad.append(n)
    return GroundingResult(grounded=not bad, ungrounded=bad)
