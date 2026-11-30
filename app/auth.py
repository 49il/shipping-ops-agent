"""Modul autentikasi JWT sederhana dan andal (berbasis HMAC-SHA256 bawaan Python).

Menyediakan pembuatan dan validasi token untuk peran 'customer' dan 'operator',
sehingga endpoint API terlindungi dari pemalsuan customer_id.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app import config

def _get_secret_key() -> bytes:
    return (config.OPERATOR_KEY or "shipping-ops-jwt-default-secret-key-2026").encode("utf-8")

TOKEN_EXPIRY_SECONDS = 86400 * 7  # 7 hari

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class UserContext:
    user_id: str
    role: str  # "customer" | "operator"
    nama: str


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("utf-8").rstrip("=")


def _b64url_decode(token: str) -> bytes:
    padded = token + "=" * (-len(token) % 4)
    return base64.urlsafe_b64decode(padded)


def create_jwt_token(user_id: str, role: str, nama: str) -> str:
    """Buat token JWT HS256."""
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user_id,
        "role": role,
        "name": nama,
        "iat": int(time.time()),
        "exp": int(time.time()) + TOKEN_EXPIRY_SECONDS,
    }
    h_bytes = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_bytes = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    secret = _get_secret_key()
    signature = hmac.new(secret, f"{h_bytes}.{p_bytes}".encode("utf-8"), hashlib.sha256).digest()
    s_bytes = _b64url_encode(signature)
    return f"{h_bytes}.{p_bytes}.{s_bytes}"


def verify_jwt_token(token: str) -> UserContext | None:
    """Verifikasi token JWT dan kembalikan UserContext bila valid."""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        h_bytes, p_bytes, s_bytes = parts
        secret = _get_secret_key()
        expected_sig = hmac.new(secret, f"{h_bytes}.{p_bytes}".encode("utf-8"), hashlib.sha256).digest()
        actual_sig = _b64url_decode(s_bytes)
        if not hmac.compare_digest(expected_sig, actual_sig):
            return None
        payload = json.loads(_b64url_decode(p_bytes).decode("utf-8"))
        if payload.get("exp", 0) < int(time.time()):
            return None  # expired
        return UserContext(
            user_id=payload["sub"],
            role=payload.get("role", "customer"),
            nama=payload.get("name", payload["sub"]),
        )
    except Exception:
        return None


def get_current_user(
    auth: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    x_operator_key: str | None = Header(default=None),
) -> UserContext:
    """Dependensi FastAPI: memeriksa X-Operator-Key atau token JWT di Authorization header."""
    # 1. Jika header X-Operator-Key disertakan dan cocok, langsung beri role operator
    from app.guardrails import approval
    if x_operator_key and approval.verify_operator_key(x_operator_key):
        return UserContext(user_id="operator", role="operator", nama="Operator Sistem")

    # 2. Cek JWT Bearer Token bila ada
    if auth and auth.credentials:
        user = verify_jwt_token(auth.credentials)
        if user:
            return user

    raise HTTPException(status_code=401, detail="Kunci operator tidak valid atau sesi kedaluwarsa.")
