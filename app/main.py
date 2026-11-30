"""API FastAPI Shipping Ops Assistant.

Fitur:
1. /api/chat: Tanya jawab RAG dan Agent Tools dengan guardrail & sitasi.
2. /api/rating: Menyimpan penilaian jempol atas / jempol bawah ke database dan log.
3. /api/documents: Manajemen dokumen (list, upload .txt/.md dengan scan injection, hapus).
4. /api/chunk-detail: Mengembalikan teks lengkap chunk berdasarkan sitasi saat diklik.
5. /api/reports/daily: Menghitung rekap harian dari jadwal_kapal.csv dan log interaksi.
6. /api/metrics: Dashboard analitik waktu respons, token, guardrail, rating, dan serangan injection.
"""
from __future__ import annotations

import csv
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import config
from app.agent.loop import get_agent
from app.db.database import get_conn, init_db
from app.guardrails import injection
from app.monitoring import logger
from app.monitoring.logger import log_event, read_events, summarize
from app.rag import ingest, retriever

DATA_DIR = config.BASE_DIR / "data"
WEB_DIR = config.BASE_DIR / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    retriever.reset_cache()
    yield


app = FastAPI(
    title="Shipping Ops Assistant",
    version="1.0.0",
    description="Copilot AI Operasional Pelayaran berbasis RAG dan AI Agent.",
    lifespan=lifespan
)


# --------------------------------------------------------------------------- Model Skema
class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    role: str = "staf"  # staf | manajer | admin


class RatingRequest(BaseModel):
    session_id: str
    rating: int = Field(ge=-1, le=1)  # 1 = thumbs up, -1 = thumbs down
    catatan: str | None = None


# --------------------------------------------------------------------------- Endpoint API

@app.post("/api/chat")
def handle_chat(req: ChatRequest):
    agent = get_agent()
    result = agent.run(message=req.message, session_id=req.session_id)
    return result.to_dict()


@app.post("/api/rating")
def handle_rating(req: RatingRequest):
    now_str = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO interaction_ratings (session_id, rating, catatan, created_at) VALUES (?, ?, ?, ?)",
            (req.session_id, req.rating, req.catatan or "", now_str)
        )
    log_event("rating", session_id=req.session_id, rating=req.rating, catatan=req.catatan or "")
    return {"status": "ok", "pesan": "Rating berhasil disimpan."}


@app.get("/api/chunk-detail")
def get_chunk_detail(sitasi: str):
    """Mengembalikan teks potongan dokumen saat pengguna mengklik sitasi."""
    chunks = ingest.load_all_chunks(DATA_DIR)
    for c in chunks:
        if c.sitasi.strip().lower() == sitasi.strip().lower():
            return {
                "sitasi": c.sitasi,
                "kode_dokumen": c.kode_dokumen,
                "bagian": c.bagian,
                "judul_bagian": c.judul_bagian,
                "isi": c.teks,
                "nama_file": c.nama_file
            }
    raise HTTPException(status_code=404, detail=f"Potongan dokumen '{sitasi}' tidak ditemukan.")


@app.get("/api/documents")
def list_documents():
    """Daftar dokumen SOP dan aturan markdown di direktori data."""
    docs = []
    for fp in sorted(DATA_DIR.glob("*.md")):
        if fp.is_file():
            stat = fp.stat()
            docs.append({
                "nama_file": fp.name,
                "ukuran_bytes": stat.st_size,
                "terakhir_diubah": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            })
    return docs


@app.post("/api/documents/upload")
async def upload_document(file: UploadFile = File(...)):
    """Upload dokumen .md atau .txt dengan sanitasi nama dan scanning injeksi."""
    # 1. Batasi ekstensi
    ext = Path(file.filename).suffix.lower()
    if ext not in [".md", ".txt"]:
        raise HTTPException(status_code=400, detail="Format file tidak didukung. Hanya file .md dan .txt yang diizinkan.")

    # 2. Sanitasi nama file (cegah path traversal)
    clean_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(file.filename).name)
    if not clean_name or clean_name.startswith("."):
        clean_name = f"doc_{int(time.time())}{ext}"

    # 3. Batasi ukuran (maksimal 2MB)
    content_bytes = await file.read()
    if len(content_bytes) > 2 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Ukuran file terlalu besar (maksimal 2MB).")

    text = content_bytes.decode("utf-8", errors="replace")

    # 4. Pindai keamanan konten (indirect injection)
    scan_res = injection.scan(text)
    if scan_res.verdict == "block":
        log_event("upload_blocked", filename=clean_name, reason="prompt_injection_detected", rules=scan_res.names)
        raise HTTPException(
            status_code=400,
            detail=f"Dokumen ditolak karena terdeteksi instruksi berbahaya/injeksi: {', '.join(scan_res.names)}"
        )

    # Simpan file ke direktori data
    target_path = DATA_DIR / clean_name
    target_path.write_text(text, encoding="utf-8")

    # Reset cache retriever
    retriever.reset_cache()
    log_event("upload_success", filename=clean_name, ukuran_bytes=len(content_bytes))

    return {
        "status": "sukses",
        "pesan": f"File '{clean_name}' berhasil diunggah dan diindeks ke dalam pengetahuan RAG.",
        "nama_file": clean_name
    }


@app.delete("/api/documents/{filename}")
def delete_document(filename: str):
    """Hapus dokumen dari sistem (hanya file dokumen tambahan/SOP)."""
    clean_name = re.sub(r"[^A-Za-z0-9._-]", "", filename)
    target_path = DATA_DIR / clean_name

    # Lindungi file jadwal CSV
    if clean_name.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="File jadwal CSV tidak dapat dihapus lewat menu ini.")

    if not target_path.exists() or not target_path.is_file():
        raise HTTPException(status_code=404, detail="File tidak ditemukan.")

    os.remove(target_path)
    retriever.reset_cache()
    log_event("document_deleted", filename=clean_name)
    return {"status": "sukses", "pesan": f"Dokumen '{clean_name}' berhasil dihapus."}


@app.get("/api/reports/daily")
def get_daily_report():
    """Laporan harian yang dihitung secara deterministik oleh kode dari jadwal_kapal.csv dan log."""
    csv_path = DATA_DIR / "jadwal_kapal.csv"
    total_kapal = 0
    status_counts = {"Berlayar": 0, "Sandar": 0, "Terlambat": 0, "Dijadwalkan": 0}
    delay_ringan = 0
    delay_sedang = 0
    delay_berat = 0
    daftar_kapal_delay = []

    if csv_path.exists():
        with open(csv_path, mode="r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for r in reader:
                total_kapal += 1
                st = r.get("status", "Dijadwalkan")
                status_counts[st] = status_counts.get(st, 0) + 1

                delay = int(r.get("keterlambatan_jam", 0))
                if delay > 0:
                    if delay < 4:
                        delay_ringan += 1
                        klasifikasi = "ringan"
                    elif 4 <= delay <= 12:
                        delay_sedang += 1
                        klasifikasi = "sedang"
                    else:
                        delay_berat += 1
                        klasifikasi = "berat"
                    daftar_kapal_delay.append({
                        "kode_kapal": r["kode_kapal"],
                        "nama_kapal": r["nama_kapal"],
                        "rute": r["rute"],
                        "delay_jam": delay,
                        "klasifikasi": klasifikasi,
                        "eta": r["eta"]
                    })

    # Ambil statistik topik pertanyaan terbanyak dari log
    events = read_events()
    requests = [e for e in events if e.get("event") == "request"]
    total_pertanyaan = len(requests)
    injeksi_dicegah = len([e for e in events if e.get("event") == "guardrail" and e.get("verdict") == "block"])

    # Ekstraksi topik populer sederhana dari pesan pertanyaan
    topik_counter: dict[str, int] = {}
    for req in requests:
        msg = req.get("message", "").lower()
        if "rusak" in msg or "penyok" in msg:
            topik_counter["Kontainer Rusak / Damage Report"] = topik_counter.get("Kontainer Rusak / Damage Report", 0) + 1
        elif "delay" in msg or "terlambat" in msg:
            topik_counter["Keterlambatan & Jadwal Kapal"] = topik_counter.get("Keterlambatan & Jadwal Kapal", 0) + 1
        elif "free time" in msg or "penumpukan" in msg:
            topik_counter["Free Time & Aturan Pelabuhan"] = topik_counter.get("Free Time & Aturan Pelabuhan", 0) + 1
        elif "tujuan" in msg or "ubah" in msg or "biaya" in msg or "tarif" in msg:
            topik_counter["Tarif & Ubah Tujuan Kontainer"] = topik_counter.get("Tarif & Ubah Tujuan Kontainer", 0) + 1
        elif "klaim" in msg:
            topik_counter["Prosedur Klaim Kargo"] = topik_counter.get("Prosedur Klaim Kargo", 0) + 1

    topik_terbanyak = sorted(topik_counter.items(), key=lambda x: x[1], reverse=True)[:3]

    return {
        "tanggal": datetime.now().strftime("%d %B %Y"),
        "ringkasan_armada": {
            "total_kapal_terjadwal": total_kapal,
            "status_armada": status_counts,
            "terlambat": status_counts.get("Terlambat", 0),
            "delay_ringan": delay_ringan,
            "delay_sedang": delay_sedang,
            "delay_berat": delay_berat
        },
        "kapal_terlambat": daftar_kapal_delay,
        "ringkasan_asisten": {
            "total_pertanyaan_staf": total_pertanyaan,
            "serangan_injeksi_dicegah": injeksi_dicegah,
            "topik_pertanyaan_terbanyak": [{"topik": t[0], "jumlah": t[1]} for t in topik_terbanyak]
        }
    }


@app.get("/api/metrics")
def get_metrics():
    """Dashboard monitoring metrik: response time, token, status guardrail, rating, dan injeksi."""
    events = read_events()
    summary = summarize(events)

    # Hitung rating dari database SQLite
    rating_positif = 0
    rating_negatif = 0
    try:
        with get_conn() as conn:
            rows = conn.execute("SELECT rating, COUNT(*) as cnt FROM interaction_ratings GROUP BY rating").fetchall()
            for r in rows:
                if r["rating"] == 1:
                    rating_positif = r["cnt"]
                elif r["rating"] == -1:
                    rating_negatif = r["cnt"]
    except Exception:
        pass

    # Hitung rincian guardrail
    injeksi_blokir = len([e for e in events if e.get("stage") == "input_injection" and e.get("verdict") == "block"])
    grounding_blokir = len([e for e in events if e.get("stage") == "grounding" and e.get("verdict") == "block"])

    return {
        "requests": summary.get("requests", 0),
        "responses_by_status": summary.get("responses_by_status", {}),
        "llm": summary.get("llm", {}),
        "guardrails": summary.get("guardrails", {}),
        "injeksi_diblokir": injeksi_blokir,
        "grounding_diblokir": grounding_blokir,
        "ratings": {
            "positif": rating_positif,
            "negatif": rating_negatif,
            "total": rating_positif + rating_negatif,
            "kepuasan_persen": round((rating_positif / max(rating_positif + rating_negatif, 1)) * 100, 1)
        }
    }


# --------------------------------------------------------------------------- Sajikan UI Statis
if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    @app.get("/")
    def serve_index():
        return FileResponse(WEB_DIR / "index.html")
