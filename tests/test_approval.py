"""Tes alur persetujuan manusia (human-in-the-loop)."""
import pytest

from app import config
from app.agent.tools import ToolContext, dispatch
from app.db.database import get_conn
from app.guardrails import approval

C001 = ToolContext("C001", "s-tes")


def _schedule_of(booking_id: str) -> int:
    with get_conn() as c:
        return c.execute("SELECT schedule_id FROM bookings WHERE id=?", (booking_id,)).fetchone()["schedule_id"]


def _alt_schedule(booking_id: str) -> int:
    with get_conn() as c:
        b = c.execute("SELECT asal, tujuan, schedule_id FROM bookings WHERE id=?", (booking_id,)).fetchone()
        return c.execute("SELECT id FROM schedules WHERE asal=? AND tujuan=? AND status='terjadwal' AND id!=? "
                         "ORDER BY id LIMIT 1", (b["asal"], b["tujuan"], b["schedule_id"])).fetchone()["id"]


def _minta_ubah_jadwal() -> tuple[int, int]:
    baru = _alt_schedule("BKG-0003")
    r = dispatch("ubah_jadwal_booking", {"booking_id": "BKG-0003", "schedule_id": baru}, C001)
    return r["id_persetujuan"], baru


def test_kunci_operator():
    assert approval.verify_operator_key("kunci-tes")
    assert not approval.verify_operator_key("salah")
    assert not approval.verify_operator_key("")
    assert not approval.verify_operator_key(None)


def test_gagal_tertutup_bila_kunci_tidak_dikonfigurasi(monkeypatch):
    monkeypatch.setattr(config, "OPERATOR_KEY", "")
    assert not approval.verify_operator_key("")
    assert not approval.verify_operator_key("apa-saja")


def test_permintaan_tercatat_sebagai_menunggu():
    action_id, baru = _minta_ubah_jadwal()
    aksi = approval.get(action_id)
    assert aksi["status"] == "menunggu" and aksi["customer_id"] == "C001"
    assert [a["id"] for a in approval.list_actions("menunggu")] == [action_id]


def test_disetujui_menjalankan_aksi():
    action_id, baru = _minta_ubah_jadwal()
    hasil = approval.decide(action_id, True)
    assert hasil["status"] == "disetujui" and hasil["hasil"]["status"] == "jadwal_diubah"
    assert _schedule_of("BKG-0003") == baru
    assert approval.get(action_id)["hasil_json"]


def test_ditolak_tidak_menjalankan_aksi():
    awal = _schedule_of("BKG-0003")
    action_id, _ = _minta_ubah_jadwal()
    hasil = approval.decide(action_id, False)
    assert hasil["status"] == "ditolak" and hasil["hasil"] is None
    assert _schedule_of("BKG-0003") == awal


def test_tidak_bisa_diputuskan_dua_kali():
    action_id, _ = _minta_ubah_jadwal()
    approval.decide(action_id, True)
    with pytest.raises(ValueError):
        approval.decide(action_id, True)
    with pytest.raises(ValueError):
        approval.decide(action_id, False)


def test_id_tidak_ada():
    with pytest.raises(ValueError):
        approval.decide(9999, True)


def test_divalidasi_ulang_saat_disetujui():
    """Kondisi bisa berubah antara permintaan dan persetujuan; aksi tidak boleh dijalankan buta."""
    awal = _schedule_of("BKG-0003")
    action_id, _ = _minta_ubah_jadwal()
    with get_conn() as c:
        c.execute("UPDATE bookings SET status='berlayar' WHERE id='BKG-0003'")
    hasil = approval.decide(action_id, True)
    assert "error" in hasil["hasil"]
    assert _schedule_of("BKG-0003") == awal


def test_tiket_prioritas_tinggi_dibuat_setelah_disetujui():
    r = dispatch("buat_tiket_eskalasi", {"ringkasan": "Barang rusak saat bongkar", "prioritas": "tinggi"}, C001)
    hasil = approval.decide(r["id_persetujuan"], True)
    assert hasil["hasil"]["status"] == "terbuka"
    with get_conn() as c:
        assert c.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1
