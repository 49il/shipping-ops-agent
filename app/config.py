"""Konfigurasi aplikasi (dibaca dari environment / file .env)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

# Path dibaca secara dinamis (config.DB_PATH) supaya mudah diganti saat pengujian.
DB_PATH = Path(os.getenv("DB_PATH", BASE_DIR / "data" / "shipping.db"))
LOG_PATH = Path(os.getenv("LOG_PATH", BASE_DIR / "logs" / "events.jsonl"))
SOP_FILE = Path(os.getenv("SOP_FILE", BASE_DIR / "data" / "sop" / "sop_operasional.md"))

LLM_PROVIDERS = [p.strip().lower() for p in os.getenv("LLM_PROVIDERS", "mock").split(",") if p.strip()]
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

REFERENCE_DATE = os.getenv("REFERENCE_DATE", "2026-12-01")
OPERATOR_KEY = os.getenv("OPERATOR_KEY", "")
USE_LLM_JUDGE = os.getenv("USE_LLM_JUDGE", "0") == "1"
N8N_WEBHOOK_URL = os.getenv("N8N_WEBHOOK_URL", "")

MAX_AGENT_STEPS = int(os.getenv("MAX_AGENT_STEPS", "6"))
MAX_TOOL_CALLS_PER_TURN = int(os.getenv("MAX_TOOL_CALLS_PER_TURN", "8"))
SOP_MIN_SCORE = float(os.getenv("SOP_MIN_SCORE", "1.5"))

# Bila semua provider kena batas permintaan (HTTP 429): tunggu LLM_RATE_WAIT detik (x percobaan ke-n), ulang sampai
# LLM_RATE_RETRIES kali. Default 0 (tidak menunggu) supaya API tetap responsif; evaluasi --live mengaktifkannya.
LLM_RATE_RETRIES = int(os.getenv("LLM_RATE_RETRIES", "0"))
LLM_RATE_WAIT = float(os.getenv("LLM_RATE_WAIT", "15"))
