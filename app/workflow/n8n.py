"""Workflow otomatis: teruskan tiket eskalasi ke webhook n8n (email/Telegram diatur di sisi n8n).

Isi tiket diredaksi dari PII sebelum meninggalkan sistem. Kegagalan webhook tidak boleh menggagalkan pembuatan tiket.
"""
from __future__ import annotations

import requests

from app import config
from app.guardrails.masking import redact
from app.monitoring.logger import log_event


def notify_ticket(ticket: dict) -> bool:
    url = config.N8N_WEBHOOK_URL
    if not url:
        return False
    payload = {k: redact(v) if isinstance(v, str) else v for k, v in ticket.items()}
    try:
        resp = requests.post(url, json=payload, timeout=3)
        resp.raise_for_status()
    except requests.RequestException as exc:
        log_event("workflow", target="n8n", ok=False, error=type(exc).__name__, ticket_id=ticket.get("id"))
        return False
    log_event("workflow", target="n8n", ok=True, ticket_id=ticket.get("id"))
    return True
