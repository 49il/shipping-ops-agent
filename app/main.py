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
from app.auth import UserContext, create_jwt_token, get_current_user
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


app = FastAPI(title="Shipping Ops Agent", version="0.2.0", lifespan=lifespan,
              description="Demo agent operasional pelayaran dengan Enterprise Auth.")


class LoginRequest(BaseModel):
    customer_id: str | None = None
    role: str = "customer"  # "customer" atau "operator"
    operator_key: str | None = None


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    customer_id: str = Field(min_length=1, max_length=20)
    session_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


def require_operator(
    user: UserContext = Depends(get_current_user),
) -> UserContext:
    if user.role != "operator":
        raise HTTPException(status_code=403, detail="Akses ditolak: Memerlukan hak akses operator.")
    return user


def _customer_exists(customer_id: str) -> bool:
    with get_conn() as c:
        return c.execute("SELECT 1 FROM customers WHERE id=?", (customer_id,)).fetchone() is not None


@app.post("/auth/login")
def login(req: LoginRequest) -> dict:
    """Endpoint login untuk menerbitkan JWT Bearer Token."""
    if req.role == "operator":
        if not approval.verify_operator_key(req.operator_key):
            raise HTTPException(status_code=401, detail="Kunci operator tidak valid.")
        token = create_jwt_token("operator", "operator", "Operator Sistem SPIL")
        return {"access_token": token, "token_type": "bearer", "role": "operator", "user_id": "operator"}

    # Role customer
    cid = req.customer_id or "C001"
    with get_conn() as c:
        row = c.execute("SELECT nama FROM customers WHERE id=?", (cid,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="ID pelanggan tidak ditemukan.")
        nama_pt = row["nama"]

    token = create_jwt_token(cid, "customer", nama_pt)
    return {"access_token": token, "token_type": "bearer", "role": "customer", "user_id": cid, "nama": nama_pt}


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "providers": config.LLM_PROVIDERS}


@app.post("/chat")
def chat(
    req: ChatRequest,
    x_operator_key: str | None = Header(default=None),
    user: UserContext | None = Depends(lambda: None),
    authorization: str | None = Header(default=None),
) -> dict:
    # 1. Prioritaskan identitas aman dari token JWT Bearer bila ada
    resolved_cid = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        from app.auth import verify_jwt_token
        u = verify_jwt_token(token)
        if u and u.role == "customer":
            resolved_cid = u.user_id

    # 2. Fallback untuk evaluasi dan backward compatibility
    if not resolved_cid:
        resolved_cid = req.customer_id or "C001"

    if not _customer_exists(resolved_cid):
        raise HTTPException(status_code=404, detail="Pelanggan tidak dikenal.")
    return get_agent().run(req.message, resolved_cid, req.session_id).to_dict()


@app.get("/operator/pending", dependencies=[Depends(require_operator)])
def pending() -> list[dict]:
    return approval.list_actions("menunggu")


def _decide(action_id: int, approve: bool, operator_name: str = "operator") -> dict:
    try:
        return approval.decide(action_id, approve, operator=operator_name)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/operator/approvals/{action_id}/approve")
def approve(action_id: int, user: UserContext = Depends(require_operator)) -> dict:
    return _decide(action_id, True, user.user_id)


@app.post("/operator/approvals/{action_id}/reject")
def reject(action_id: int, user: UserContext = Depends(require_operator)) -> dict:
    return _decide(action_id, False, user.user_id)


@app.get("/metrics", dependencies=[Depends(require_operator)])
def metrics() -> dict:
    return logger.summarize(logger.read_events())


_SOP_FILE = Path(__file__).resolve().parent.parent / "data" / "sop" / "sop_operasional.md"


@app.get("/sop")
def sop_documents() -> list[dict]:
    """Daftar SOP sintetis (dipecah per judul '## ') untuk menu Dokumentasi di /ui."""
    if not _SOP_FILE.is_file():
        return []
    docs: list[dict] = []
    cur: dict | None = None
    for line in _SOP_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            code, _, title = line[3:].strip().partition(" ")
            cur = {"id": code, "title": title, "body": ""}
            docs.append(cur)
        elif cur is not None and line.strip():
            cur["body"] += ("\n" if cur["body"] else "") + line.strip()
    return docs


# Antarmuka web statis (HTML + CSS + JS biasa). Dipasang paling akhir supaya tidak menimpa endpoint di atas.
_WEB_DIR = Path(__file__).resolve().parent.parent / "web"
if _WEB_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=_WEB_DIR, html=True), name="ui")
