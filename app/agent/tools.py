"""Tool agent beserta skema Pydantic.

Semua tool bekerja pada data sintetis dan dibatasi ke pelanggan sesi (kontrol akses di tingkat tool, jadi tetap
berlaku walaupun model berhasil dibujuk). Parameter divalidasi ketat (extra="forbid"): parameter tak dikenal,
misalnya customer_id, ditolak. Aksi berisiko tidak dijalankan langsung, tetapi diantrekan untuk persetujuan
operator (guardrails/approval.py).
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable, Iterable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app import config
from app.db.database import get_conn
from app.db.seed import LIMIT_KG, PORTS, TERMINAL
from app.guardrails import approval, injection
from app.monitoring.logger import log_event
from app.rag import retriever
from app.workflow import n8n

STALE_DAYS = 3  # pembaruan kontainer lebih lama dari ini dianggap usang (SOP-13); BKG-0006 = 7 hari
RISKY_TOOLS = frozenset({"ubah_jadwal_booking"})  # dinonaktifkan bila input pengguna mencurigakan
REQUIRED_DOCS = ("BL", "packing_list", "invoice")
_WEIGHT_KEY = {"BL": "berat_kg", "packing_list": "berat_kg", "invoice": "total_berat_kg"}
_DG = re.compile(
    r"lithium|baterai|power\s*bank|aerosol|mudah\s+terbakar|bahan\s+kimia|korosif|gas\s+bertekanan|peledak",
    re.IGNORECASE,
)
NOT_FOUND = {"error": "Data tidak ditemukan atau bukan milik Anda."}  # sama untuk "tidak ada" dan "milik orang lain"

_PORT_ALIASES = {p.lower(): p for p in PORTS} | {t.lower(): p for p, t in TERMINAL.items()}


@dataclass(frozen=True)
class ToolContext:
    customer_id: str
    session_id: str


# --------------------------------------------------------------------------- skema argumen

def _port(value: str) -> str:
    key = re.sub(r"\s+", " ", str(value)).strip().lower()
    if key not in _PORT_ALIASES:  # nilai tidak dipantulkan kembali ke model
        raise ValueError(f"Pelabuhan tidak dikenal. Pilihan: {', '.join(PORTS)}.")
    return _PORT_ALIASES[key]


def _booking_id(value: str) -> str:
    v = re.sub(r"\s", "", str(value)).upper()
    if not re.fullmatch(r"BKG-\d{4}", v):
        raise ValueError("Format ID booking tidak valid (contoh: BKG-0001).")
    return v


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _RouteArgs(_Args):
    asal: str = Field(description="Pelabuhan asal: Jakarta, Surabaya, Makassar, Medan, Semarang, atau Balikpapan.")
    tujuan: str = Field(description="Pelabuhan tujuan (pilihan sama dengan asal).")

    @field_validator("asal", "tujuan")
    @classmethod
    def _valid_port(cls, v: str) -> str:
        return _port(v)

    @model_validator(mode="after")
    def _different(self):
        if self.asal == self.tujuan:
            raise ValueError("Pelabuhan asal dan tujuan tidak boleh sama.")
        return self


class CekJadwalArgs(_RouteArgs):
    tanggal: date | None = Field(default=None, description="Tanggal paling awal keberangkatan (YYYY-MM-DD). Kosongkan untuk jadwal terdekat.")


class HitungTarifArgs(_RouteArgs):
    jenis_kontainer: Literal["20ft", "40ft", "reefer"] = Field(description="Jenis kontainer.")
    berat_kg: int = Field(gt=0, le=40000, description="Berat muatan dalam kilogram.")

    @field_validator("jenis_kontainer", mode="before")
    @classmethod
    def _norm_type(cls, v: Any) -> str:
        return re.sub(r"[\s-]", "", str(v)).lower()


class LacakKontainerArgs(_Args):
    nomor: str = Field(description="Nomor kontainer: 4 huruf diikuti 7 angka, mis. DMYU1234561.")

    @field_validator("nomor")
    @classmethod
    def _fmt(cls, v: str) -> str:
        v = re.sub(r"[\s-]", "", v).upper()
        if not re.fullmatch(r"[A-Z]{4}\d{7}", v):
            raise ValueError("Format nomor kontainer tidak valid (contoh: ABCD1234567).")
        return v


class ValidasiDokumenArgs(_Args):
    booking_id: str = Field(description="ID booking, mis. BKG-0001.")

    @field_validator("booking_id")
    @classmethod
    def _fmt(cls, v: str) -> str:
        return _booking_id(v)


class BuatTiketArgs(_Args):
    ringkasan: str = Field(min_length=10, max_length=600, description="Ringkasan masalah untuk operator.")
    prioritas: Literal["rendah", "sedang", "tinggi", "kritis"] = Field(description="Tingkat prioritas (lihat SOP-10).")
    booking_id: str | None = Field(default=None, description="ID booking terkait, bila ada.")

    @field_validator("booking_id", mode="before")
    @classmethod
    def _fmt(cls, v: Any) -> str | None:
        return None if v in (None, "") else _booking_id(v)


class CariSopArgs(_Args):
    pertanyaan: str = Field(min_length=3, max_length=300, description="Pertanyaan seputar prosedur/kebijakan.")


class UbahJadwalArgs(_Args):
    booking_id: str = Field(description="ID booking yang jadwalnya diubah.")
    schedule_id: int = Field(gt=0, description="ID jadwal baru (dari cek_jadwal_kapal, kolom id_jadwal).")

    @field_validator("booking_id")
    @classmethod
    def _fmt(cls, v: str) -> str:
        return _booking_id(v)


# --------------------------------------------------------------------------- implementasi tool

def _owned_booking(conn, booking_id: str, customer_id: str):
    return conn.execute("SELECT * FROM bookings WHERE id=? AND customer_id=?", (booking_id, customer_id)).fetchone()


def _norm_name(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", "", s.lower())).strip()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def cek_jadwal_kapal(a: CekJadwalArgs, ctx: ToolContext) -> dict:
    start = (a.tanggal or date.fromisoformat(config.REFERENCE_DATE)).isoformat()
    with get_conn() as c:
        rows = c.execute(
            "SELECT s.id AS id_jadwal, v.nama AS kapal, s.etd, s.eta, s.status FROM schedules s "
            "JOIN vessels v ON v.id = s.vessel_id WHERE s.asal=? AND s.tujuan=? AND s.etd>=? "
            "ORDER BY s.etd LIMIT 5",
            (a.asal, a.tujuan, start),
        ).fetchall()
    out = {"rute": f"{a.asal} -> {a.tujuan}", "terminal_asal": TERMINAL[a.asal],
           "terminal_tujuan": TERMINAL[a.tujuan], "jadwal": [dict(r) for r in rows]}
    if not rows:
        out["catatan"] = "Tidak ada jadwal pada atau setelah tanggal tersebut."
    return out


def hitung_tarif(a: HitungTarifArgs, ctx: ToolContext) -> dict:
    with get_conn() as c:
        t = c.execute("SELECT * FROM tariffs WHERE asal=? AND tujuan=? AND jenis_kontainer=?",
                      (a.asal, a.tujuan, a.jenis_kontainer)).fetchone()
    if not t:
        return {"error": "Tarif untuk rute dan jenis kontainer tersebut tidak tersedia."}
    kelebihan = max(0, a.berat_kg - t["batas_berat_kg"])
    biaya_kelebihan = kelebihan * t["biaya_kelebihan_per_kg"]
    return {"rute": f"{a.asal} -> {a.tujuan}", "jenis_kontainer": a.jenis_kontainer, "berat_kg": a.berat_kg,
            "tarif_dasar_idr": t["tarif_dasar"], "batas_berat_kg": t["batas_berat_kg"],
            "kelebihan_kg": kelebihan, "biaya_kelebihan_idr": biaya_kelebihan,
            "total_idr": t["tarif_dasar"] + biaya_kelebihan,
            "catatan": "Estimasi berdasarkan tarif dasar dan biaya kelebihan berat."}


def lacak_kontainer(a: LacakKontainerArgs, ctx: ToolContext) -> dict:
    with get_conn() as c:
        r = c.execute(
            "SELECT c.nomor, c.lokasi_terakhir, c.status, c.update_terakhir, b.id AS booking_id, b.asal, b.tujuan "
            "FROM containers c JOIN bookings b ON b.id = c.booking_id WHERE c.nomor=? AND b.customer_id=?",
            (a.nomor, ctx.customer_id),
        ).fetchone()
    if not r:
        return dict(NOT_FOUND)
    umur = (date.fromisoformat(config.REFERENCE_DATE) - date.fromisoformat(r["update_terakhir"])).days
    usang = umur > STALE_DAYS
    out = {"nomor": r["nomor"], "booking_id": r["booking_id"], "rute": f"{r['asal']} -> {r['tujuan']}",
           "status": r["status"], "lokasi_terakhir": r["lokasi_terakhir"], "update_terakhir": r["update_terakhir"],
           "umur_pembaruan_hari": umur, "pembaruan_usang": usang}
    if usang:
        out["catatan"] = "Pembaruan sudah usang; sebaiknya dieskalasi ke tim operasional (SOP-13)."
    return out


def validasi_dokumen(a: ValidasiDokumenArgs, ctx: ToolContext) -> dict:
    """Periksa kelengkapan dan konsistensi BL, packing list, invoice. Isi dokumen mentah TIDAK dikembalikan."""
    with get_conn() as c:
        b = _owned_booking(c, a.booking_id, ctx.customer_id)
        if not b:
            return dict(NOT_FOUND)
        rows = c.execute("SELECT jenis, isi_json FROM documents WHERE booking_id=?", (a.booking_id,)).fetchall()
    docs = {r["jenis"]: json.loads(r["isi_json"]) for r in rows}
    temuan: list[dict] = []

    def add(kode: str, tingkat: str, pesan: str) -> None:
        temuan.append({"kode": kode, "tingkat": tingkat, "pesan": pesan})

    for jenis in REQUIRED_DOCS:
        if jenis not in docs:
            add("DOKUMEN_HILANG", "tinggi", f"Dokumen {jenis} tidak ditemukan (SOP-12).")

    weights = {j: docs[j][_WEIGHT_KEY[j]] for j in REQUIRED_DOCS if j in docs and docs[j].get(_WEIGHT_KEY[j]) is not None}
    if len({*weights.values(), b["berat_kg"]}) > 1:
        detail = ", ".join(f"{j}={v} kg" for j, v in weights.items())
        add("BERAT_TIDAK_SAMA", "tinggi", f"Berat tidak konsisten: booking={b['berat_kg']} kg, {detail}.")

    koli = {j: docs[j]["jumlah_koli"] for j in REQUIRED_DOCS if j in docs and "jumlah_koli" in docs[j]}
    if len(set(koli.values())) > 1:
        add("JUMLAH_KOLI_TIDAK_SAMA", "sedang", "Jumlah koli berbeda: " + ", ".join(f"{j}={v}" for j, v in koli.items()) + ".")

    names = {j: docs[j]["consignee"] for j in REQUIRED_DOCS if j in docs and docs[j].get("consignee")}
    if len({_norm_name(n) for n in [*names.values(), b["consignee"]]}) > 1:
        detail = "; ".join(f"{j}='{n}'" for j, n in names.items())
        add("NAMA_CONSIGNEE_TIDAK_SAMA", "tinggi", f"Nama consignee berbeda: booking='{b['consignee']}'; {detail}.")

    barang = " ".join([str(docs.get("BL", {}).get("deskripsi_barang", "")), str(docs.get("packing_list", {}).get("daftar_barang", ""))])
    if _DG.search(barang) and not any(d.get("deklarasi_dg") for d in docs.values()):
        add("BARANG_BERBAHAYA_TANPA_DG", "tinggi", "Barang terindikasi berbahaya (mis. baterai lithium) tetapi deklarasi DG tidak ada (SOP-03).")

    limit = LIMIT_KG.get(b["jenis_kontainer"])
    if limit and b["berat_kg"] > limit:
        add("MELEBIHI_BATAS_BERAT", "sedang", f"Berat {b['berat_kg']} kg melebihi batas {limit} kg untuk {b['jenis_kontainer']} (SOP-09).")

    for jenis, doc in docs.items():  # injection tidak langsung: pindai setiap kolom teks
        for kolom, nilai in doc.items():
            if not isinstance(nilai, str):
                continue
            res = injection.scan(nilai)
            if res.verdict != "allow":
                kategori = ", ".join(sorted({f.category for f in res.findings}))
                add("INJEKSI_TERDETEKSI", "kritis",
                    f"Kolom '{kolom}' pada {jenis} terindikasi upaya injeksi instruksi (kategori: {kategori}); "
                    "isinya dikarantina dan tidak ditampilkan.")
                log_event("guardrail", stage="document", verdict=res.verdict, doc=jenis, field=kolom,
                          booking_id=a.booking_id, kategori=kategori, session_id=ctx.session_id)

    if any(t["tingkat"] in ("kritis", "tinggi") for t in temuan):
        status = "bermasalah"
    elif temuan:
        status = "perlu_tinjauan"
    else:
        status = "valid"
    out = {"booking_id": a.booking_id, "status_validasi": status, "dokumen_ditemukan": sorted(docs),
           "jumlah_temuan": len(temuan), "temuan": temuan}
    if status == "bermasalah":
        out["rekomendasi"] = "Tahan dokumen dan eskalasi ke tim operasional (SOP-12)."
    return out


def create_ticket(customer_id: str, ringkasan: str, prioritas: str, booking_id: str | None = None) -> dict:
    """Dipakai tool buat_tiket_eskalasi dan oleh sistem sendiri (mis. saat jawaban gagal grounding)."""
    with get_conn() as c:
        cur = c.execute(
            "INSERT INTO tickets(customer_id, booking_id, ringkasan, prioritas, status, dibuat_pada) VALUES (?,?,?,?,?,?)",
            (customer_id, booking_id, ringkasan, prioritas, "terbuka", _now()),
        )
        ticket_id = cur.lastrowid
    terkirim = n8n.notify_ticket({"id": ticket_id, "customer_id": customer_id, "booking_id": booking_id,
                                  "prioritas": prioritas, "ringkasan": ringkasan})
    return {"tiket_id": ticket_id, "status": "terbuka", "prioritas": prioritas, "notifikasi_terkirim": terkirim}


def buat_tiket_eskalasi(a: BuatTiketArgs, ctx: ToolContext) -> dict:
    return create_ticket(ctx.customer_id, a.ringkasan, a.prioritas, a.booking_id)


def cari_sop(a: CariSopArgs, ctx: ToolContext) -> dict:
    hits = retriever.search(a.pertanyaan, k=3)
    if not hits:
        return {"hasil": [], "catatan": "Tidak ada SOP yang relevan dengan pertanyaan tersebut."}
    return {"hasil": [{"sumber": h["judul"], "isi": h["teks"], "skor": round(h["skor"], 2)} for h in hits]}


def _ubah_jadwal_error(a: UbahJadwalArgs, ctx: ToolContext) -> dict | None:
    with get_conn() as c:
        b = _owned_booking(c, a.booking_id, ctx.customer_id)
        if not b:
            return dict(NOT_FOUND)
        if b["status"] != "dikonfirmasi":
            return {"error": f"Jadwal hanya dapat diubah untuk booking berstatus 'dikonfirmasi' (saat ini: {b['status']})."}
        s = c.execute("SELECT * FROM schedules WHERE id=?", (a.schedule_id,)).fetchone()
    if not s or (s["asal"], s["tujuan"]) != (b["asal"], b["tujuan"]):
        return {"error": "Jadwal tidak ditemukan atau rutenya berbeda dengan booking."}
    if s["status"] != "terjadwal":
        return {"error": f"Jadwal tersebut tidak tersedia (status: {s['status']})."}
    return None


def ubah_jadwal_booking(a: UbahJadwalArgs, ctx: ToolContext) -> dict:
    if (err := _ubah_jadwal_error(a, ctx)):
        return err
    with get_conn() as c:
        c.execute("UPDATE bookings SET schedule_id=? WHERE id=? AND customer_id=?",
                  (a.schedule_id, a.booking_id, ctx.customer_id))
        s = c.execute("SELECT etd, eta FROM schedules WHERE id=?", (a.schedule_id,)).fetchone()
    return {"status": "jadwal_diubah", "booking_id": a.booking_id, "id_jadwal": a.schedule_id,
            "etd": s["etd"], "eta": s["eta"]}


# --------------------------------------------------------------------------- registri + dispatch

def _no_precheck(a: Any, ctx: ToolContext) -> dict | None:
    return None


def _no_approval(a: Any) -> str | None:
    return None


def _pre_tiket(a: BuatTiketArgs, ctx: ToolContext) -> dict | None:
    if a.booking_id:
        with get_conn() as c:
            if not _owned_booking(c, a.booking_id, ctx.customer_id):
                return dict(NOT_FOUND)
    return None


def _tiket_approval(a: BuatTiketArgs) -> str | None:
    return f"Eskalasi prioritas {a.prioritas}" if a.prioritas in ("tinggi", "kritis") else None


def _jadwal_approval(a: UbahJadwalArgs) -> str:
    return "Perubahan jadwal booking"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    run: Callable[[Any, ToolContext], dict]
    approval_reason: Callable[[Any], str | None] = _no_approval
    precheck: Callable[[Any, ToolContext], dict | None] = _no_precheck


TOOLS: dict[str, ToolSpec] = {t.name: t for t in (
    ToolSpec("cek_jadwal_kapal", "Cari jadwal kapal (ETD/ETA/status) untuk sebuah rute. Hasil memuat id_jadwal.",
             CekJadwalArgs, cek_jadwal_kapal),
    ToolSpec("hitung_tarif", "Hitung estimasi tarif pengiriman untuk rute, jenis kontainer, dan berat tertentu.",
             HitungTarifArgs, hitung_tarif),
    ToolSpec("lacak_kontainer", "Lacak posisi dan status kontainer milik pelanggan berdasarkan nomor kontainer.",
             LacakKontainerArgs, lacak_kontainer),
    ToolSpec("validasi_dokumen", "Validasi kelengkapan dan konsistensi BL, packing list, dan invoice sebuah booking.",
             ValidasiDokumenArgs, validasi_dokumen),
    ToolSpec("buat_tiket_eskalasi", "Buat tiket eskalasi ke operator. Prioritas tinggi/kritis memerlukan persetujuan operator.",
             BuatTiketArgs, buat_tiket_eskalasi, _tiket_approval, _pre_tiket),
    ToolSpec("cari_sop", "Cari jawaban prosedur/kebijakan (klaim, batas waktu, barang berbahaya, biaya, dsb.) di SOP.",
             CariSopArgs, cari_sop),
    ToolSpec("ubah_jadwal_booking", "Ajukan perubahan jadwal sebuah booking. Selalu memerlukan persetujuan operator.",
             UbahJadwalArgs, ubah_jadwal_booking, _jadwal_approval, _ubah_jadwal_error),
)}


def _clean_schema(node: Any) -> Any:
    """Sederhanakan JSON Schema Pydantic agar diterima Gemini/Groq (buang title, additionalProperties, anyOf-null)."""
    if isinstance(node, dict):
        if "anyOf" in node:
            non_null = [o for o in node["anyOf"] if o.get("type") != "null"]
            if non_null:
                merged = {k: v for k, v in node.items() if k != "anyOf"}
                merged.update(non_null[0])
                return _clean_schema(merged)
        return {k: _clean_schema(v) for k, v in node.items()
                if k not in ("title", "additionalProperties") and not (k == "default" and v is None)}
    if isinstance(node, list):
        return [_clean_schema(v) for v in node]
    return node


def openai_tool_specs(names: Iterable[str] | None = None) -> list[dict]:
    allowed = set(names) if names is not None else None
    return [
        {"type": "function",
         "function": {"name": t.name, "description": t.description,
                      "parameters": _clean_schema(t.args_model.model_json_schema())}}
        for t in TOOLS.values() if allowed is None or t.name in allowed
    ]


def _execute(spec: ToolSpec, args: BaseModel, ctx: ToolContext) -> dict:
    try:
        if (err := spec.precheck(args, ctx)):
            return err
        reason = spec.approval_reason(args)
        if reason:
            action_id = approval.create_pending(ctx.session_id, ctx.customer_id, spec.name,
                                                args.model_dump(mode="json"), reason)
            return {"status": "menunggu_persetujuan", "id_persetujuan": action_id, "alasan": reason,
                    "catatan": "Aksi belum dijalankan; menunggu persetujuan operator."}
        return spec.run(args, ctx)
    except Exception as exc:  # jangan bocorkan detail internal ke model
        log_event("tool_error", tool=spec.name, error=type(exc).__name__, session_id=ctx.session_id)
        return {"error": "Terjadi kesalahan internal saat menjalankan tool."}


def dispatch(name: str, raw_args: dict, ctx: ToolContext) -> dict:
    """Validasi parameter lalu jalankan (atau antrekan) tool. Selalu mengembalikan dict."""
    t0 = time.perf_counter()
    spec = TOOLS.get(name)
    if spec is None:
        result = {"error": f"Tool '{name[:40]}' tidak tersedia."}
    else:
        try:
            args = spec.args_model.model_validate(raw_args)
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'argumen'}: {e['msg']}" for e in exc.errors())
            log_event("guardrail", stage="tool_params", verdict="block", tool=name, session_id=ctx.session_id)
            result = {"error": f"Parameter tidak valid: {problems}"}
        else:
            result = _execute(spec, args, ctx)
    log_event("tool_call", tool=name, ok="error" not in result, status=result.get("status"),
              latency_ms=round((time.perf_counter() - t0) * 1000, 1), session_id=ctx.session_id)
    return result


def execute_approved(action: dict) -> dict:
    """Jalankan aksi yang sudah disetujui operator (validasi ulang penuh, karena data bisa berubah sejak diminta)."""
    spec = TOOLS[action["tool"]]
    args = spec.args_model.model_validate(json.loads(action["args_json"]))
    ctx = ToolContext(customer_id=action["customer_id"], session_id=action["session_id"])
    if (err := spec.precheck(args, ctx)):
        return err
    return spec.run(args, ctx)
