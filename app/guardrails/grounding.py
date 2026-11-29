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


@dataclass
class GroundingResult:
    grounded: bool
    ungrounded: list[float] = field(default_factory=list)


def _to_float(token: str) -> float:
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", token):
        return float(re.sub(r"[.,]", "", token))
    return float(token.replace(",", "."))


def extract_numbers(text: str) -> set[float]:
    nums = {round(_to_float(t), 2) for t in _NUM.findall(text)}
    for y, m, d in _ISO_DATE.findall(text):  # tanggal ISO -> komponen (mis. "3 Desember 2026")
        nums.update({float(y), float(int(m)), float(int(d))})
    return nums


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
        bad.append(n)
    return GroundingResult(grounded=not bad, ungrounded=bad)
