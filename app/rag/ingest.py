"""Modul ingestion dokumen SOP dan aturan ke potongan teks terstruktur untuk RAG.

Aturan sitasi:
1. sop_bongkar_muat.md: kode SOP-OPS-001, heading ## N. Judul -> Bagian N
2. sop_keterlambatan_kapal.md: kode SOP-OPS-002, heading ## N. Judul -> Bagian N
3. faq_tarif_klaim.md: kode SOP-CLM-003, heading ## Judul -> Bagian N (berurutan 1, 2, 3...)
4. aturan_pelabuhan.md: kode ATURAN-PELABUHAN, heading ## Judul -> Bagian N (berurutan 1, 2, 3...)
Jadwal kapal (jadwal_kapal.csv) TIDAK di-chunk ke RAG.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class DocumentChunk:
    chunk_id: str
    kode_dokumen: str
    bagian: str            # contoh: "Bagian 1", "Bagian 4"
    judul_bagian: str      # contoh: "Kontainer rusak saat bongkar muat"
    sitasi: str            # contoh: "[SOP-OPS-001, Bagian 4]"
    teks: str
    nama_file: str

    def to_dict(self) -> dict:
        return asdict(self)


_DOC_META = {
    "sop_bongkar_muat.md": {"kode": "SOP-OPS-001", "default_title": "Bongkar Muat Kontainer"},
    "sop_keterlambatan_kapal.md": {"kode": "SOP-OPS-002", "default_title": "Penanganan Keterlambatan Kapal"},
    "faq_tarif_klaim.md": {"kode": "SOP-CLM-003", "default_title": "FAQ Tarif dan Klaim Kargo"},
    "aturan_pelabuhan.md": {"kode": "ATURAN-PELABUHAN", "default_title": "Aturan Pelabuhan dan Terminal"},
}


def parse_markdown_file(file_path: Path) -> list[DocumentChunk]:
    filename = file_path.name
    if filename in _DOC_META:
        kode_dokumen = _DOC_META[filename]["kode"]
    else:
        # File tambahan/upload baru
        match_code = re.search(r"\(([A-Z0-9-]+)\)", file_path.read_text(encoding="utf-8")[:200])
        kode_dokumen = match_code.group(1) if match_code else file_path.stem.upper()
    content = file_path.read_text(encoding="utf-8")
    lines = content.splitlines()

    chunks: list[DocumentChunk] = []
    current_num: int = 0
    current_title: str = ""
    current_body: list[str] = []

    def flush():
        if current_body and current_title:
            body_text = "\n".join(current_body).strip()
            if body_text:
                bagian_str = f"Bagian {current_num}"
                sitasi = f"[{kode_dokumen}, {bagian_str}]"
                chunk_id = f"{kode_dokumen.lower()}-b{current_num}"
                chunks.append(DocumentChunk(
                    chunk_id=chunk_id,
                    kode_dokumen=kode_dokumen,
                    bagian=bagian_str,
                    judul_bagian=current_title,
                    sitasi=sitasi,
                    teks=f"## {current_title}\n{body_text}",
                    nama_file=filename
                ))

    order_counter = 0
    for line in lines:
        if line.startswith("## "):
            flush()
            current_body = []
            order_counter += 1
            raw_title = line[3:].strip()

            # Periksa apakah ada nomor eksplisit (misal: "## 1. Tujuan" atau "## 4. Kontainer rusak")
            num_match = re.match(r"^(\d+)\.\s*(.+)$", raw_title)
            if num_match:
                current_num = int(num_match.group(1))
                current_title = num_match.group(2).strip()
            else:
                current_num = order_counter
                current_title = raw_title
        else:
            if current_title:
                current_body.append(line)

    flush()
    return chunks


def load_all_chunks(data_dir: Path) -> list[DocumentChunk]:
    all_chunks: list[DocumentChunk] = []
    # Muat file standar dan file markdown lainnya di data_dir (kecuali backup/readme)
    for fp in sorted(data_dir.glob("*.md")):
        if fp.is_file():
            all_chunks.extend(parse_markdown_file(fp))
    return all_chunks
