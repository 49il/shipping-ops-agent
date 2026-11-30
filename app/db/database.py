"""Akses SQLite dan skema database (semua data sintetis)."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from app import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS vessels (
    id INTEGER PRIMARY KEY, nama TEXT NOT NULL, kapasitas_teu INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY, vessel_id INTEGER NOT NULL REFERENCES vessels(id),
    asal TEXT NOT NULL, tujuan TEXT NOT NULL, etd TEXT NOT NULL, eta TEXT NOT NULL, status TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_schedules_route ON schedules(asal, tujuan, etd);
CREATE TABLE IF NOT EXISTS tariffs (
    id INTEGER PRIMARY KEY, asal TEXT NOT NULL, tujuan TEXT NOT NULL, jenis_kontainer TEXT NOT NULL,
    tarif_dasar INTEGER NOT NULL, batas_berat_kg INTEGER NOT NULL, biaya_kelebihan_per_kg INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY, nama TEXT NOT NULL, kontak_nama TEXT NOT NULL, email TEXT NOT NULL, telepon TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bookings (
    id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(id), consignee TEXT NOT NULL,
    asal TEXT NOT NULL, tujuan TEXT NOT NULL, jenis_kontainer TEXT NOT NULL, berat_kg INTEGER NOT NULL,
    status TEXT NOT NULL, schedule_id INTEGER REFERENCES schedules(id));
CREATE TABLE IF NOT EXISTS containers (
    nomor TEXT PRIMARY KEY, booking_id TEXT NOT NULL REFERENCES bookings(id),
    lokasi_terakhir TEXT NOT NULL, status TEXT NOT NULL, update_terakhir TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT, booking_id TEXT NOT NULL REFERENCES bookings(id),
    jenis TEXT NOT NULL, isi_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT NOT NULL, booking_id TEXT,
    ringkasan TEXT NOT NULL, prioritas TEXT NOT NULL, status TEXT NOT NULL, dibuat_pada TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pending_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, customer_id TEXT NOT NULL,
    tool TEXT NOT NULL, args_json TEXT NOT NULL, alasan TEXT NOT NULL, status TEXT NOT NULL,
    dibuat_pada TEXT NOT NULL, diputuskan_oleh TEXT, diputuskan_pada TEXT, hasil_json TEXT);
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    history_json TEXT NOT NULL DEFAULT '[]',
    mask_state_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL);
"""


@contextmanager
def get_conn():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(SCHEMA)
