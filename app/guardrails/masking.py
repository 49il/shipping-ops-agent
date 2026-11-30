"""Deteksi dan penyamaran PII (pseudonymization yang bisa dipulihkan + redaksi permanen untuk log).

Jenis: NIK (tervalidasi), NPWP, kartu (Luhn), rekening (kontekstual), email, telepon (HP + telepon rumah),
nama orang (honorifik, label kontak, dan nama yang dikenal dari database), alamat jalan.
Nomor kontainer/BL/booking sengaja BUKAN PII dan tidak disamarkan.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    type: str
    value: str


_PRIORITY = {"NIK": 0, "KARTU": 1, "NPWP": 2, "REKENING": 3, "EMAIL": 4, "PHONE": 5, "PERSON": 6, "ALAMAT": 7}
RESTORABLE = frozenset({"PERSON", "PHONE", "EMAIL", "ALAMAT"})
NEVER_RESTORE = frozenset({"NIK", "KARTU", "NPWP", "REKENING"})

_EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_NIK = re.compile(r"(?<!\d)\d{16}(?!\d)")
_NPWP = re.compile(r"(?<!\d)\d{2}\.\d{3}\.\d{3}\.\d-\d{3}\.\d{3}(?!\d)")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_REK = re.compile(r"(?i)(?:no\.?\s*rek(?:ening)?\.?|rekening|account\s*(?:no\.?|number)?|norek)[\s:.#-]*(\d[\d -]{6,22}\d)")
_PHONE = re.compile(r"(?<![\w+])(?:\+62|62|0)[\s-]?8\d{1,2}(?:[\s-]?\d{2,5}){2,3}(?!\d)")
_LANDLINE = re.compile(r"(?<![\w+])\(?0(?:21|22|24|31|61|411|274|251)\)?[\s-]?\d{6,8}(?!\d)")
_HONOR = re.compile(
    r"\b(?i:bapak|bpk|ibu|sdr|sdri|saudara|saudari|pak|bu|mr|mrs|ms|dr|ir)\.?\s+"
    r"([A-Z][a-zA-Z'’-]+(?:\s+[A-Z][a-zA-Z'’-]+){0,2})")
_CONTACT = re.compile(
    r"(?i:\b(?:kontak|pic|a\.n\.?|atas\s+nama|nama\s+kontak|penerima))\s*[:\-]?\s*"
    r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2})")
_ADDR = re.compile(r"\b(?i:jl|jln|jalan|gg)\.?\s+[A-Z0-9][A-Za-z0-9 .'\-]{1,60}")
_TOKEN = re.compile(r"\[([A-Z]+)_\d+\]")

_PROVINCES = {11, 12, 13, 14, 15, 16, 17, 18, 19, 21, 31, 32, 33, 34, 35, 36, 51, 52, 53, 61, 62, 63, 64, 65,
              71, 72, 73, 74, 75, 76, 81, 82, 91, 92, 93, 94, 95, 96}


def _valid_nik(v: str) -> bool:
    if int(v[:2]) not in _PROVINCES:
        return False
    day, month = int(v[6:8]), int(v[8:10])
    if day > 40:  # perempuan: tanggal + 40
        day -= 40
    return 1 <= day <= 31 and 1 <= month <= 12


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
    return total % 10 == 0


def _valid_phone(v: str, landline: bool = False) -> bool:
    digits = re.sub(r"\D", "", v)
    if digits.startswith("62"):
        digits = "0" + digits[2:]
    return (9 <= len(digits) <= 12) if landline else (10 <= len(digits) <= 13)


def norm_value(typ: str, value: str) -> str:
    """Bentuk kanonik nilai PII (dipakai agar nilai yang sama selalu mendapat token yang sama)."""
    if typ in ("PHONE", "NIK", "KARTU", "REKENING"):
        digits = re.sub(r"\D", "", value)
        return ("0" + digits[2:]) if typ == "PHONE" and digits.startswith("62") else digits
    if typ == "EMAIL":
        return value.lower().strip()
    return re.sub(r"\s+", " ", value.lower()).strip()


def detect(text: str, known_persons: Iterable[str] = ()) -> list[Span]:
    cands: list[Span] = []

    def add(m: re.Match[str], typ: str, group: int = 0) -> None:
        cands.append(Span(m.start(group), m.end(group), typ, m.group(group)))

    for m in _NIK.finditer(text):
        if _valid_nik(m.group()):
            add(m, "NIK")
    for m in _NPWP.finditer(text):
        add(m, "NPWP")
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            add(m, "KARTU")
    for m in _REK.finditer(text):
        add(m, "REKENING", 1)
    for m in _EMAIL.finditer(text):
        add(m, "EMAIL")
    for m in _PHONE.finditer(text):
        if _valid_phone(m.group()):
            add(m, "PHONE")
    for m in _LANDLINE.finditer(text):
        if _valid_phone(m.group(), landline=True):
            add(m, "PHONE")
    for m in _HONOR.finditer(text):
        add(m, "PERSON")
    for m in _CONTACT.finditer(text):
        add(m, "PERSON", 1)
    for name in known_persons:
        for m in re.finditer(r"\b" + re.escape(name) + r"\b", text, re.IGNORECASE):
            add(m, "PERSON")
    for m in _ADDR.finditer(text):
        raw = m.group()
        trimmed = raw.rstrip(" .-'")
        cands.append(Span(m.start(), m.start() + len(trimmed), "ALAMAT", trimmed))
    return _resolve(text, cands)


def _resolve(text: str, cands: list[Span]) -> list[Span]:
    """Pilih span tanpa tumpang tindih; prioritas jenis menang, span prioritas rendah dipotong bila perlu."""
    accepted: list[Span] = []
    for c in sorted(cands, key=lambda s: (_PRIORITY[s.type], s.start)):
        overlaps = [a for a in accepted if not (c.end <= a.start or c.start >= a.end)]
        if not overlaps:
            accepted.append(c)
            continue
        first = min(o.start for o in overlaps)
        if c.start < first:  # hanya ekornya yang bertabrakan -> potong
            end = len(text[:first].rstrip())
            if end - c.start >= 5:
                accepted.append(Span(c.start, end, c.type, text[c.start:end]))
    return sorted(accepted, key=lambda s: s.start)


class PIIMasker:
    """Pseudonymization per sesi: nilai sama -> token sama, bisa dipulihkan (kecuali jenis sensitif)."""

    def __init__(self, known_persons: Iterable[str] = ()):
        self.known_persons = [p for p in known_persons if p]
        self._fwd: dict[tuple[str, str], str] = {}
        self._rev: dict[str, str] = {}
        self._counts: Counter[str] = Counter()

    def _token(self, span: Span) -> str:
        key = (span.type, norm_value(span.type, span.value))
        if key not in self._fwd:
            self._counts[span.type] += 1
            token = f"[{span.type}_{self._counts[span.type]}]"
            self._fwd[key] = token
            self._rev[token] = span.value
        return self._fwd[key]

    def to_dict(self) -> dict:
        return {
            "known_persons": self.known_persons,
            "fwd": [list(k) + [v] for k, v in self._fwd.items()],
            "rev": self._rev,
            "counts": dict(self._counts),
        }

    @classmethod
    def from_dict(cls, data: dict) -> PIIMasker:
        m = cls(data.get("known_persons", []))
        m._fwd = {(k[0], k[1]): k[2] for k in data.get("fwd", [])}
        m._rev = dict(data.get("rev", {}))
        m._counts = Counter(data.get("counts", {}))
        return m

    def mask(self, text: str) -> str:
        if not text:
            return text
        spans = detect(text, self.known_persons)
        if not spans:
            return text
        out, pos = [], 0
        for s in spans:
            out.append(text[pos:s.start])
            out.append(self._token(s))
            pos = s.end
        out.append(text[pos:])
        return "".join(out)

    def mask_obj(self, obj):
        if isinstance(obj, str):
            return self.mask(obj)
        if isinstance(obj, dict):
            return {k: self.mask_obj(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self.mask_obj(v) for v in obj]
        return obj

    def restore(self, text: str, allow: frozenset[str] = RESTORABLE) -> str:
        """Pulihkan token ke nilai asli hanya untuk jenis yang diizinkan (NIK/rekening/dll. tidak pernah)."""
        def sub(m: re.Match[str]) -> str:
            token = m.group(0)
            return self._rev.get(token, token) if m.group(1) in allow else token
        return _TOKEN.sub(sub, text)


def redact(text: str, types: frozenset[str] | None = None) -> str:
    """Redaksi permanen: [EMAIL], [PHONE], dst. Dipakai untuk log dan keluaran akhir."""
    if not text:
        return text
    spans = [s for s in detect(text) if types is None or s.type in types]
    out, pos = [], 0
    for s in spans:
        out.append(text[pos:s.start])
        out.append(f"[{s.type}]")
        pos = s.end
    out.append(text[pos:])
    return "".join(out)
