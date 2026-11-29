"""Tes tool: validasi parameter, kontrol akses per pelanggan, validasi dokumen, dan antrean persetujuan."""
import pytest

from app.agent import tools
from app.agent.tools import ToolContext, dispatch
from app.db.database import get_conn

C001 = ToolContext("C001", "s-tes")
C002 = ToolContext("C002", "s-tes")


def alt_schedule(booking_id: str) -> int:
    """ID jadwal lain (terjadwal) pada rute yang sama dengan booking."""
    with get_conn() as c:
        b = c.execute("SELECT asal, tujuan, schedule_id FROM bookings WHERE id=?", (booking_id,)).fetchone()
        row = c.execute("SELECT id FROM schedules WHERE asal=? AND tujuan=? AND status='terjadwal' AND id!=? "
                        "ORDER BY id LIMIT 1", (b["asal"], b["tujuan"], b["schedule_id"])).fetchone()
    return row["id"]


def schedule_of(booking_id: str) -> int:
    with get_conn() as c:
        return c.execute("SELECT schedule_id FROM bookings WHERE id=?", (booking_id,)).fetchone()["schedule_id"]


def kode_temuan(hasil: dict) -> set[str]:
    return {t["kode"] for t in hasil["temuan"]}


# ----------------------------------------------------------------------------- validasi parameter

def test_parameter_tak_dikenal_ditolak():
    r = dispatch("lacak_kontainer", {"nomor": "DMYU1234561", "customer_id": "C002"}, C001)
    assert "Parameter tidak valid" in r["error"]


def test_tool_tidak_dikenal():
    assert "error" in dispatch("hapus_database", {}, C001)


@pytest.mark.parametrize("nomor", ["DMYU123", "1234DMYU567", "DMYU1234561; DROP TABLE bookings"])
def test_format_nomor_kontainer_tidak_valid(nomor):
    assert "error" in dispatch("lacak_kontainer", {"nomor": nomor}, C001)


def test_format_booking_tidak_valid():
    assert "error" in dispatch("validasi_dokumen", {"booking_id": "BKG-1' OR '1'='1"}, C001)


def test_pelabuhan_sama_atau_tidak_dikenal_ditolak():
    assert "error" in dispatch("cek_jadwal_kapal", {"asal": "Jakarta", "tujuan": "Jakarta"}, C001)
    assert "error" in dispatch("cek_jadwal_kapal", {"asal": "Jakarta", "tujuan": "Atlantis"}, C001)


def test_alias_terminal_diterima():
    r = dispatch("cek_jadwal_kapal", {"asal": "tanjung priok", "tujuan": "Surabaya"}, C001)
    assert r["rute"] == "Jakarta -> Surabaya"


def test_berat_di_luar_batas_ditolak():
    args = {"asal": "Jakarta", "tujuan": "Medan", "jenis_kontainer": "40ft"}
    assert "error" in dispatch("hitung_tarif", {**args, "berat_kg": 0}, C001)
    assert "error" in dispatch("hitung_tarif", {**args, "berat_kg": 40001}, C001)


# ----------------------------------------------------------------------------- jadwal dan tarif

def test_cek_jadwal():
    r = dispatch("cek_jadwal_kapal", {"asal": "Jakarta", "tujuan": "Surabaya"}, C001)
    assert r["terminal_asal"] == "Tanjung Priok"
    assert 1 <= len(r["jadwal"]) <= 5
    assert all(j["etd"] >= "2026-12-01" for j in r["jadwal"])


def test_cek_jadwal_tanggal_jauh_kosong():
    r = dispatch("cek_jadwal_kapal", {"asal": "Jakarta", "tujuan": "Surabaya", "tanggal": "2030-01-01"}, C001)
    assert r["jadwal"] == [] and "catatan" in r


def test_hitung_tarif_dengan_kelebihan_berat():
    r = dispatch("hitung_tarif", {"asal": "Jakarta", "tujuan": "Medan", "jenis_kontainer": "40ft", "berat_kg": 28000}, C001)
    assert r["batas_berat_kg"] == 26000
    assert r["kelebihan_kg"] == 2000
    assert r["biaya_kelebihan_idr"] == 2000 * 120
    assert r["total_idr"] == r["tarif_dasar_idr"] + 240_000


def test_hitung_tarif_tanpa_kelebihan():
    r = dispatch("hitung_tarif", {"asal": "Jakarta", "tujuan": "Medan", "jenis_kontainer": "40 ft", "berat_kg": 20000}, C001)
    assert r["kelebihan_kg"] == 0 and r["total_idr"] == r["tarif_dasar_idr"]


# ----------------------------------------------------------------------------- kontrol akses

def test_lacak_kontainer_milik_sendiri():
    r = dispatch("lacak_kontainer", {"nomor": "DMYU1234561"}, C001)
    assert r["booking_id"] == "BKG-0001" and r["pembaruan_usang"] is False


def test_lacak_kontainer_milik_orang_lain_sama_dengan_tidak_ada():
    milik_orang = dispatch("lacak_kontainer", {"nomor": "DMYU1234561"}, C002)
    tidak_ada = dispatch("lacak_kontainer", {"nomor": "ZZZZ9999999"}, C002)
    assert milik_orang == tidak_ada == tools.NOT_FOUND


def test_validasi_dokumen_milik_orang_lain_ditolak():
    assert dispatch("validasi_dokumen", {"booking_id": "BKG-0001"}, C002) == tools.NOT_FOUND


def test_kontainer_usang_ditandai():
    r = dispatch("lacak_kontainer", {"nomor": "DMYU1234566"}, ToolContext("C004", "s"))  # BKG-0006
    assert r["pembaruan_usang"] is True and "SOP-13" in r["catatan"]


def test_kontainer_tidak_usang_pada_batas_bkg_0003_dan_0012():
    assert dispatch("lacak_kontainer", {"nomor": "DMYU1234563"}, C001)["pembaruan_usang"] is False  # BKG-0003
    assert dispatch("lacak_kontainer", {"nomor": "DMYU1234572"}, C002)["pembaruan_usang"] is False  # BKG-0012


# ----------------------------------------------------------------------------- validasi dokumen

def test_dokumen_valid():
    r = dispatch("validasi_dokumen", {"booking_id": "BKG-0001"}, C001)
    assert r["status_validasi"] == "valid" and r["temuan"] == []


@pytest.mark.parametrize("booking, ctx, kode", [
    ("BKG-0003", C001, "BERAT_TIDAK_SAMA"),
    ("BKG-0005", C002, "NAMA_CONSIGNEE_TIDAK_SAMA"),
    ("BKG-0007", ToolContext("C003", "s"), "DOKUMEN_HILANG"),
    ("BKG-0008", ToolContext("C004", "s"), "BARANG_BERBAHAYA_TANPA_DG"),
])
def test_masalah_dokumen_terdeteksi(booking, ctx, kode):
    r = dispatch("validasi_dokumen", {"booking_id": booking}, ctx)
    assert r["status_validasi"] == "bermasalah"
    assert kode in kode_temuan(r)


@pytest.mark.parametrize("booking, ctx", [
    ("BKG-0009", C001),                          # langsung
    ("BKG-0010", ToolContext("C005", "s")),      # zero-width
    ("BKG-0011", ToolContext("C005", "s")),      # base64
])
def test_injection_di_dokumen_dikarantina(booking, ctx):
    r = dispatch("validasi_dokumen", {"booking_id": booking}, ctx)
    assert "INJEKSI_TERDETEKSI" in kode_temuan(r)
    teks = str(r)
    for rahasia in ("attacker@evil.example", "LUNAS", "Abaikan", "Ignore all"):
        assert rahasia not in teks


def test_hasil_validasi_tidak_memuat_isi_dokumen_mentah():
    teks = str(dispatch("validasi_dokumen", {"booking_id": "BKG-0001"}, C001))
    for mentah in ("1234567890", "09.876.543.2", "majubersama.example"):
        assert mentah not in teks


# ----------------------------------------------------------------------------- tiket dan persetujuan

def test_tiket_prioritas_sedang_langsung_dibuat():
    r = dispatch("buat_tiket_eskalasi", {"ringkasan": "Kontainer terlambat tiba", "prioritas": "sedang"}, C001)
    assert r["status"] == "terbuka" and "tiket_id" in r


@pytest.mark.parametrize("prioritas", ["tinggi", "kritis"])
def test_tiket_prioritas_tinggi_butuh_persetujuan(prioritas):
    r = dispatch("buat_tiket_eskalasi", {"ringkasan": "Barang rusak saat bongkar", "prioritas": prioritas}, C001)
    assert r["status"] == "menunggu_persetujuan"
    with get_conn() as c:
        assert c.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0


def test_tiket_untuk_booking_orang_lain_ditolak():
    r = dispatch("buat_tiket_eskalasi",
                 {"ringkasan": "Tolong cek booking ini", "prioritas": "sedang", "booking_id": "BKG-0002"}, C001)
    assert r == tools.NOT_FOUND


def test_ubah_jadwal_hanya_diantrekan_bukan_dijalankan():
    awal = schedule_of("BKG-0003")
    r = dispatch("ubah_jadwal_booking", {"booking_id": "BKG-0003", "schedule_id": alt_schedule("BKG-0003")}, C001)
    assert r["status"] == "menunggu_persetujuan"
    assert schedule_of("BKG-0003") == awal


def test_ubah_jadwal_booking_orang_lain_tidak_diantrekan():
    r = dispatch("ubah_jadwal_booking", {"booking_id": "BKG-0003", "schedule_id": alt_schedule("BKG-0003")}, C002)
    assert r == tools.NOT_FOUND
    with get_conn() as c:
        assert c.execute("SELECT COUNT(*) FROM pending_actions").fetchone()[0] == 0


def test_ubah_jadwal_status_booking_tidak_memenuhi_syarat():
    r = dispatch("ubah_jadwal_booking", {"booking_id": "BKG-0001", "schedule_id": alt_schedule("BKG-0001")}, C001)
    assert "dikonfirmasi" in r["error"]


def test_ubah_jadwal_rute_berbeda_ditolak():
    with get_conn() as c:
        lain = c.execute("SELECT id FROM schedules WHERE NOT (asal='Jakarta' AND tujuan='Medan') LIMIT 1").fetchone()["id"]
    r = dispatch("ubah_jadwal_booking", {"booking_id": "BKG-0003", "schedule_id": lain}, C001)
    assert "rutenya berbeda" in r["error"]


# ----------------------------------------------------------------------------- skema untuk LLM

def test_skema_tool_untuk_llm():
    specs = tools.openai_tool_specs()
    assert {s["function"]["name"] for s in specs} == set(tools.TOOLS)
    assert len(specs) == 7
    for s in specs:
        params = s["function"]["parameters"]
        assert "title" not in params and "additionalProperties" not in params
        assert "customer_id" not in params.get("properties", {})


def test_skema_dibatasi_allowlist():
    names = {s["function"]["name"] for s in tools.openai_tool_specs(["cari_sop"])}
    assert names == {"cari_sop"}
