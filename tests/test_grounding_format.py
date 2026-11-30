"""Grounding: perbedaan penulisan dari model asli tidak boleh dianggap angka karangan, tetapi angka baru tetap harus tertangkap."""
from app.guardrails import grounding


def test_unicode_spaces_ft_and_thousands_separator():
    answer = ("Tarif **kontainer 40\u202fft** dengan berat **28\u202f000\u202fkg** adalah **Rp\u202f11.580.000**. "
              "Ada kelebihan 2\u202f000\u202fkg di atas batas 26\u202f000\u202fkg.")
    evidence = ["Berapa tarif 40ft Jakarta ke Medan 28.000 kg?",
                '{"total_idr": 11580000, "berat_kg": 28000, "kelebihan_kg": 2000, "batas_kg": 26000}']
    assert grounding.check(answer, evidence).grounded


def test_un_number_with_space_and_nonbreaking_hyphen():
    answer = "Baterai lithium (UN\u202f3480 / UN\u202f3481) wajib deklarasi DG, lihat SOP\u201112 paling lambat 72\u202fjam sebelum ETD."
    evidence = ["Baterai lithium (UN3480 dan UN3481) wajib deklarasi DG paling lambat 72 jam sebelum ETD."]
    assert grounding.check(answer, evidence).grounded


def test_invented_numbers_are_still_caught():
    evidence = ['{"total_idr": 11580000}']
    assert not grounding.check("Total Rp\u202f12.000.000.", evidence).grounded
    assert not grounding.check("Estimasi 40\u202fft ke 99 pelabuhan.", evidence).grounded


def test_simple_arithmetic_from_evidence_is_grounded():
    evidence = ['{"kelebihan_kg": 2000, "biaya_kelebihan_idr": 240000}',
                '{"booking_kg": 17800, "invoice_kg": 18500}']
    assert grounding.check("Kelebihan 2.000 kg \u00d7 120 IDR/kg = 240.000 IDR.", evidence).grounded
    assert grounding.check("Selisih berat 700 kg antara invoice dan booking.", evidence).grounded


def test_arithmetic_allowance_does_not_accept_arbitrary_numbers():
    evidence = ['{"kelebihan_kg": 2000, "biaya_kelebihan_idr": 240000}']
    assert not grounding.check("Tarif per kg adalah 135 IDR.", evidence).grounded
    assert not grounding.check("Biaya tambahan 777.000 IDR.", evidence).grounded
