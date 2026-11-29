"""API FastAPI: chat, antrean persetujuan operator, dan ringkasan metrik.

Catatan: customer_id pada /chat adalah pengganti autentikasi untuk demo. Pada sistem nyata, identitas pelanggan
harus berasal dari sesi/token login, bukan dari isi permintaan.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import config
from app.agent.loop import get_agent
from app.db.database import get_conn, init_db
from app.db.seed import seed_database
from app.guardrails import approval
from app.monitoring import logger


@asynccontextmanager
async def lifespan(app: FastAPI):
    if config.DB_PATH.exists():
        init_db()
    else:
        seed_database()
    yield


app = FastAPI(title="Shipping Ops Agent", version="0.1.0", lifespan=lifespan,
              description="Demo agent operasional pelayaran. Semua data sintetis.")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    customer_id: str = Field(min_length=1, max_length=20)
    session_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


def require_operator(x_operator_key: str | None = Header(default=None)) -> None:
    if not approval.verify_operator_key(x_operator_key):
        raise HTTPException(status_code=401, detail="Kunci operator tidak valid.")


def _customer_exists(customer_id: str) -> bool:
    with get_conn() as c:
        return c.execute("SELECT 1 FROM customers WHERE id=?", (customer_id,)).fetchone() is not None


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "providers": config.LLM_PROVIDERS}


@app.post("/chat")
def chat(req: ChatRequest) -> dict:
    if not _customer_exists(req.customer_id):
        raise HTTPException(status_code=404, detail="Pelanggan tidak dikenal.")
    return get_agent().run(req.message, req.customer_id, req.session_id).to_dict()


@app.get("/operator/pending", dependencies=[Depends(require_operator)])
def pending() -> list[dict]:
    return approval.list_actions("menunggu")


def _decide(action_id: int, approve: bool, key: str | None) -> dict:
    try:
        return approval.decide(action_id, approve, operator="operator")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/operator/approvals/{action_id}/approve", dependencies=[Depends(require_operator)])
def approve(action_id: int, x_operator_key: str | None = Header(default=None)) -> dict:
    return _decide(action_id, True, x_operator_key)


@app.post("/operator/approvals/{action_id}/reject", dependencies=[Depends(require_operator)])
def reject(action_id: int, x_operator_key: str | None = Header(default=None)) -> dict:
    return _decide(action_id, False, x_operator_key)


@app.get("/metrics", dependencies=[Depends(require_operator)])
def metrics() -> dict:
    return logger.summarize(logger.read_events())


# Antarmuka web statis (HTML + Tailwind + JS). Dipasang paling akhir supaya tidak menimpa endpoint di atas.
_WEB_DIR = Path(__file__).resolve().parent.parent / "web"
if _WEB_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=_WEB_DIR, html=True), name="ui")
