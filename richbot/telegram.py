"""Bot do Telegram: comandos fechados, só em chat privado, só para usuários cadastrados."""

from __future__ import annotations

import hmac
import json
import logging
from collections.abc import Callable
from typing import Any

import requests
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import approvals
from .actions import Ctx, pause
from .analytics.analysis import analyse, report_text
from .audit import audit
from .runtime import Runtime, overview
from .security import Actor, RateLimiter
from .util import AppError, Forbidden, fmt_both, now_ms

log = logging.getLogger("richbot.telegram")
METHODS = {"sendMessage", "setWebhook"}
MAX_AGE_S = 600


class _From(BaseModel):
    model_config = ConfigDict(strict=True)
    id: int = Field(gt=0)
    is_bot: bool = False


class _Chat(BaseModel):
    model_config = ConfigDict(strict=True)
    id: int
    type: str = Field(max_length=20)


class _Message(BaseModel):
    model_config = ConfigDict(strict=True)
    sender: _From = Field(alias="from")
    chat: _Chat
    date: int = Field(gt=0)
    text: str = Field(max_length=4096)
    forward_origin: dict[str, Any] | None = None
    sender_chat: dict[str, Any] | None = None


class _Update(BaseModel):
    model_config = ConfigDict(strict=True)
    update_id: int = Field(ge=0)
    message: _Message


HELP = """Comandos
/status: estado do sistema
/report binance_spot:BTCUSDT: análise hipotética
/pending: pedidos aguardando resposta, com seu código
/approve ID CÓDIGO ou /reject ID
/risk: nível de operação; /risk NÍVEL MOTIVO pede a mudança
/backtest INSTRUMENTO ESTRATÉGIA: ema_cross ou rsi_reversion
/param NOME VALOR MOTIVO: pede mudança de parâmetro
/pause MOTIVO: pausa imediata
/resume MOTIVO: pede a retomada

O bot não envia ordens e nunca pede senha, token ou chave. Não os envie por aqui."""


class TelegramClient:
    """Fala apenas com api.telegram.org e apenas nos métodos listados."""

    def __init__(self, token: str) -> None:
        self._token = token

    def call(self, method: str, payload: dict[str, Any]) -> bool:
        if method not in METHODS:
            raise ValueError("método não permitido")
        try:
            r = requests.post(f"https://api.telegram.org/bot{self._token}/{method}", json=payload, timeout=(5, 15),
                              allow_redirects=False)
        except requests.RequestException as exc:
            # A exceção original traz a URL com o token: registre só o tipo.
            log.warning("telegram inacessível", extra={"fields": {"error": type(exc).__name__}})
            return False
        if r.status_code != 200:
            log.warning("telegram recusou a chamada", extra={"fields": {"method": method, "status": r.status_code}})
        return r.status_code == 200

    def send(self, chat_id: int, text: str) -> bool:
        return self.call("sendMessage", {"chat_id": chat_id, "text": text[:4000], "protect_content": True,
                                         "link_preview_options": {"is_disabled": True}})


Send = Callable[[int, str], bool]


def _state(d: dict[str, Any]) -> str:
    return "\n".join(f"  {k}: {v}" for k, v in d.items()) or "  (sem estado anterior)"


def approval_text(a: dict[str, Any], nonce: str, final: bool = False) -> str:
    head = "CONFIRMAÇÃO FINAL" if final else "Aprovação pendente"
    return (f"{head}: {a['title']}\nID {a['id']}, risco {a['risk']}\nPedido por {a['requester']}: {a['reason']}\n\n"
            f"Antes\n{_state(a['before'])}\n\nDepois\n{_state(a['after'])}\n\nImpacto: {a['impact']}\n"
            f"Votos: {len(a['votes'])} de {a['required_votes']}\nExpira em {fmt_both(a['expires_at'])}\n\n"
            f"/approve {a['id']} {nonce}\n/reject {a['id']}\n\nIsto não autoriza nenhuma transação financeira.")


class Bot:
    def __init__(self, ctx: Ctx, runtime: Runtime, send: Send) -> None:
        self.c, self.rt, self.send = ctx, runtime, send
        self._limit = RateLimiter(20, 60)
        self._denied = RateLimiter(3, 3600)
        self._bad_secret = RateLimiter(5, 3600)
        self.global_limit = RateLimiter(120, 60)

    def check_secret(self, header: str) -> bool:
        if not self.c.config.telegram_enabled:
            return False
        if hmac.compare_digest(header.encode(), self.c.config.telegram_webhook_secret.encode()):
            return True
        if self._bad_secret.allow("all"):
            audit(self.c.db, None, "telegram", "telegram.bad_secret", {})
        return False

    def actor(self, telegram_id: int) -> Actor | None:
        """Exige as duas coisas: estar na variável do servidor e ter usuário ativo vinculado."""
        if not self.c.config.telegram_enabled or telegram_id not in self.c.config.allowed_telegram_user_ids:
            return None
        u = self.c.db.one("SELECT id,username,role FROM users WHERE telegram_id=? AND active=1", (telegram_id,))
        return Actor(u["id"], u["username"], u["role"]) if u else None

    def handle(self, raw: Any) -> None:
        """A identidade vem só de from.id em chamada autenticada pelo segredo, e é conferida antes de qualquer handler."""
        try:
            u = _Update.model_validate(raw)
        except ValidationError:
            return
        m, tid = u.message, u.message.sender.id
        age = now_ms() // 1000 - m.date
        if not -60 <= age <= MAX_AGE_S or not self.c.db.run("INSERT OR IGNORE INTO tg_updates VALUES (?,?)", (u.update_id, now_ms())):
            return  # antiga, do futuro ou repetida
        if m.chat.type != "private" or m.chat.id != tid or m.sender.is_bot or m.forward_origin or m.sender_chat:
            return
        actor = self.actor(tid)
        if actor is None:
            if self._denied.allow(str(tid)):
                audit(self.c.db, None, "telegram", "telegram.denied", {"telegram_id": tid})
                self.send(tid, "Acesso não autorizado.")
            return
        if not self._limit.allow(str(tid)):
            return
        text = m.text
        try:
            reply = self.command(actor, text)
        except AppError as exc:
            reply = str(exc)
            if isinstance(exc, Forbidden):
                audit(self.c.db, actor, "telegram", "authz.denied", {"command": text.split()[0][:20]})
        except Exception:
            log.exception("erro em comando do telegram")
            reply = "O comando falhou. Nada foi alterado."
        self.send(tid, reply)

    def command(self, actor: Actor, text: str) -> str:
        parts = text.split()
        cmd, args = (parts[0].split("@")[0].lower(), parts[1:]) if parts else ("", [])
        c = self.c
        if cmd in ("/help", "/start"):
            return HELP
        if cmd == "/status":
            return self.status()
        if cmd == "/report":
            iid = args[0] if args else c.settings.get("watchlist")[0]
            return report_text(analyse(c.db, c.settings, iid))
        if cmd == "/pause":
            pause(c, actor, "telegram", " ".join(args)[:300] or "pausa pelo Telegram")
            return "Sistema pausado. Coleta e simulações pararam; os dados foram mantidos. Para voltar: /resume MOTIVO"
        if cmd == "/resume":
            return self._submit(actor, "resume", {}, " ".join(args))
        if cmd == "/risk":
            if not args:
                m = c.settings.get("risk_matrix")
                return f"Nível de operação: {c.settings.get('operating_level')}\n" + _state(m)
            return self._submit(actor, "set_operating_level", {"level": args[0]}, " ".join(args[1:]))
        if cmd == "/param" and len(args) >= 2:
            return self._submit(actor, "set_param", {"name": args[0], "value": args[1]}, " ".join(args[2:]))
        if cmd == "/backtest" and args:
            return self._submit(actor, "run_backtest", {"instrument": args[0],
                                "strategy": args[1] if len(args) > 1 else "ema_cross"}, "pedido pelo Telegram")
        if cmd == "/pending":
            return self.pending(actor)
        if cmd == "/approve":
            if len(args) != 2:
                return "Use /approve ID CÓDIGO. O código aparece em /pending."
            out = approvals.approve(c, actor, args[0], "telegram", args[1])
            if out["status"] == "confirm":
                return approval_text(out["approval"], out["nonce"], final=True)
            replies: dict[str, str] = {"executed": "Feito: " + out["approval"]["title"] + ".",
                    "waiting": "Seu voto foi registrado. Falta a aprovação de outra pessoa.",
                    "invalidated": "O estado mudou desde o pedido, que foi cancelado. Faça um novo."}
            return replies[out["status"]]
        if cmd == "/reject" and len(args) == 1:
            approvals.reject(c, actor, args[0], "telegram")
            return "Pedido rejeitado."
        return "Comando não reconhecido ou incompleto. Veja /help."

    def _submit(self, actor: Actor, name: str, payload: dict[str, Any], reason: str) -> str:
        out = approvals.submit(self.c, actor, "telegram", name, payload, reason)
        if out["status"] == "pending":
            a = out["approval"]
            self.notify_approvers(a["id"], skip=actor.id)
            return approval_text(a, approvals.challenge(self.c, actor, a["id"], "telegram"))
        sid = out["result"].get("simulation_id")
        if sid:
            r = json.loads(self.c.db.scalar("SELECT result_json FROM simulations WHERE id=?", (sid,)))
            m, bm = r["metrics"], r["benchmark"]
            return (f"{r['label']}\n{r['instrument']}, {r['strategy']}, {r['interval']}\nFora da amostra: {m['return_pct']}% "
                    f"(comprar e manter: {bm['return_pct']}%)\nQueda máxima: {m['max_drawdown_pct']}%\nOperações simuladas: "
                    f"{m['trades']}\nDesempenho passado não garante o futuro.")
        return "Feito."

    def pending(self, actor: Actor) -> str:
        out = []
        for a in approvals.listing(self.c, "pending", 10):
            try:
                out.append(approval_text(a, approvals.challenge(self.c, actor, a["id"], "telegram")))
            except AppError:
                continue  # não é elegível para este pedido
        return "\n\n".join(out[:3]) or "Nada aguarda sua resposta."

    def notify_approvers(self, aid: str, skip: int) -> None:
        a = approvals.view(self.c, aid)
        if a["risk"] < 4:
            return
        for u in self.c.db.all("SELECT * FROM users WHERE active=1 AND telegram_id IS NOT NULL AND role IN ('admin','owner') "
                               "AND id<>?", (skip,)):
            who = self.actor(u["telegram_id"])
            if who:
                try:
                    self.send(u["telegram_id"], approval_text(a, approvals.challenge(self.c, who, aid, "telegram")))
                except AppError:
                    continue

    def notify_critical(self, since: int) -> int:
        """Envia alertas críticos novos a administradores e devolve o novo marcador."""
        rows = self.c.db.all("SELECT * FROM alerts WHERE severity='critical' AND resolved_at IS NULL AND first_at>? "
                             "ORDER BY first_at", (since,))
        for u in self.c.db.all("SELECT telegram_id FROM users WHERE active=1 AND telegram_id IS NOT NULL "
                               "AND role IN ('admin','owner')"):
            if rows and self.actor(u["telegram_id"]):
                self.send(u["telegram_id"], "Alerta crítico\n" + "\n".join(r["message"] for r in rows[:5]))
        return max([since, *(int(r["first_at"]) for r in rows)])

    def status(self) -> str:
        o = overview(self.rt)
        lines = ["PAUSADO" if o["paused"] else "Monitorando", f"Agora: {fmt_both(o['now'])}",
                 f"Nível de operação: {o['operating_level']}", f"Modelo: {o['model']['version']}",
                 f"Memória: {o['memory']['cases']} casos, {o['memory']['pending']} pendentes"]
        if not o["persistent_storage"]:
            lines.append("ATENÇÃO: sem armazenamento durável; a memória se perde em um novo deploy.")
        for w in o["watch"]:
            q = next((x for x in w["quality"] if x["interval"] == "4h"), w["quality"][0])
            lines.append(f"{w['id']}: {q['interval']} {q['status']}, última vela {fmt_both(q['last_close'])}")
        lines += [f"Fonte {x['name']}: {x['status']}" for x in o["connectors"]]
        lines += [f"[{a['severity']}] {a['message']}" for a in o["alerts"][:5]]
        lines.append(f"Aprovações pendentes: {o['pending_approvals']}")
        return "\n".join(lines)
