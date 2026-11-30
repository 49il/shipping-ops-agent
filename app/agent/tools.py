"""Tool Agent untuk Operasional Pelayaran (Shipping Ops Assistant).

Tiga tool operasional utama sesuai dokumen rancangan:
1. cek_jadwal_kapal: membaca jadwal_kapal.csv berdasarkan kode/nama kapal
2. hitung_keterlambatan: deterministik murni di Python (klasifikasi delay, ETA baru, dampak ke kapal lain dalam 48 jam)
3. draf_notifikasi: mengisi template SOP-OPS-002 Bagian 4 tanpa mengirimkan pesan
"""
from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

from app import config

CSV_PATH = config.BASE_DIR / "data" / "jadwal_kapal.csv"
DATE_FORMAT = "%Y-%m-%d %H:%M"


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CekJadwalKapalArgs(_Args):
    identitas_kapal: str = Field(description="Kode kapal (mis. SPIL-01, SPIL-02) atau nama kapal (mis. KM Sinar Pacific 02).")


class HitungKeterlambatanArgs(_Args):
    identitas_kapal: str = Field(description="Kode atau nama kapal yang mengalami keterlambatan.")
    keterlambatan_jam: int | None = Field(default=None, ge=0, description="Durasi keterlambatan dalam jam. Jika kosong, diambil dari data jadwal.")


class DrafNotifikasiArgs(_Args):
    identitas_kapal: str = Field(description="Kode atau nama kapal.")
    keterlambatan_jam: int | None = Field(default=None, ge=0, description="Durasi keterlambatan dalam jam.")


def _read_all_schedules() -> list[dict]:
    if not CSV_PATH.is_file():
        return []
    with open(CSV_PATH, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader)


def _find_vessel(identitas: str, rows: list[dict]) -> dict | None:
    target = identitas.strip().lower()
    for r in rows:
        if r["kode_kapal"].strip().lower() == target:
            return r
        if r["nama_kapal"].strip().lower() == target:
            return r
        if target in r["nama_kapal"].strip().lower() or target in r["kode_kapal"].strip().lower():
            return r
    return None


def _format_datetime(dt: datetime) -> str:
    bulan_indo = {
        1: "Januari", 2: "Februari", 3: "Maret", 4: "April", 5: "Mei", 6: "Juni",
        7: "Juli", 8: "Agustus", 9: "September", 10: "Oktober", 11: "November", 12: "Desember"
    }
    return f"{dt.day} {bulan_indo[dt.month]} {dt.year} pukul {dt.strftime('%H.%M')}"


# --------------------------------------------------------------------------- Implementasi Tool

def cek_jadwal_kapal(a: CekJadwalKapalArgs) -> dict:
    rows = _read_all_schedules()
    v = _find_vessel(a.identitas_kapal, rows)
    if not v:
        return {
            "status": "tidak_ditemukan",
            "pesan": f"Kapal dengan identitas '{a.identitas_kapal}' tidak ditemukan dalam jadwal operasional."
        }
    return {
        "status": "ditemukan",
        "sumber": "[Data jadwal: jadwal_kapal.csv]",
        "data": {
            "kode_kapal": v["kode_kapal"],
            "nama_kapal": v["nama_kapal"],
            "rute": v["rute"],
            "pelabuhan_asal": v["pelabuhan_asal"],
            "pelabuhan_tujuan": v["pelabuhan_tujuan"],
            "etd": v["etd"],
            "eta": v["eta"],
            "status": v["status"],
            "keterlambatan_jam": int(v["keterlambatan_jam"]),
            "kapasitas_teu": int(v["kapasitas_teu"]),
            "muatan_teu": int(v["muatan_teu"])
        }
    }


def hitung_keterlambatan(a: HitungKeterlambatanArgs) -> dict:
    rows = _read_all_schedules()
    v = _find_vessel(a.identitas_kapal, rows)
    if not v:
        return {
            "status": "tidak_ditemukan",
            "pesan": f"Kapal dengan identitas '{a.identitas_kapal}' tidak ditemukan dalam jadwal operasional."
        }

    delay_jam = a.keterlambatan_jam if a.keterlambatan_jam is not None else int(v["keterlambatan_jam"])
    eta_awal = datetime.strptime(v["eta"], DATE_FORMAT)
    eta_baru = eta_awal + timedelta(hours=delay_jam)

    # 1. Klasifikasi Keterlambatan (SOP-OPS-002 Bagian 1)
    if delay_jam < 4:
        klasifikasi = "ringan"
        tindakan = "Dispatcher mencatat di log harian, tidak wajib notifikasi pelanggan."
    elif 4 <= delay_jam <= 12:
        klasifikasi = "sedang"
        tindakan = "Customer Service wajib mengirim notifikasi ke pelanggan maksimal 2 jam setelah keterlambatan terkonfirmasi. Dispatcher menyesuaikan slot dermaga berikutnya."
    else:
        klasifikasi = "berat"
        tindakan = "Supervisor Operasi menggelar koordinasi darurat, menjadwal ulang slot dermaga dan crane, serta Customer Service mengirim notifikasi dan opsi kompensasi sesuai kebijakan."

    # 2. Dampak ke Jadwal Berikutnya (SOP-OPS-002 Bagian 3: dalam 48 jam di dermaga/rute yang sama)
    dampak_jadwal = []
    for r in rows:
        if r["kode_kapal"] == v["kode_kapal"]:
            continue
        # Periksa kapal lain di pelabuhan tujuan yang sama (dermaga) atau rute yang sama
        sama_dermaga = (r["pelabuhan_tujuan"] == v["pelabuhan_tujuan"])
        sama_rute = (r["rute"] == v["rute"])
        if not (sama_dermaga or sama_rute):
            continue

        r_eta = datetime.strptime(r["eta"], DATE_FORMAT)
        selisih_jam = abs((r_eta - eta_baru).total_seconds()) / 3600.0

        # Hanya kapal dalam rentang 48 jam dari jadwal tiba kapal yang delay
        if selisih_jam <= 48:
            perlu_geser = selisih_jam < 6.0  # SOP-OPS-002 Bagian 3: selisih < 6 jam wajib geser
            dampak_jadwal.append({
                "kode_kapal": r["kode_kapal"],
                "nama_kapal": r["nama_kapal"],
                "rute": r["rute"],
                "eta_terjadwal": r["eta"],
                "selisih_dengan_eta_baru_jam": round(selisih_jam, 1),
                "rekomendasi_slot": "Perlu geser slot sandar kapal berikutnya" if perlu_geser else "Aman (selisih >= 6 jam)"
            })

    return {
        "status": "sukses",
        "kode_kapal": v["kode_kapal"],
        "nama_kapal": v["nama_kapal"],
        "rute": v["rute"],
        "delay_jam": delay_jam,
        "eta_terjadwal": v["eta"],
        "sumber_jadwal": "[Data jadwal: jadwal_kapal.csv]",
        "eta_baru": eta_baru.strftime(DATE_FORMAT),
        "eta_baru_terformat": _format_datetime(eta_baru),
        "sumber_eta_baru": "[Perhitungan sistem]",
        "klasifikasi": klasifikasi,
        "sumber_klasifikasi": "[Perhitungan sistem]",
        "tindakan_wajib": tindakan,
        "sitasi_tindakan": "[SOP-OPS-002, Bagian 2]",
        "dampak_ke_jadwal_lain": dampak_jadwal,
        "sumber_dampak": "[Perhitungan sistem]",
        "status_slot": "Tidak ada slot dermaga yang perlu digeser" if not dampak_jadwal else "Perlu penyesuaian slot"
    }


def draf_notifikasi(a: DrafNotifikasiArgs) -> dict:
    calc = hitung_keterlambatan(HitungKeterlambatanArgs(
        identitas_kapal=a.identitas_kapal,
        keterlambatan_jam=a.keterlambatan_jam
    ))
    if calc.get("status") != "sukses":
        return calc

    template = (
        f'Yth. Pelanggan, kapal {calc["nama_kapal"]} rute {calc["rute"]} mengalami keterlambatan '
        f'sekitar {calc["delay_jam"]} jam. Estimasi tiba terbaru: {calc["eta_baru_terformat"]}. '
        f'Kami mohon maaf atas ketidaknyamanan ini dan akan terus memberikan pembaruan.'
    )

    return {
        "status": "sukses",
        "kode_kapal": calc["kode_kapal"],
        "nama_kapal": calc["nama_kapal"],
        "rute": calc["rute"],
        "keterlambatan_jam": calc["delay_jam"],
        "klasifikasi": calc["klasifikasi"],
        "draf_pesan": template,
        "sitasi_template": "[SOP-OPS-002, Bagian 4]",
        "catatan": "Draf otomatis dihasilkan dari SOP-OPS-002 Bagian 4. Pesan hanya berupa draf dan tidak dikirimkan otomatis ke pelanggan."
    }


# --------------------------------------------------------------------------- Registri Tool Specs

@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    run: Callable[[Any], dict]


TOOLS: dict[str, ToolSpec] = {
    "cek_jadwal_kapal": ToolSpec(
        "cek_jadwal_kapal",
        "Cek jadwal kapal operasional berdasarkan kode kapal (SPIL-xx) atau nama kapal.",
        CekJadwalKapalArgs,
        cek_jadwal_kapal
    ),
    "hitung_keterlambatan": ToolSpec(
        "hitung_keterlambatan",
        "Hitung klasifikasi keterlambatan (ringan/sedang/berat), ETA baru, tindakan SOP, dan dampaknya ke jadwal kapal lain dalam 48 jam.",
        HitungKeterlambatanArgs,
        hitung_keterlambatan
    ),
    "draf_notifikasi": ToolSpec(
        "draf_notifikasi",
        "Menghasilkan draf teks notifikasi pelanggan resmi berdasarkan template SOP-OPS-002 Bagian 4.",
        DrafNotifikasiArgs,
        draf_notifikasi
    ),
}


def dispatch(name: str, raw_args: dict) -> dict:
    spec = TOOLS.get(name)
    if not spec:
        return {"status": "error", "pesan": f"Tool '{name}' tidak dikenal."}
    try:
        parsed = spec.args_model(**raw_args)
        return spec.run(parsed)
    except Exception as exc:
        return {"status": "error", "pesan": f"Argumen tool tidak valid: {exc}"}


def openai_tool_specs() -> list[dict]:
    specs = []
    for t in TOOLS.values():
        schema = t.args_model.model_json_schema()
        # Bersihkan schema agar kompatibel dengan Gemini/Groq
        clean_props = {}
        for k, v in schema.get("properties", {}).items():
            clean_props[k] = {
                "type": v.get("type", "string"),
                "description": v.get("description", "")
            }
        specs.append({
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": {
                    "type": "object",
                    "properties": clean_props,
                    "required": schema.get("required", [])
                }
            }
        })
    return specs
