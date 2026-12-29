"""TOTP (RFC 6238, SHA-1, 6 dígitos, 30 s). O segredo é cifrado no banco com DATA_ENCRYPTION_KEY."""

from __future__ import annotations

import base64
import hmac
import secrets
import struct
import time

from cryptography.fernet import Fernet, InvalidToken

from .db import Database
from .util import AppError


def code_at(secret: str, step: int) -> str:
    mac = hmac.digest(base64.b32decode(secret), struct.pack(">Q", step), "sha1")
    i = mac[-1] & 15
    return f"{(int.from_bytes(mac[i:i + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06d}"


def _box(key: str) -> Fernet:
    if not key:
        raise AppError("A verificação em duas etapas exige DATA_ENCRYPTION_KEY no servidor.", 409)
    return Fernet(key)


def _match(secret: str, code: str, after: int) -> int | None:
    """Aceita a janela atual e uma vizinha de cada lado, e nunca um passo já usado."""
    now = int(time.time()) // 30
    for step in (now - 1, now, now + 1):
        if step > after and hmac.compare_digest(code_at(secret, step), code.strip()):
            return step
    return None


def enrol(db: Database, key: str, user_id: int) -> str:
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    db.run("UPDATE users SET mfa_pending=? WHERE id=?", (_box(key).encrypt(secret.encode()).decode(), user_id))
    return secret


def confirm(db: Database, key: str, user_id: int, code: str) -> bool:
    with db.tx():
        pending = db.scalar("SELECT mfa_pending FROM users WHERE id=?", (user_id,))
        if not pending:
            raise AppError("Gere uma nova chave antes de confirmar.")
        step = _match(_open(key, pending), code, 0)
        if step is None:
            return False
        db.run("UPDATE users SET mfa_secret=mfa_pending, mfa_pending=NULL, mfa_last_step=? WHERE id=?", (step, user_id))
        return True


def _open(key: str, token: str) -> str:
    try:
        return _box(key).decrypt(token.encode()).decode()
    except InvalidToken:
        raise AppError("O servidor não consegue ler a verificação em duas etapas. Confira DATA_ENCRYPTION_KEY.", 409) from None


def verify(db: Database, key: str, user_id: int, code: str) -> bool:
    with db.tx():
        u = db.one("SELECT mfa_secret, mfa_last_step FROM users WHERE id=?", (user_id,))
        if not u or not u["mfa_secret"]:
            return False
        step = _match(_open(key, u["mfa_secret"]), code, u["mfa_last_step"])
        if step is None:
            return False
        db.run("UPDATE users SET mfa_last_step=? WHERE id=?", (step, user_id))
        return True
