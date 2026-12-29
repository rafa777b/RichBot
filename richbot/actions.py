"""Registro fechado de ações. Tudo o que GUI e Telegram podem mudar está aqui, e nenhuma ação é financeira."""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .analytics import simulate
from .audit import audit
from .config import Config
from .db import Database
from .market import store
from .market.schema import Instrument
from .memory import model as mdl
from .security import ROLES, Actor
from .settings import PARAMS, RISK_DEFAULT, RISK_FLOOR, Settings
from .util import INTERVAL_MS, AppError, Forbidden, canonical, digest, now_ms

INSTRUMENT_RE = re.compile(r"(binance_spot|binance_usdm):[A-Z0-9]{5,20}|csv:[A-Z0-9._-]{1,24}")


@dataclass
class Ctx:
    db: Database
    settings: Settings
    config: Config


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Empty(Payload):
    pass


class SetParam(Payload):
    name: str
    value: float

    @field_validator("name")
    @classmethod
    def known(cls, v: str) -> str:
        if v not in PARAMS:
            raise ValueError("parâmetro desconhecido")
        return v


class SetWatchlist(Payload):
    instruments: list[str] = Field(min_length=1, max_length=20)
    intervals: list[Literal["15m", "1h", "4h", "1d", "1w"]] = Field(min_length=1)

    @field_validator("instruments")
    @classmethod
    def valid(cls, v: list[str]) -> list[str]:
        if not all(INSTRUMENT_RE.fullmatch(i) for i in v):
            raise ValueError("instrumento inválido; use provedor:SÍMBOLO, ex. binance_spot:BTCUSDT")
        return sorted(set(v))


class ImportSeries(Payload):
    symbol: str = Field(pattern=r"^[A-Z0-9._-]{1,24}$")
    venue: str = Field(min_length=1, max_length=60)
    asset_class: str = Field(min_length=1, max_length=40)
    currency: str = Field(pattern=r"^[A-Z]{3,5}$")
    interval: Literal["15m", "1h", "4h", "1d", "1w"]
    adjustment: Literal["bruto", "ajustado"]
    source: str = Field(min_length=3, max_length=200)
    csv: str = Field(max_length=900_000)


class Backtest(Payload):
    instrument: str = Field(max_length=60)
    interval: Literal["1h", "4h", "1d"] = "4h"
    strategy: Literal["ema_cross", "rsi_reversion"] = "ema_cross"


class Scenario(Payload):
    instrument: str = Field(max_length=60)
    interval: Literal["1h", "4h", "1d"] = "1d"
    horizon: int = Field(30, ge=2, le=250)
    paths: int = Field(2000, ge=200, le=10_000)
    block: int = Field(5, ge=1, le=30)


class Level(Payload):
    level: int = Field(ge=1, le=4)


class Matrix(Payload):
    action: str
    risk: int = Field(ge=1, le=4)


class ModelRef(Payload):
    version: str = Field(max_length=80)


class ResetMfa(Payload):
    username: str = Field(pattern=r"^[A-Za-z0-9._-]{3,32}$")


class UpsertUser(Payload):
    username: str = Field(pattern=r"^[A-Za-z0-9._-]{3,32}$")
    role: Literal["viewer", "operator", "admin", "owner"]
    telegram_id: int | None = Field(None, gt=0)
    active: bool = True


@dataclass(frozen=True)
class Action:
    name: str
    title: str
    impact: str
    role: str
    schema: type[Payload]
    state: Callable[[Ctx, Any], dict[str, Any]]
    after: Callable[[Ctx, Any], dict[str, Any]]
    execute: Callable[[Ctx, Any, Actor, str], dict[str, Any]]
    simulation: bool = False
    always: bool = False  # permanece disponível em qualquer nível de operação
    slow: bool = False
    paused_ok: bool = False  # contenção e retomada seguem disponíveis durante a pausa


# --- implementações ---
def _params_exec(c: Ctx, p: SetParam, a: Actor, why: str) -> dict[str, Any]:
    c.settings.set("params", {**c.settings.get("params"), p.name: p.value}, a.username, why)
    return {p.name: p.value}


def _params_after(c: Ctx, p: SetParam) -> dict[str, Any]:
    _, lo, hi, desc = PARAMS[p.name]
    if not lo <= p.value <= hi:
        raise AppError(f"{desc}: use um valor de {lo:g} a {hi:g}.")
    if p.name in ("horizon_bars", "paper_enabled") and p.value != int(p.value):
        raise AppError("Este parâmetro precisa ser um número inteiro.")
    return {p.name: p.value}


def _watch_exec(c: Ctx, p: SetWatchlist, a: Actor, why: str) -> dict[str, Any]:
    c.settings.set("watchlist", p.instruments, a.username, why)
    c.settings.set("intervals", sorted(set(p.intervals), key=lambda i: INTERVAL_MS[i]), a.username, why)
    return {"instruments": len(p.instruments)}


def _import_after(c: Ctx, p: ImportSeries) -> dict[str, Any]:
    cs = store.parse_csv(p.csv, p.interval)
    return {"instrument": f"csv:{p.symbol}", "candles": len(cs), "first_open": cs[0].open_time,
            "last_open": cs[-1].open_time, "source": p.source, "adjustment": p.adjustment, "sha256": digest(p.csv)[:16]}


def _import_exec(c: Ctx, p: ImportSeries, a: Actor, why: str) -> dict[str, Any]:
    iid = f"csv:{p.symbol}"
    old = c.db.one("SELECT venue, currency FROM instruments WHERE id=?", (iid,))
    if old and (old["venue"], old["currency"]) != (p.venue, p.currency):
        raise AppError("Este código já existe com outra venue ou moeda. Use um código diferente.")
    store.save_instrument(c.db, Instrument(iid, "csv", p.symbol, p.venue, "CSV", p.asset_class, p.currency, "INFORMADO"))
    n = store.save_candles(c.db, iid, p.interval, store.parse_csv(p.csv, p.interval), f"CSV: {p.source}", now_ms(),
                           p.adjustment)
    return {"instrument": iid, "candles": n}


def _save_sim(c: Ctx, kind: str, p: Payload, result: dict[str, Any], a: Actor) -> dict[str, Any]:
    sid = "sim_" + secrets.token_hex(8)
    c.db.run("INSERT INTO simulations VALUES (?,?,?,?,?,?)",
             (sid, kind, canonical(p.model_dump()), canonical(result), a.username, now_ms()))
    return {"simulation_id": sid}


def _instrument(c: Ctx, iid: str) -> dict[str, Any]:
    row = c.db.one("SELECT * FROM instruments WHERE id=?", (iid,))
    if not row:
        raise AppError("Instrumento sem dados coletados ainda.", 404)
    return row


def _backtest(c: Ctx, p: Backtest, a: Actor, why: str) -> dict[str, Any]:
    inst = _instrument(c, p.instrument)
    perp = inst["market_type"] == "PERPETUAL"
    fund = [(r["event_time"], r["value"]) for r in c.db.all(
        "SELECT event_time,value FROM observations WHERE series_id=? ORDER BY event_time", (f"{p.instrument}:funding",))]
    prm = c.settings.get("params")
    res = simulate.backtest(store.bars(c.db, p.instrument, p.interval, 5000), p.strategy, p.interval, prm["fee_bps"],
                            prm["slippage_bps"], perp, fund if perp else None)
    return _save_sim(c, "backtest", p, {"instrument": p.instrument, **res}, a)


def _scenario(c: Ctx, p: Scenario, a: Actor, why: str) -> dict[str, Any]:
    _instrument(c, p.instrument)
    res = simulate.scenario(store.bars(c.db, p.instrument, p.interval, 3000), p.horizon, p.paths, p.block, 7)
    return _save_sim(c, "scenario", p, {"instrument": p.instrument, "interval": p.interval, **res}, a)


def _train(c: Ctx, p: Empty, a: Actor, why: str) -> dict[str, Any]:
    prm = c.settings.get("params")
    ids = [i for i in c.settings.get("watchlist") if c.db.scalar("SELECT 1 FROM instruments WHERE id=?", (i,))]
    return mdl.train(c.db, ids, "4h", int(prm["horizon_bars"]), (prm["fee_bps"] + prm["slippage_bps"]) / 10_000, a.username)


def _matrix_after(c: Ctx, p: Matrix) -> dict[str, Any]:
    if p.action not in RISK_DEFAULT:
        raise AppError("Ação desconhecida.")
    if p.risk < RISK_FLOOR[p.action]:
        raise AppError(f"O risco mínimo desta ação é {RISK_FLOOR[p.action]}. A configuração só pode aumentá-lo.")
    return {p.action: p.risk}


def _matrix_exec(c: Ctx, p: Matrix, a: Actor, why: str) -> dict[str, Any]:
    c.settings.set("risk_matrix", {**c.settings.get("risk_matrix"), p.action: p.risk}, a.username, why)
    return {p.action: p.risk}


def _setting_exec(key: str, value: Callable[[Any], Any]) -> Callable[[Ctx, Any, Actor, str], dict[str, Any]]:
    def run(c: Ctx, p: Any, a: Actor, why: str) -> dict[str, Any]:
        c.settings.set(key, value(p), a.username, why)
        return {key: value(p)}
    return run


def _active_version(c: Ctx, p: Any) -> dict[str, Any]:
    return {"active_model": c.db.scalar("SELECT version FROM models WHERE status='active'") or mdl.BASELINE}


def _promote_after(c: Ctx, p: ModelRef) -> dict[str, Any]:
    m = c.db.one("SELECT * FROM models WHERE version=?", (p.version,))
    if not m or m["status"] == "active":
        raise AppError("Escolha um modelo existente que não esteja ativo.")
    if not m["gate_passed"]:
        raise AppError("Este modelo não superou a taxa-base fora da amostra e não pode ser promovido.")
    met = json.loads(m["metrics_json"])
    return {"active_model": p.version, "holdout_brier": met["holdout"]["model"]["brier"],
            "baseline_brier": met["holdout"]["baseline"]["brier"], "rollback": "ação rollback_model volta à taxa-base"}


def _promote(c: Ctx, p: ModelRef, a: Actor, why: str) -> dict[str, Any]:
    c.db.run("UPDATE models SET status='retired' WHERE status='active'")
    c.db.run("UPDATE models SET status='active', promoted_by=?, promoted_at=? WHERE version=?", (a.username, now_ms(), p.version))
    return {"active_model": p.version}


def _rollback(c: Ctx, p: Empty, a: Actor, why: str) -> dict[str, Any]:
    c.db.run("UPDATE models SET status='retired' WHERE status='active'")
    return {"active_model": mdl.BASELINE}


def _user_state(c: Ctx, p: UpsertUser) -> dict[str, Any]:
    u = c.db.one("SELECT username,role,telegram_id,active FROM users WHERE username=?", (p.username,))
    return {**u, "active": bool(u["active"])} if u else {"username": p.username, "exists": False}


def _user_after(c: Ctx, p: UpsertUser) -> dict[str, Any]:
    if p.telegram_id and p.telegram_id not in c.config.allowed_telegram_user_ids:
        raise AppError("Este ID do Telegram não está em ALLOWED_TELEGRAM_USER_IDS. Inclua-o no painel do servidor primeiro.")
    if p.telegram_id and c.db.scalar("SELECT 1 FROM users WHERE telegram_id=? AND username<>?", (p.telegram_id, p.username)):
        raise AppError("Este ID do Telegram já pertence a outra pessoa.")
    others = c.db.scalar("SELECT COUNT(*) FROM users WHERE role='owner' AND active=1 AND username<>?", (p.username,))
    if not others and (p.role != "owner" or not p.active) and _user_state(c, p).get("role") == "owner":
        raise AppError("O sistema precisa de ao menos um owner ativo.")
    return p.model_dump()


def _user_exec(c: Ctx, p: UpsertUser, a: Actor, why: str) -> dict[str, Any]:
    c.db.run("INSERT INTO users(username,role,telegram_id,active,created_at) VALUES (?,?,?,?,?) ON CONFLICT(username) DO "
             "UPDATE SET role=excluded.role, telegram_id=excluded.telegram_id, active=excluded.active",
             (p.username, p.role, p.telegram_id, int(p.active), now_ms()))
    uid = c.db.scalar("SELECT id FROM users WHERE username=?", (p.username,))
    c.db.run("DELETE FROM sessions WHERE user_id=?", (uid,))
    if not p.active:  # desativar também apaga credenciais e vínculo pessoal
        c.db.run("UPDATE users SET password_hash=NULL, telegram_id=NULL WHERE id=?", (uid,))
        c.db.run("UPDATE invites SET used_at=? WHERE user_id=? AND used_at IS NULL", (now_ms(), uid))
    return {"user_id": uid}


def _mfa_state(c: Ctx, p: ResetMfa) -> dict[str, Any]:
    u = c.db.one("SELECT role, mfa_secret IS NOT NULL m FROM users WHERE username=? AND active=1", (p.username,))
    if not u:
        raise AppError("Usuário não encontrado.", 404)
    return {"username": p.username, "role": u["role"], "mfa": bool(u["m"])}


def _mfa_exec(c: Ctx, p: ResetMfa, a: Actor, why: str) -> dict[str, Any]:
    c.db.run("UPDATE users SET mfa_secret=NULL, mfa_pending=NULL WHERE username=?", (p.username,))
    c.db.run("DELETE FROM sessions WHERE user_id=(SELECT id FROM users WHERE username=?)", (p.username,))
    return {"username": p.username}


def _nothing(c: Ctx, p: Any) -> dict[str, Any]:
    return {}


def _echo(c: Ctx, p: Payload) -> dict[str, Any]:
    return p.model_dump()


ACTIONS: dict[str, Action] = {a.name: a for a in (
    Action("run_backtest", "Rodar backtest", "Cria uma simulação hipotética. Nada é enviado a corretoras.", "operator",
           Backtest, _nothing, _echo, _backtest, simulation=True, slow=True),
    Action("run_scenario", "Rodar cenário", "Cria uma simulação hipotética. Nada é enviado a corretoras.", "operator",
           Scenario, _nothing, _echo, _scenario, simulation=True, slow=True),
    Action("set_param", "Alterar parâmetro de análise", "Muda as próximas análises e coletas; registros antigos ficam iguais.",
           "operator", SetParam, lambda c, p: {p.name: c.settings.get("params")[p.name]}, _params_after, _params_exec),
    Action("set_watchlist", "Alterar lista monitorada", "Muda quais instrumentos e intervalos são coletados.", "operator",
           SetWatchlist, lambda c, p: {"instruments": c.settings.get("watchlist"), "intervals": c.settings.get("intervals")},
           _echo, _watch_exec),
    Action("import_series", "Importar série CSV", "Adiciona velas informadas por você, marcadas com a fonte declarada.",
           "operator", ImportSeries, lambda c, p: {"candles_now": c.db.scalar(
               "SELECT COUNT(*) FROM candles WHERE instrument_id=? AND interval=?", (f"csv:{p.symbol}", p.interval))},
           _import_after, _import_exec),
    Action("train_model", "Treinar modelo candidato", "Treina em lote. O candidato não entra em uso sem promoção.", "operator",
           Empty, _nothing, _nothing, _train, simulation=True, slow=True),
    Action("resume", "Retomar monitoramento", "Coleta, casos e simulações voltam a rodar.", "admin", Empty,
           lambda c, p: {"paused": c.settings.get("paused")}, lambda c, p: {"paused": False},
           _setting_exec("paused", lambda p: False), always=True, paused_ok=True),
    Action("set_operating_level", "Alterar nível de operação", "Define o maior risco permitido no sistema.", "admin", Level,
           lambda c, p: {"operating_level": c.settings.get("operating_level")}, lambda c, p: {"operating_level": p.level},
           _setting_exec("operating_level", lambda p: p.level), always=True, paused_ok=True),
    Action("set_risk_matrix", "Alterar matriz de risco", "Muda a aprovação exigida para uma ação.", "admin", Matrix,
           lambda c, p: {p.action: c.settings.get("risk_matrix").get(p.action)}, _matrix_after, _matrix_exec),
    Action("promote_model", "Promover modelo", "O modelo passa a gerar as próximas previsões.", "admin", ModelRef,
           _active_version, _promote_after, _promote),
    Action("rollback_model", "Reverter para a taxa-base", "O modelo ativo é aposentado imediatamente.", "admin", Empty,
           _active_version, lambda c, p: {"active_model": mdl.BASELINE}, _rollback, paused_ok=True),
    Action("upsert_user", "Criar ou alterar usuário", "Muda quem acessa o sistema e com qual papel.", "admin", UpsertUser,
           _user_state, _user_after, _user_exec, always=True, paused_ok=True),
    Action("reset_mfa", "Remover a verificação em duas etapas", "A pessoa perde as sessões e terá de configurar um novo aplicativo.",
           "admin", ResetMfa, _mfa_state, lambda c, p: {"username": p.username, "mfa": False}, _mfa_exec, always=True, paused_ok=True),
)}
assert set(ACTIONS) == set(RISK_DEFAULT)  # noqa: S101  # nosec B101


def parse(name: str, payload: Any) -> tuple[Action, Any]:
    act = ACTIONS.get(name)
    if not act:
        raise AppError("Ação desconhecida.", 404)
    try:
        return act, act.schema.model_validate(payload)
    except ValidationError as exc:
        err = exc.errors(include_url=False, include_input=False, include_context=False)[0]
        where = ".".join(str(x) for x in err["loc"]) or "dados"
        raise AppError(f"Valor inválido em {where}: {err['msg']}") from None


def authorise(c: Ctx, actor: Actor, act: Action, p: Any) -> None:
    if not actor.at_least(act.role):
        raise Forbidden(f"Esta ação exige o papel {act.role}.")
    if isinstance(p, UpsertUser) and actor.role != "owner":
        target = _user_state(c, p).get("role", "viewer")
        if ROLES[p.role] >= ROLES["admin"] or ROLES[target] >= ROLES["admin"]:
            raise Forbidden("Só o owner altera administradores e owners.")
    if isinstance(p, ResetMfa) and actor.role != "owner" and ROLES[_mfa_state(c, p)["role"]] >= ROLES["admin"]:
        raise Forbidden("Só o owner remove a verificação de administradores.")


def risk_of(c: Ctx, act: Action) -> int:
    risk = max(int(c.settings.get("risk_matrix")[act.name]), RISK_FLOOR[act.name])
    if act.name in ("run_backtest", "run_scenario"):
        today = c.db.scalar("SELECT COUNT(*) FROM simulations WHERE created_at>?", (now_ms() - 86_400_000,))
        if today >= c.settings.param("auto_sim_daily_limit"):
            risk = max(risk, 3)
    return risk


def check_open(c: Ctx, act: Action, risk: int) -> None:
    if c.settings.get("paused") and not act.paused_ok:
        raise AppError("O sistema está pausado. Só retomada, usuários, nível e reversão de modelo estão disponíveis.", 409)
    level = c.settings.get("operating_level")
    if risk > level and not act.always:
        raise AppError(f"O nível de operação atual é {level}; esta ação tem risco {risk}.", 409)


def pause(c: Ctx, actor: Actor, channel: str, reason: str) -> None:
    """Pausa de emergência: imediata, para operator ou superior. Não apaga dados nem desliga controles."""
    if not actor.at_least("operator"):
        raise Forbidden("Pausar exige o papel operator.")
    with c.db.tx():
        c.settings.set("paused", True, actor.username, reason)
        audit(c.db, actor, channel, "system.paused", {"reason": reason})
