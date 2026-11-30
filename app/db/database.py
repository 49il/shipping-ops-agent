"""Akses SQLite dan skema database Shipping Ops Assistant."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from app import config

SCHEMA = """
-- Riwayat rating interaksi asisten dari pengguna
CREATE TABLE IF NOT EXISTS interaction_ratings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    rating INTEGER NOT NULL, -- +1 untuk jempol atas, -1 untuk jempol bawah
    catatan TEXT,
    created_at TEXT NOT NULL
);

-- Metadata dokumen yang diunggah oleh admin
CREATE TABLE IF NOT EXISTS uploaded_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL UNIQUE,
    kode_dokumen TEXT NOT NULL,
    judul TEXT NOT NULL,
    ukuran_bytes INTEGER NOT NULL,
    uploaded_at TEXT NOT NULL
);

-- Sesi obrolan sederhana
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id TEXT PRIMARY KEY,
    history_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
"""


@contextmanager
def get_conn():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with get_conn() as conn:
        conn.executescript(SCHEMA)
