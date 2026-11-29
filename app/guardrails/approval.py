"""Human-in-the-loop: aksi berisiko diantrekan dan baru dijalankan setelah operator menyetujuinya.

Agent hanya bisa MEMINTA persetujuan. Keputusan dibuat lewat endpoint operator yang dilindungi OPERATOR_KEY,
jadi isi percakapan (termasuk injection) tidak pernah bisa menyetujui aksinya sendiri.
"""
from __future__ import annotations

import hmac
import json
from datetime import datetime, timezone

from app import config
from app.db.database import get_conn
from app.monitoring.logger import log_event


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def verify_operator_key(key: str | None) -> bool:
    """Gagal tertutup: jika OPERATOR_KEY kosong, tidak ada yang bisa memutuskan."""
    expected = config.OPERATOR_KEY
    if not expected or not key:
        return False
    return hmac.compare_digest(key.encode("utf-8"), expected.encode("utf-8"))


def create_pending(session_id: str, customer_id: str, tool: str, args: dict, alasan: str) -> int:
    with get_conn() as c:
        cur = c.execute(
            "INSERT INTO pending_actions(session_id, customer_id, tool, args_json, alasan, status, dibuat_pada) "
            "VALUES (?,?,?,?,?,?,?)",
            (session_id, customer_id, tool, json.dumps(args, ensure_ascii=False), alasan, "menunggu", _now()),
        )
        action_id = cur.lastrowid
    log_event("approval", decision="diminta", tool=tool, action_id=action_id, reason=alasan, session_id=session_id)
    return action_id


def get(action_id: int) -> dict | None:
    with get_conn() as c:
        row = c.execute("SELECT * FROM pending_actions WHERE id=?", (action_id,)).fetchone()
    return dict(row) if row else None


def list_actions(status: str | None = "menunggu") -> list[dict]:
    with get_conn() as c:
        if status:
            rows = c.execute("SELECT * FROM pending_actions WHERE status=? ORDER BY id", (status,)).fetchall()
        else:
            rows = c.execute("SELECT * FROM pending_actions ORDER BY id DESC LIMIT 100").fetchall()
    return [dict(r) for r in rows]


def decide(action_id: int, approve: bool, operator: str = "operator") -> dict:
    """Setujui/tolak aksi. Aksi yang disetujui dijalankan ulang dengan validasi penuh oleh tool-nya."""
    from app.agent import tools  # impor lokal: menghindari impor melingkar dengan tools.py

    new_status = "disetujui" if approve else "ditolak"
    with get_conn() as c:
        cur = c.execute(
            "UPDATE pending_actions SET status=?, diputuskan_oleh=?, diputuskan_pada=? WHERE id=? AND status='menunggu'",
            (new_status, operator, _now(), action_id),
        )
        if cur.rowcount == 0:
            raise ValueError("Aksi tidak ditemukan atau sudah diputuskan.")
    action = get(action_id)
    result = None
    if approve:
        result = tools.execute_approved(action)
        with get_conn() as c:
            c.execute("UPDATE pending_actions SET hasil_json=? WHERE id=?",
                      (json.dumps(result, ensure_ascii=False), action_id))
    log_event("approval", decision=new_status, tool=action["tool"], action_id=action_id, operator=operator)
    return {"id": action_id, "status": new_status, "hasil": result}
