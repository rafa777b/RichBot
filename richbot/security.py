"""Senhas, sessões, convites e limites de tentativa."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from . import mfa
from .audit import audit
from .db import Database
from .util import AppError, Forbidden, now_ms, sha256

SESSION_MS = 8 * 3_600_000
IDLE_MS = 60 * 60_000
INVITE_MS = 24 * 3_600_000
_N, _R, _P = 2**15, 8, 1
ROLES = {"viewer": 0, "operator": 1, "admin": 2, "owner": 3}


@dataclass(frozen=True)
class Actor:
    id: int
    username: str
    role: str

    def at_least(self, role: str) -> bool:
        return ROLES[self.role] >= ROLES[role]


class MfaRequired(AppError):
    status = 401


@cache
def common_passwords() -> frozenset[str]:
    text = (Path(__file__).parent / "data" / "common_passwords.txt").read_text("utf-8")
    return frozenset(text.splitlines())


def check_new_password(password: str, username: str = "") -> None:
    """Comprimento, lista de senhas comuns e palavras do contexto. Sem regras de composição."""
    if not 12 <= len(password) <= 256:
        raise AppError("A senha deve ter de 12 a 256 caracteres.")
    low = password.lower()
    context = [w for w in ("richbot", username.lower()) if len(w) >= 4 and w in low]
    rest = low
    for w in context:
        rest = rest.replace(w, "")
    if low in common_passwords() or len(set(low)) < 5 or (context and len(rest) < 8):
        raise AppError("Esta senha é fácil de adivinhar. Use uma frase longa ou um gerenciador de senhas.")


def hash_password(password: str, username: str = "") -> str:
    check_new_password(password, username)
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=2**26)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(key).decode()}"


def verify_password(password: str, stored: str | None) -> bool:
    # Conta inexistente gasta o mesmo tempo, para não revelar quais usuários existem.
    ref = stored or "scrypt$" + base64.b64encode(b"0" * 16).decode() + "$" + base64.b64encode(b"0" * 64).decode()
    _, salt, key = ref.split("$")
    got = hashlib.scrypt(
        password.encode()[:1024], salt=base64.b64decode(salt), n=_N, r=_R, p=_P, maxmem=2**26
    )
    return hmac.compare_digest(got, base64.b64decode(key)) and stored is not None


class RateLimiter:
    def __init__(self, limit: int, window_s: float) -> None:
        self.limit, self.window = limit, window_s
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 5000:
                self._hits = {k: q for k, q in self._hits.items() if q and q[-1] > now - self.window}
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True


def _actor(row: dict[str, Any]) -> Actor:
    return Actor(row["id"], row["username"], row["role"])


def check_password(db: Database, username: str, password: str, channel: str, key: str = "", code: str | None = None) -> Actor:
    """Confere a senha e, se ativo, o segundo fator, com bloqueio progressivo por conta."""
    row = db.one("SELECT * FROM users WHERE username=?", (username,))
    now = now_ms()
    if row and row["locked_until"] > now:
        raise AppError("Muitas tentativas. Aguarde alguns minutos.", 429)
    ok = verify_password(password, row["password_hash"] if row else None)
    if row and ok and row["active"] and row["mfa_secret"]:
        if not code:
            raise MfaRequired("Digite o código do seu aplicativo autenticador.")
        ok = mfa.verify(db, key, row["id"], code)
    if row and ok and row["active"]:
        db.run("UPDATE users SET failed_logins=0, locked_until=0 WHERE id=?", (row["id"],))
        return _actor(row)
    if row:
        fails = row["failed_logins"] + 1
        lock = now + min(900_000, 30_000 * 2 ** (fails - 5)) if fails >= 5 else 0
        db.run("UPDATE users SET failed_logins=?, locked_until=? WHERE id=?", (fails, lock, row["id"]))
        audit(db, _actor(row), channel, "auth.failed", {"failures": fails})
    else:
        audit(db, None, channel, "auth.failed", {"unknown_user": True})
    raise AppError("Usuário, senha ou código incorretos.", 401)


def create_session(db: Database, actor: Actor) -> tuple[str, str]:
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = now_ms()
    db.run("INSERT INTO sessions(token_hash,user_id,csrf,created_at,expires_at,last_seen) VALUES (?,?,?,?,?,?)",
           (sha256(token), actor.id, csrf, now, now + SESSION_MS, now))
    return token, csrf


def session_actor(db: Database, token: str | None, touch: bool = True) -> tuple[Actor, str] | None:
    """Limite absoluto de 8 h e de 60 min sem uso. A atualização automática da tela não conta como uso."""
    if not token:
        return None
    row = db.one(
        "SELECT u.*, s.csrf, s.last_seen FROM sessions s JOIN users u ON u.id=s.user_id "
        "WHERE s.token_hash=? AND s.expires_at>? AND s.last_seen>? AND u.active=1",
        (sha256(token), now_ms(), now_ms() - IDLE_MS),
    )
    if row and touch and now_ms() - row["last_seen"] > 60_000:
        db.run("UPDATE sessions SET last_seen=? WHERE token_hash=?", (now_ms(), sha256(token)))
    return (_actor(row), row["csrf"]) if row else None


def bootstrap_owner(
    db: Database, expected: str, token: str, username: str, password: str, telegram_id: int | None
) -> Actor:
    """Cria o primeiro owner. Só funciona uma vez, com o token definido no painel do host."""
    if not expected or not hmac.compare_digest(expected.encode(), token.encode()):
        audit(db, None, "gui", "setup.denied", {})
        raise Forbidden("Token de configuração inválido ou não definido no servidor.")
    hashed = hash_password(password, username)
    with db.tx():
        if db.scalar("SELECT COUNT(*) FROM users"):
            raise Forbidden("A configuração inicial já foi concluída.")
        uid = db.insert(
            "INSERT INTO users(username,role,telegram_id,password_hash,created_at) VALUES (?,'owner',?,?,?)",
            (username, telegram_id, hashed, now_ms()),
        )
        actor = Actor(uid, username, "owner")
        audit(db, actor, "gui", "setup.owner_created", {})
    return actor


def create_invite(db: Database, actor: Actor, user_id: int) -> str:
    if not actor.at_least("admin"):
        raise Forbidden("Só administradores criam convites.")
    row = db.one("SELECT * FROM users WHERE id=? AND active=1", (user_id,))
    if not row:
        raise AppError("Usuário não encontrado.", 404)
    # Definir a senha de alguém equivale a assumir a conta: nunca para papel igual ou maior.
    if actor.role != "owner" and ROLES[row["role"]] >= ROLES[actor.role]:
        raise Forbidden("Só o owner cria convite para este papel.")
    token = secrets.token_urlsafe(32)
    with db.tx():
        db.run("UPDATE invites SET used_at=? WHERE user_id=? AND used_at IS NULL", (now_ms(), user_id))
        db.run("INSERT INTO invites VALUES (?,?,?,NULL)", (sha256(token), user_id, now_ms() + INVITE_MS))
        audit(db, actor, "gui", "user.invited", {"user": row["username"]})
    return token


def change_password(db: Database, actor: Actor, new: str, keep_token: str) -> None:
    hashed = hash_password(new, actor.username)
    with db.tx():
        db.run("UPDATE users SET password_hash=? WHERE id=?", (hashed, actor.id))
        db.run("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (actor.id, sha256(keep_token)))
        audit(db, actor, "gui", "user.password_changed", {})


def revoke_sessions(db: Database, actor: Actor, user_id: int, keep_token: str | None = None) -> int:
    row = db.one("SELECT username, role FROM users WHERE id=?", (user_id,))
    if not row:
        raise AppError("Usuário não encontrado.", 404)
    if user_id != actor.id and actor.role != "owner" and ROLES[row["role"]] >= ROLES[actor.role]:
        raise Forbidden("Só o owner encerra sessões deste papel.")
    with db.tx():
        n = db.run("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (user_id, sha256(keep_token or "")))
        audit(db, actor, "gui", "session.revoked", {"user": row["username"], "count": n})
    return n


def accept_invite(db: Database, token: str, password: str) -> None:
    check_new_password(password)
    with db.tx():
        row = db.one(
            "SELECT i.user_id, u.username, u.role FROM invites i JOIN users u ON u.id=i.user_id "
            "WHERE i.token_hash=? AND i.used_at IS NULL AND i.expires_at>? AND u.active=1",
            (sha256(token), now_ms()),
        )
        if not row:
            raise Forbidden("Convite inválido, usado ou expirado.")
        uid = row["user_id"]
        hashed = hash_password(password, row["username"])
        db.run("UPDATE invites SET used_at=? WHERE token_hash=?", (now_ms(), sha256(token)))
        db.run("UPDATE users SET password_hash=?, failed_logins=0, locked_until=0 WHERE id=?", (hashed, uid))
        db.run("DELETE FROM sessions WHERE user_id=?", (uid,))
        audit(db, Actor(uid, row["username"], row["role"]), "gui", "user.password_set", {})
