"""Ciclo de fundo: coleta, casos, maturação, backup e retenção. Cada passo é idempotente."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any

from . import __version__, paper
from .actions import Ctx
from .alerts import raise_alert, resolve_alert
from .approvals import expire
from .audit import verify_chain
from .market import store
from .market.ingest import Ingestor
from .market.transport import Transport
from .memory import cases
from .memory import model as mdl
from .util import digest, iso_utc, now_ms

# Evento de auditoria: (ocorrências em 15 min que disparam alerta, texto)
WATCH = {
    "auth.failed": (10, "falhas de login"),
    "telegram.denied": (5, "contatos não autorizados no Telegram"),
    "telegram.bad_secret": (3, "chamadas ao webhook com segredo errado"),
    "approval.bad_nonce": (5, "códigos de aprovação inválidos"),
    "authz.denied": (10, "ações sem permissão"),
}
log = logging.getLogger("richbot.runtime")


class Runtime:
    def __init__(self, ctx: Ctx, transport: Transport) -> None:
        self.c = ctx
        self.ingestor = Ingestor(ctx.db, transport, ctx.settings)
        self.started_at = now_ms()
        self.last_cycle: int | None = None
        self._next = {"ingest": 0, "macro": 0, "official": 0, "daily": 0}

    def tick(self) -> None:
        """Um passo falho não impede os outros, e vira alerta."""
        now, c = now_ms(), self.c
        self._step("aprovações", lambda: expire(c))
        self._step("vigilância", self.watch)
        if now >= self._next["daily"]:
            self._next["daily"] = now + 86_400_000
            self._step("rotina diária", self.daily)
        if not c.settings.get("paused"):
            if c.config.ingest_enabled and now >= self._next["ingest"]:
                self._next["ingest"] = now + int(c.settings.param("ingest_minutes") * 60_000)
                self._step("coleta", self.ingestor.run)
            if c.config.ingest_enabled and now >= self._next["macro"]:
                self._next["macro"] = now + 6 * 3_600_000
                self._step("séries do Banco Central", self.ingestor.run_macro)
            if c.config.ingest_enabled and now >= self._next["official"]:
                self._next["official"] = now + 3 * 3_600_000
                self._step("fontes oficiais", self.ingestor.run_official)
            self._step("casos", self.learn)
            self._step("paper trading", lambda: paper.step(c.db, c.settings))
        self.last_cycle = now_ms()

    def _step(self, name: str, fn: Any) -> None:
        try:
            fn()
        except Exception:
            log.exception("etapa falhou", extra={"fields": {"step": name}})
            raise_alert(self.c.db, f"step:{name}", "critical", f"A etapa '{name}' falhou. Veja os logs do servidor.")
        else:
            resolve_alert(self.c.db, f"step:{name}")

    def watch(self) -> None:
        db = self.c.db
        for event, (limit, what) in WATCH.items():
            n = db.scalar("SELECT COUNT(*) FROM audit WHERE event=? AND at>?", (event, now_ms() - 900_000))
            if n >= limit:
                raise_alert(db, f"security:{event}", "critical", f"{n} {what} nos últimos 15 minutos. Veja a auditoria.")
            else:
                resolve_alert(db, f"security:{event}")

    def learn(self) -> None:
        c = self.c
        for iid in c.settings.get("watchlist"):
            cases.create_case(c.db, c.settings, iid, c.config.git_commit)
            q = store.quality(c.db, iid, "4h", c.settings.param("stale_factor"))
            if q["status"] == "atrasado":
                raise_alert(c.db, f"stale:{iid}", "warning", f"{iid}: velas de 4h atrasadas. Análises vetadas.")
            elif q["status"] == "atual":
                resolve_alert(c.db, f"stale:{iid}")
        cases.mature(c.db)

    def daily(self) -> None:
        db, now = self.c.db, now_ms()
        if not verify_chain(db):
            raise_alert(db, "audit", "critical", "A cadeia da auditoria não confere. Investigue antes de continuar.")
        bad = [r["case_id"] for r in db.all("SELECT case_id, body_json, content_hash FROM cases")
               if digest(json.loads(r["body_json"])) != r["content_hash"]]
        if bad:
            raise_alert(db, "case_integrity", "critical", f"{len(bad)} casos não conferem com o hash original.")
        self.backup()
        cutoff = now - int(self.c.settings.param("retention_days_intraday")) * 86_400_000
        with db.tx():
            db.run("DELETE FROM candles WHERE interval IN ('15m','1h') AND open_time<?", (cutoff,))
            db.run("DELETE FROM sessions WHERE expires_at<?", (now,))
            db.run("DELETE FROM challenges WHERE expires_at<?", (now - 86_400_000,))
            db.run("DELETE FROM tg_updates WHERE at<?", (now - 7 * 86_400_000,))

    def backup(self, keep: int = 7) -> Path | None:
        """Cópia consistente ao lado do banco. Com BACKUP_ENCRYPTION_KEY, o arquivo é cifrado."""
        c = self.c
        if c.db.path == ":memory:":
            return None
        folder = Path(c.db.path).parent / "backups"
        folder.mkdir(exist_ok=True, mode=0o700)
        if shutil.disk_usage(folder).free < Path(c.db.path).stat().st_size * 2:
            raise_alert(c.db, "backup", "critical", "Sem espaço para o backup diário.")
            return None
        stamp = (iso_utc(now_ms()) or "").replace(":", "")
        out = folder / f"richbot-{stamp}.db"
        c.db.backup_to(str(out))
        if c.config.backup_encryption_key:
            from cryptography.fernet import Fernet

            enc = out.with_suffix(".db.enc")
            enc.write_bytes(Fernet(c.config.backup_encryption_key).encrypt(out.read_bytes()))
            out.unlink()
            out = enc
        os.chmod(out, 0o600)
        for old in sorted(folder.glob("richbot-*"))[:-keep]:
            old.unlink()
        resolve_alert(c.db, "backup")
        return out

    async def loop(self) -> None:
        while True:
            await asyncio.to_thread(self.tick)
            await asyncio.sleep(30)


def overview(rt: Runtime) -> dict[str, Any]:
    c = rt.c
    now, db, s = now_ms(), c.db, c.settings
    watch = []
    for iid in s.get("watchlist"):
        inst = db.one("SELECT * FROM instruments WHERE id=?", (iid,))
        watch.append({"id": iid, "instrument": inst,
                      "quality": [store.quality(db, iid, iv, s.param("stale_factor"), now) for iv in s.get("intervals")]})
    known = {r["name"]: r for r in db.all("SELECT * FROM connectors")}
    official = {"bcb_sgs", "feed_fed", "feed_bce"} | ({"cvm_fii"} & set(known))
    names = sorted({i["id"].partition(":")[0] for i in watch if not i["id"].startswith("csv:")} | official)
    m = db.one("SELECT version,interval,horizon_bars,promoted_at FROM models WHERE status='active'")
    return {
        "now": now, "timezone": "America/Sao_Paulo (UTC-3); dados em UTC", "version": __version__,
        "commit": c.config.git_commit, "environment": c.config.environment, "started_at": rt.started_at,
        "last_cycle": rt.last_cycle, "paused": s.get("paused"), "ingest_enabled": c.config.ingest_enabled,
        "persistent_storage": c.config.persistent_storage, "telegram_enabled": c.config.telegram_enabled,
        "telegram_problem": c.config.telegram_problem,
        "admins_without_mfa": db.scalar(
            "SELECT COUNT(*) FROM users WHERE active=1 AND role IN ('admin','owner') AND mfa_secret IS NULL"),
        "operating_level": s.get("operating_level"), "risk_matrix": s.get("risk_matrix"), "watch": watch,
        "connectors": [known.get(n) or {"name": n, "status": "sem dados", "last_ok": None, "last_error": None}
                       for n in names],
        "model": m or {"version": mdl.BASELINE}, "memory": cases.evaluation(db),
        "alerts": db.all("SELECT severity,message,first_at,last_at,count FROM alerts WHERE resolved_at IS NULL "
                         "ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, last_at DESC"),
        "pending_approvals": db.scalar("SELECT COUNT(*) FROM approvals WHERE status='pending' AND expires_at>?", (now,)),
    }
