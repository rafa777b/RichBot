import { h, when, day, num, pct, ago, show, kind, table, toast, candleChart, equityChart, fanChart } from "./ui.js";

const main = document.getElementById("main"), top = document.getElementById("top"), dlg = document.getElementById("dialog");
const RANK = { viewer: 0, operator: 1, admin: 2, owner: 3 };
const STATUS = { pending: "pendente", executing: "executando", executed: "executado", failed: "falhou", rejected: "rejeitado", expired: "expirado", invalidated: "cancelado: o estado mudou", matured: "com resultado", invalid: "inválido", candidate: "candidato", active: "ativo", retired: "aposentado" };
let polling = false;
let me = null, view = "agora", picked = null, interval = "4h", seq = 0;
const can = (r) => me && RANK[me.role] >= RANK[r];

async function api(path, body) {
  const opt = body === undefined ? (polling ? { headers: { "x-poll": "1" } } : {}) : { method: "POST", headers: { "content-type": "application/json", "x-csrf-token": me?.csrf || "" }, body: JSON.stringify(body) };
  let r;
  try { r = await fetch(path, { credentials: "same-origin", ...opt }); } catch { throw new Error("Sem conexão com o servidor. Verifique a internet e tente de novo."); }
  const j = await r.json().catch(() => ({}));
  if (r.status === 401 && me && body === undefined) { me = null; start(); }
  if (!r.ok) throw Object.assign(new Error(j.error || `O servidor respondeu ${r.status}.`), { mfa: j.mfa });
  return j;
}
const guard = (fn) => async (ev) => {
  ev?.preventDefault?.();
  const b = ev?.submitter || ev?.currentTarget;
  if (b) b.disabled = true;
  try { await fn(ev); } catch (e) { toast(e.message); } finally { if (b) b.disabled = false; }
};
const field = (label, name, p = {}) => h("label", {}, label, h(p.rows ? "textarea" : "input", { name, required: p.optional ? null : true, ...p, optional: null }));
const select = (label, name, opts, value) => h("label", {}, label, h("select", { name, value }, opts.map((o) => { const [v, t] = Array.isArray(o) ? o : [o, o]; return h("option", { value: v, selected: v === value }, t); })));
const data = (f) => Object.fromEntries([...new FormData(f)].map(([k, v]) => [k, typeof v === "string" ? v.trim() : v]));
const codeField = () => field("Código do aplicativo autenticador", "code", { inputmode: "numeric", autocomplete: "one-time-code", maxlength: 6 });
const passField = (label, name, mode) => field(label, name, { type: "password", autocomplete: mode, maxlength: 256 });
function open(title, ...kids) {
  dlg.replaceChildren(h("h2", { id: "dialog-title" }, title), ...kids.flat().filter(Boolean));
  if (!dlg.open) dlg.showModal();
}
const cancel = (t = "Cancelar") => h("button", { type: "button", onclick: () => dlg.close() }, t);

// --- pedidos e aprovações ---
async function request(action, payload, reason) {
  const r = await api("/api/actions", { action, payload, reason });
  if (r.status === "pending") return approvalDialog(r.approval.id);
  toast("Feito.");
  await render();
}
function ask(title, action, build, text) {
  open(title, text && h("p", {}, text), h("form", { onsubmit: guard(async (e) => { const d = data(e.target); await request(action, build(d), d.reason); }) },
    field("Motivo (fica na auditoria)", "reason", { minlength: 3, maxlength: 300 }), h("div", { class: "row" }, h("button", { class: "main" }, "Continuar"), cancel())));
}
const side = (t, d) => h("div", {}, h("h3", {}, t), Object.keys(d).length ? h("dl", {}, Object.entries(d).map(([k, v]) => [h("dt", {}, k), h("dd", {}, /_(open|at)$/.test(k) && typeof v === "number" ? when(v) : show(v))])) : h("p", {}, "Sem estado anterior."));
async function approvalDialog(id) {
  const { nonce, approval: a } = await api(`/api/approvals/${id}/challenge`, {});
  open(a.title,
    h("p", {}, `Risco ${a.risk}. Pedido por ${a.requester}: ${a.reason}`), h("div", { class: "diff" }, side("Antes", a.before), side("Depois", a.after)),
    h("p", {}, a.impact), h("p", { class: "src" }, `Expira em ${when(a.expires_at)}. Votos: ${a.votes.length} de ${a.required_votes}. Isto não autoriza nenhuma transação financeira.`),
    h("form", { onsubmit: guard(async (e) => {
      const f = new FormData(e.target), pass = f.get("password"), code = f.get("code");
      let r;
      try { r = await api(`/api/approvals/${id}/approve`, { nonce, ...(pass ? { password: pass } : {}), ...(code ? { code } : {}) }); } catch (err) { dlg.close(); throw err; }
      dlg.close();
      toast({ executed: "Aprovado e executado.", waiting: "Voto registrado. Falta a aprovação de outra pessoa.", invalidated: "O estado mudou desde o pedido, que foi cancelado. Faça um novo." }[r.status]);
      await render();
    }) }, a.risk === 4 && [field("Sua senha, para confirmar", "password", { type: "password", autocomplete: "current-password" }), me.mfa && codeField()],
      h("div", { class: "row" }, h("button", { class: "main" }, "Aprovar"), h("button", { type: "button", onclick: guard(async () => { await api(`/api/approvals/${id}/reject`, {}); dlg.close(); toast("Pedido rejeitado."); await render(); }) }, "Rejeitar"), cancel("Decidir depois"))));
}

// --- telas ---
const cls = (s) => ({ atual: "good", conectado: "good", atrasado: "warn", indisponível: "bad" }[s] || "");
const V = {};
V.agora = async () => {
  const o = await api("/api/overview");
  const q = o.watch.flatMap((w) => w.quality.filter((x) => x.last_close).map((x) => x.age_ms)), fresh = q.length ? Math.min(...q) : null;
  const stale = o.watch.filter((w) => w.quality.some((x) => x.status === "atrasado")).length;
  const line = o.paused ? "Tudo pausado. Nenhum dado novo está entrando." : fresh === null ? "Nenhum dado chegou ainda. Confira as fontes abaixo." :
    `${o.watch.length} ${o.watch.length === 1 ? "instrumento monitorado" : "instrumentos monitorados"}; ${stale ? `${stale} com dados atrasados` : `última vela fechada há ${ago(fresh)}`}. ${o.pending_approvals ? `${o.pending_approvals} ${o.pending_approvals === 1 ? "pedido espera" : "pedidos esperam"} resposta.` : "Nada espera aprovação."}`;
  return [h("h1", { class: "now" }, line),
    !o.persistent_storage && h("div", { class: "note" }, h("p", {}, "Sem armazenamento durável configurado. A memória de casos e modelos se perde no próximo deploy: não conte com aprendizado entre sessões.")),
    me.mfa_needed && h("div", { class: "note crit" }, h("p", {}, "Sua conta de administração só pode alterar algo depois de ativar a verificação em duas etapas. "), h("button", { onclick: mfaDialog }, "Ativar agora")),
    o.telegram_problem && h("div", { class: "note" }, h("p", {}, `Bot do Telegram desabilitado por configuração incompleta: ${o.telegram_problem}.`)),
    o.alerts.map((a) => h("div", { class: "note" + (a.severity === "critical" ? " crit" : "") }, h("p", {}, `${{ critical: "Crítico", warning: "Atenção", info: "Aviso" }[a.severity]}: ${a.message}`), h("p", { class: "src" }, `Desde ${when(a.first_at)}, ${a.count} ${a.count === 1 ? "ocorrência" : "ocorrências"}`))),
    h("section", {}, h("h2", {}, "Instrumentos e frescor dos dados"), h("p", { class: "src" }, `Horários em ${o.timezone}`), table(["Instrumento", "Moeda", "Intervalo", "Situação", "Última vela fechada", "Idade", "#Velas", "#Lacunas", "Fonte"],
      o.watch.flatMap((w) => w.quality.map((x, i) => [i ? "" : w.instrument ? `${w.instrument.provider_symbol}, ${w.instrument.venue}` : w.id, i ? "" : w.instrument?.currency || "", x.interval, h("span", { class: cls(x.status) }, x.status), when(x.last_close), ago(x.age_ms), num(x.bars), num(x.gaps), x.source || "não disponível"])))),
    h("div", { class: "cols" },
      h("section", {}, h("h2", {}, "Fontes"), table(["Fonte", "Situação", "Última resposta", "Último erro"], o.connectors.map((c) => [c.name, h("span", { class: cls(c.status) }, c.status), when(c.last_ok), c.last_error && c.status !== "conectado" ? c.last_error : "nenhum"]))),
      h("section", {}, h("h2", {}, "Modelo e memória"), h("dl", {}, h("dt", {}, "Modelo em uso"), h("dd", {}, o.model.version), h("dt", {}, "Casos registrados"), h("dd", {}, num(o.memory.cases)), h("dt", {}, "Aguardando resultado"), h("dd", {}, num(o.memory.pending)), h("dt", {}, "Com resultado"), h("dd", {}, num(o.memory.matured)))),
      h("section", {}, h("h2", {}, `Nível de operação ${o.operating_level}`), h("p", {}, "Ações até este risco são aceitas. Risco 3 e 4 sempre pedem aprovação."), h("ul", {}, ["1: leitura, painéis e alertas", "2: simulações hipotéticas", "3: parâmetros, fontes e treino", "4: modelo, usuários e retomada"].filter((_, i) => i < o.operating_level).map((t) => h("li", {}, t))), h("p", { class: "src" }, "Nenhum nível permite enviar ordens. O sistema não tem essa função.")),
      h("section", {}, h("h2", {}, "Aplicação"), h("dl", {}, h("dt", {}, "Versão"), h("dd", {}, `${o.version}, commit ${o.commit}`), h("dt", {}, "Ambiente"), h("dd", {}, o.environment), h("dt", {}, "Último ciclo"), h("dd", {}, when(o.last_cycle)), h("dt", {}, "Coleta"), h("dd", {}, o.ingest_enabled ? "ligada" : "desligada no servidor"), h("dt", {}, "Telegram"), h("dd", {}, o.telegram_enabled ? "configurado" : "desabilitado"))))];
};
const pickers = (ids, ivs) => h("div", { class: "row" }, h("label", {}, "Instrumento", h("select", { onchange: guard(async (e) => { picked = e.target.value; await render(); }) }, ids.map((i) => h("option", { value: i, selected: i === picked }, i)))), h("label", {}, "Intervalo", h("select", { onchange: guard(async (e) => { interval = e.target.value; await render(); }) }, ivs.map((i) => h("option", { value: i, selected: i === interval }, i)))));
V.mercado = async () => {
  const st = await api("/api/settings");
  if (!st.watchlist.includes(picked)) picked = st.watchlist[0];
  if (!st.intervals.includes(interval)) interval = st.intervals.includes("4h") ? "4h" : st.intervals[0];
  const [c, a, macro] = await Promise.all([api(`/api/candles?instrument=${encodeURIComponent(picked)}&interval=${interval}`), api(`/api/analysis?instrument=${encodeURIComponent(picked)}`).catch((e) => ({ error: e.message })), api("/api/macro")]);
  const out = [h("h1", { class: "now" }, "Mercado"), pickers(st.watchlist, st.intervals), h("section", {}, h("h2", {}, `${picked}, ${interval}`), c.candles.length ? [kind("real"), candleChart(c.candles, `Velas de ${picked} em ${interval}`), h("p", { class: "src" }, "Vela vazada: alta. Vela cheia: baixa. Vela clara: ainda aberta."), h("p", { class: "src" }, `Fonte ${c.quality.source}, preço ${c.quality.adjustment}, em ${c.instrument.currency}. Última vela fechada ${when(c.quality.last_close)}; ${c.quality.status}; ${c.quality.gaps} lacunas. Preço de referência, não executável.`), h("details", {}, h("summary", {}, "Ver em tabela"), table(["Abertura da vela", "#Abertura", "#Máxima", "#Mínima", "#Fechamento", "#Volume"], c.candles.slice(-30).reverse().map((r) => [when(r.open_time) + (r.closed ? "" : " (aberta)"), num(r.open), num(r.high), num(r.low), num(r.close), num(r.volume)])))] : h("p", {}, "Sem velas para este instrumento. A coleta pode não ter rodado ou a fonte está indisponível: veja a tela Agora."))];
  if (a.error) out.push(h("section", {}, h("h2", {}, "Análise"), h("p", {}, a.error)));
  else out.push(h("section", {}, h("h2", {}, "Análise hipotética"), kind("est"), h("p", { class: "big" }, a.decision), h("p", {}, a.score_pct === null ? "Score não calculado." : `Score ${pct(a.score_pct, 1)}, viés ${a.view}, confiança ${a.confidence}. Decisão em ${a.decision_timeframe}.`),
    a.vetoes.length > 0 && [h("h3", {}, "O que veta"), h("ul", {}, a.vetoes.map((v) => h("li", {}, v)))], a.missing.length > 0 && [h("h3", {}, "Dados faltantes"), h("ul", {}, a.missing.map((v) => h("li", {}, v)))],
    a.plan && [h("h3", {}, "Plano hipotético, não enviado"), h("dl", {}, h("dt", {}, "Referência"), h("dd", {}, num(a.plan.reference_price)), h("dt", {}, "Invalidação"), h("dd", {}, a.plan.invalidation), h("dt", {}, "Alvos"), h("dd", {}, a.plan.targets.map((t) => `${num(t.price)} (retorno/risco líquido ${num(t.rr_net, 2)})`).join("; ") || "sem zona à frente"), a.plan.sizing && [h("dt", {}, "Tamanho ilustrativo"), h("dd", {}, `${num(a.plan.sizing.quantity)} unidades; perda modelada ${num(a.plan.sizing.modelled_loss, 2)}`)])],
    a.plugs.length > 0 && h("details", { open: true }, h("summary", {}, "Indicadores e pontos"), table(["Indicador", "Prazo", "Valor", "Leitura", "#Pontos", "Regra"], a.plugs.map((p) => [p.plug, p.timeframe, show(p.value), p.state, (p.points > 0 ? "+" : "") + num(p.points), p.rule])), h("p", { class: "src" }, "Não disponíveis: " + show(a.unavailable))),
    a.conflicts && h("p", {}, `Conflito: ${a.conflicts.buy.join(", ")} apontam alta; ${a.conflicts.sell.join(", ")} apontam baixa.`),
    a.zones.length > 0 && h("details", {}, h("summary", {}, "Zonas históricas"), table(["#Nível", "Tipo", "#Toques", "Último toque", "#Reação média", "#Distância"], a.zones.map((z) => [num(z.level), z.type, num(z.touches), when(z.last_touch), pct(z.mean_reaction_pct), pct(z.distance_pct)]))),
    a.regimes?.[a.decision_timeframe]?.length > 0 && h("details", {}, h("summary", {}, "Regimes"), table(["Regime", "Início", "Fim", "#Variação", "#Velas", "#Queda máxima"], a.regimes[a.decision_timeframe].map((r) => [r.regime, day(r.start), day(r.end), pct(r.change_pct), num(r.bars), pct(r.max_drawdown_pct)]))), h("p", { class: "src" }, a.disclaimer)));
  out.push(h("section", {}, h("h2", {}, "Brasil: juros, câmbio e inflação"), kind("real"), table(["Série", "#Valor", "Unidade", "Data", "Fonte"], macro.map((m) => [m.name, num(m.latest?.value), m.unit, day(m.latest && m.latest.event_time + 43200000), "Banco Central, SGS " + m.code]))));
  return out;
};
V.simulacoes = async () => {
  const [st, sims, pp] = await Promise.all([api("/api/settings"), api("/api/simulations"), api("/api/paper")]);
  const form = (title, action, extra, build) => h("section", {}, h("h2", {}, title), h("form", { onsubmit: guard(async (e) => { const d = data(e.target); await request(action, build(d), "pedido pelo painel"); }) }, h("div", { class: "grid2" }, select("Instrumento", "instrument", st.watchlist, st.watchlist[0]), extra), h("div", {}, h("button", { class: "main" }, title))));
  return [h("h1", { class: "now" }, "Simulações"), h("p", {}, "Tudo aqui é hipotético e desconectado de corretoras. Desempenho passado não garante o futuro."),
    can("operator") && h("div", { class: "cols" }, form("Rodar backtest", "run_backtest", [select("Estratégia", "strategy", [["ema_cross", "Cruzamento de médias"], ["rsi_reversion", "Reversão por RSI"]]), select("Intervalo", "interval", ["1h", "4h", "1d"], "4h")], (d) => ({ instrument: d.instrument, strategy: d.strategy, interval: d.interval })), form("Rodar cenário", "run_scenario", [select("Intervalo", "interval", ["1h", "4h", "1d"], "1d"), field("Velas à frente", "horizon", { type: "number", min: 2, max: 250, value: 30 })], (d) => ({ instrument: d.instrument, interval: d.interval, horizon: Number(d.horizon) }))),
    h("section", {}, h("h2", {}, "Paper trading contínuo"), kind("sim"), h("p", {}, pp.enabled ? "Ligado. A cada vela de 4h, um plano hipotético sem veto abre uma posição fictícia." : "Desligado. Para ligar, mude o parâmetro “Paper trading contínuo” para 1 em Ajustes."),
      h("p", {}, pp.closed ? `${pp.closed} encerradas, ${pp.wins} positivas. Soma: ${num(pp.total_r, 2)} R; média: ${num(pp.mean_r, 2)} R; maior queda: ${num(pp.max_drawdown_r, 2)} R.` : "Nenhuma posição fictícia encerrada ainda."), h("p", { class: "src" }, "1 R é a distância da entrada ao stop inicial. Custos e funding incluídos. Se stop e alvo cabem na mesma vela, conta o stop."),
      pp.trades.length > 0 && table(["Sinal", "Instrumento", "Lado", "Situação", "#Entrada", "#Stop", "#Resultado (R)", "Eventos"], pp.trades.map((t) => [when(t.signal_open), t.instrument_id, t.side, { pending: "aguardando abertura", open: "aberta", closed: "encerrada", cancelled: "cancelada" }[t.status], num(t.entry), num(t.stop), num(t.result_r, 2), t.events.map((e) => e.kind).join(", ") || "nenhum"]))),
    sims.length ? sims.map((x) => { const r = x.result, m = r.metrics, b = r.benchmark; return h("section", {}, h("h2", {}, x.kind === "backtest" ? `Backtest, ${r.instrument}, ${r.interval}` : `Cenário, ${r.instrument}, ${r.horizon} velas de ${r.interval}`), kind("sim"), h("p", { class: "src" }, `Por ${x.created_by} em ${when(x.created_at)}`),
      x.kind === "backtest" ? [equityChart(r.curve, "Capital hipotético, início em 100"), h("p", { class: "src" }, `Início em 100. Fora da amostra, de ${day(r.out_of_sample[0])} a ${day(r.out_of_sample[1])}.`), table(["Medida", "#Estratégia", "#Comprar e manter"], [["Retorno líquido", pct(m.return_pct), pct(b.return_pct)], ["Queda máxima", pct(m.max_drawdown_pct), pct(b.max_drawdown_pct)], ["Sharpe anualizado", num(m.sharpe_annualised, 2), num(b.sharpe_annualised, 2)], ["Média dos 5% piores retornos", pct(m.tail_mean_5pct), pct(b.tail_mean_5pct)], ["Operações", num(m.trades), num(b.trades)], ["Taxa de acerto", pct(m.win_rate_pct, 1), ""], ["Fator de lucro", num(m.profit_factor, 2), ""], ["Expectativa por operação", pct(m.expectancy_pct), ""]])] : [fanChart(r, "Faixas de preço simuladas"), h("p", {}, `Em 90% dos caminhos, o resultado final fica entre ${pct(r.final_quantiles_pct[0])} e ${pct(r.final_quantiles_pct[4])}. Média dos 5% piores: ${pct(r.tail_loss_5pct)}.`)],
      h("details", {}, h("summary", {}, "Premissas e limites"), h("p", {}, show(r.assumptions || { método: r.method, caminhos: r.paths, bloco: r.block, semente: r.seed, amostra: r.sample_bars })), h("ul", {}, r.limits.map((l) => h("li", {}, l))))); }) : h("section", {}, h("p", {}, "Nenhuma simulação ainda. Rode um backtest acima para ver o primeiro resultado."))];
};
V.memoria = async () => {
  const [c, ms] = await Promise.all([api("/api/cases"), api("/api/models")]), e = c.evaluation;
  return [h("h1", { class: "now" }, "Memória de casos e modelos"), h("p", {}, "Cada vela de 4h fechada gera um caso imutável com o que se sabia naquele instante. Registrar casos não muda o modelo: treino e promoção são passos separados."),
    h("section", {}, h("h2", {}, "Modelos"), can("operator") && h("div", { class: "row" }, h("button", { onclick: () => ask("Treinar modelo candidato", "train_model", () => ({}), "O treino roda em lote e pode levar alguns minutos. O candidato só entra em uso se for promovido.") }, "Treinar candidato"), can("admin") && ms.some((m) => m.status === "active") && h("button", { onclick: () => ask("Reverter para a taxa-base", "rollback_model", () => ({})) }, "Reverter modelo")),
      ms.length ? table(["Versão", "Situação", "#Brier", "#Brier da taxa-base", "Passou no critério", "Criado", ""], ms.map((m) => [m.version, STATUS[m.status], num(m.metrics.holdout.model.brier, 4), num(m.metrics.holdout.baseline.brier, 4), m.gate_passed ? "sim" : "não", when(m.created_at), can("admin") && m.status !== "active" && m.gate_passed ? h("button", { onclick: () => ask("Promover modelo", "promote_model", () => ({ version: m.version })) }, "Promover") : ""])) : h("p", {}, "Nenhum candidato treinado. As previsões usam a taxa-base histórica.")),
    h("section", {}, h("h2", {}, "Avaliação dos casos"), Object.keys(e.by_model).length ? table(["Modelo", "#Com resultado", "#Abstenções", "#Brier", "#Acerto"], Object.entries(e.by_model).map(([k, v]) => [k, num(v.matured), num(v.abstained), v.brier === undefined ? "amostra pequena" : num(v.brier, 4), v.accuracy === undefined ? "amostra pequena" : pct(v.accuracy * 100, 1)])) : h("p", {}, "Nenhum caso chegou ao fim do horizonte ainda.")),
    h("section", {}, h("h2", {}, "Casos recentes"), c.cases.length ? table(["Corte", "Instrumento", "#Prob. de alta", "Previsão", "Resultado de mercado", ""], c.cases.map((x) => [when(x.cutoff), x.instrument_id, pct(x.prediction.p_up * 100, 1), x.prediction.abstained ? "abstenção: " + x.prediction.abstain_reasons.join(", ") : x.prediction.p_up > 0.5 ? "alta" : "baixa", x.status === "matured" ? pct(x.outcome.realised_return * 100) : STATUS[x.status], h("button", { onclick: guard(() => caseDialog(x.case_id)) }, "Abrir")])) : h("p", {}, "Nenhum caso ainda. O primeiro aparece quando houver 80 velas de 4h."))];
};
async function caseDialog(id) {
  const c = await api("/api/cases/" + id), b = c.body;
  open("Caso de " + when(c.cutoff), h("dl", {}, [["Instrumento", c.instrument_id], ["Modelo", c.model_version], ["Código", c.code_version], ["Objetivo", b.objective], ["Regra do resultado", b.label], ["Previsão", show(b.prediction)], ["Dados", `${b.quality.source}, ${b.quality.status}`], ["Features", show(b.features)], ["Contexto conhecido", b.context.length ? b.context.map((x) => x.title).join("; ") : "nenhum evento registrado"], ["Invalidação", b.invalidation], ["Hash", c.content_hash]].map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
    h("h3", {}, "O que aconteceu depois"), c.events.length ? h("ul", {}, c.events.map((e) => h("li", {}, `${when(e.at)}: ${show(e.body)}`))) : h("p", {}, "Ainda sem resultado."),
    can("operator") && h("form", { onsubmit: guard(async (e) => { await api(`/api/cases/${id}/execution`, { text: data(e.target).text }); toast("Relato registrado."); await caseDialog(id); }) }, field("Relatar o que você fez por conta própria (não inclua dados de conta)", "text", { rows: 2, minlength: 3, maxlength: 1000 }), h("div", { class: "row" }, h("button", { class: "main" }, "Registrar relato"), cancel("Fechar"))), !can("operator") && cancel("Fechar"));
}
V.aprovacoes = async () => {
  const l = await api("/api/approvals"), p = l.filter((a) => a.status === "pending");
  return [h("h1", { class: "now" }, p.length ? "Pedidos esperando resposta" : "Nenhum pedido espera resposta"),
    p.map((a) => h("section", {}, h("h2", {}, a.title), h("p", {}, `Risco ${a.risk}. Pedido por ${a.requester}: ${a.reason}`), h("p", { class: "src" }, `Expira em ${when(a.expires_at)}. Votos: ${a.votes.length} de ${a.required_votes}.`), h("button", { class: "main", onclick: guard(() => approvalDialog(a.id)) }, "Ver e responder"))),
    h("section", {}, h("h2", {}, "Histórico"), l.length > p.length ? table(["Quando", "Ação", "#Risco", "Pedido por", "Situação", "Mudança"], l.filter((a) => a.status !== "pending").map((a) => [when(a.created_at), a.title, num(a.risk), a.requester, STATUS[a.status], show(a.after)])) : h("p", {}, "Nada aprovado ou rejeitado ainda."))];
};
const ms = (v) => { const t = new Date(v).getTime(); if (!t) throw new Error("Informe a data e a hora."); return t; };
V.contexto = async () => {
  const [ev, f] = await Promise.all([api("/api/context"), api("/api/fiis")]), opt = (v) => (v === "" ? null : Number(v)), n = (l, k, o) => field(l, k, { type: "number", step: "any", min: 0, optional: o });
  return [h("h1", { class: "now" }, "Contexto e FIIs"),
    h("section", {}, h("h2", {}, "Eventos registrados"), h("p", { class: "src" }, "Coincidência no tempo não prova que um evento moveu o preço."), ev.length ? table(["Publicado", "Evento", "Região", "Tipo", "Verificação", "Incerteza"], ev.map((e) => [when(e.published_at), h("a", { href: e.url, rel: "noopener noreferrer", target: "_blank" }, `${e.title} (${e.source})`), e.region, { fact: "fato", estimate: "estimativa", scenario: "cenário" }[e.kind], e.verification, e.uncertainty])) : h("p", {}, "Nenhum evento registrado."),
      can("operator") && h("details", {}, h("summary", {}, "Registrar evento"), h("form", { onsubmit: guard(async (e) => { const d = data(e.target); await api("/api/context", { ...d, published_at: ms(d.published_at), consulted_at: Date.now() }); toast("Evento registrado."); await render(); }) }, field("Título, em suas palavras", "title", { minlength: 5, maxlength: 300 }), field("Endereço da fonte (https)", "url", { type: "url", pattern: "https://.*" }), h("div", { class: "grid2" }, field("Fonte", "source"), field("Publicado em (seu horário)", "published_at", { type: "datetime-local" }), field("Região", "region"), select("Tipo", "kind", [["fact", "Fato"], ["estimate", "Estimativa"], ["scenario", "Cenário"]]), select("Verificação", "verification", ["confirmado em fonte primária", "relatado pela imprensa", "contestado", "não verificado"]), field("Canais de transmissão", "channels", { optional: true })), field("O que ainda é incerto", "uncertainty", { minlength: 3 }), h("div", {}, h("button", { class: "main" }, "Registrar evento"))))),
    h("section", {}, h("h2", {}, "FIIs, só para longo prazo"), f.length ? table(["Fundo", "Classificação", "#P/VP", "#DY 12 meses", "#Preço teto", "Valor patrimonial na CVM", "Riscos", "Falta informar", "Dados de"], f.map((x) => [x.result.ticker, x.result.classification, num(x.result.pvp, 2), pct(x.result.dy_12m_pct), num(x.result.buy_ceiling, 2), x.cvm ? `${num(x.cvm.value, 2)} em ${day(x.cvm.event_time + 43200000)}${Math.abs(x.cvm.value / x.data.nav_per_share - 1) > 0.02 ? "; difere do informado em mais de 2%" : ""}` : "não disponível", show(x.result.risks), show(x.result.missing), `${day(x.as_of)}, ${x.source}`])) : h("p", {}, "Nenhum fundo informado. Cotação, rendimentos e vacância entram por você, com fonte e data; o valor patrimonial é conferido na CVM."), f.length > 0 && h("p", { class: "src" }, f[0].result.rule + ". " + f[0].result.disclaimer),
      can("operator") && h("details", {}, h("summary", {}, "Informar dados de um FII"), h("form", { onsubmit: guard(async (e) => { const d = data(e.target); await api("/api/fiis", { ticker: d.ticker.toUpperCase(), as_of: ms(d.as_of), source: d.source, data: { name: d.name, segment: d.segment, price: Number(d.price), nav_per_share: Number(d.nav_per_share), ...Object.fromEntries(["pvp_min", "pvp_median", "pvp_max", "distributions_12m", "months_paid_12m", "vacancy_pct", "delinquency_pct", "top_tenant_pct", "daily_volume_brl"].map((k) => [k, opt(d[k])])), thesis_broken: d.thesis_broken || null } }); toast("Dados registrados."); await render(); }) }, h("div", { class: "grid2" }, field("Código na B3", "ticker", { placeholder: "ABCD11" }), field("Nome", "name"), field("Segmento", "segment"), field("Data dos dados", "as_of", { type: "datetime-local" }), field("Fonte", "source"), n("Cotação (R$)", "price"), n("Valor patrimonial por cota (R$)", "nav_per_share"), n("P/VP mínimo em 3 a 5 anos", "pvp_min", true), n("P/VP mediano", "pvp_median", true), n("P/VP máximo", "pvp_max", true), n("Rendimentos em 12 meses (R$ por cota)", "distributions_12m", true), n("Meses pagos em 12", "months_paid_12m", true), n("Vacância (%)", "vacancy_pct", true), n("Inadimplência (%)", "delinquency_pct", true), n("Maior inquilino ou ativo (%)", "top_tenant_pct", true), n("Volume diário (R$)", "daily_volume_brl", true)), field("Quebra de tese demonstrada, se houver", "thesis_broken", { optional: true }), h("div", {}, h("button", { class: "main" }, "Registrar dados")))))];
};
V.ajustes = async () => {
  const st = await api("/api/settings"), admin = can("admin"), [us, au] = admin ? await Promise.all([api("/api/users"), api("/api/audit")]) : [[], null];
  const go = (action, build) => guard(async (e) => { const d = data(e.target); await request(action, build(d), d.reason); }), why = () => field("Motivo", "reason", { minlength: 3, maxlength: 300 });
  const revoke = (path) => guard(async () => { const r = await api(path, {}); toast(`${r.revoked} ${r.revoked === 1 ? "sessão encerrada" : "sessões encerradas"}.`); });
  return [h("h1", { class: "now" }, "Ajustes"),
    h("section", {}, h("h2", {}, "Minha conta"), h("p", {}, me.mfa ? "Verificação em duas etapas ativa." : "Verificação em duas etapas desligada."), h("div", { class: "row" }, h("button", { onclick: mfaDialog }, me.mfa ? "Trocar aplicativo autenticador" : "Ativar verificação em duas etapas"),
      h("button", { onclick: () => open("Trocar senha", h("form", { onsubmit: guard(async (e) => { const f = new FormData(e.target); await api("/api/password", { current: f.get("current"), new: f.get("new"), ...(f.get("code") ? { code: f.get("code") } : {}) }); dlg.close(); toast("Senha trocada. As outras sessões foram encerradas."); }) }, passField("Senha atual", "current", "current-password"), me.mfa && codeField(), passField("Nova senha, 12 caracteres ou mais", "new", "new-password"), h("div", { class: "row" }, h("button", { class: "main" }, "Trocar senha"), cancel()))) }, "Trocar senha"), h("button", { onclick: revoke("/api/sessions/revoke") }, "Encerrar outras sessões"))),
    can("operator") && h("div", { class: "cols" },
      h("section", {}, h("h2", {}, "Lista monitorada"), h("form", { onsubmit: go("set_watchlist", (d) => ({ instruments: d.instruments.split(/[\s,]+/).filter(Boolean), intervals: d.intervals.split(/[\s,]+/).filter(Boolean) })) }, field("Instrumentos, um por linha", "instruments", { rows: 4, value: st.watchlist.join("\n") }), h("p", { class: "src" }, "Formato: binance_spot:BTCUSDT, binance_usdm:BTCUSDT ou csv:CÓDIGO"), field("Intervalos", "intervals", { value: st.intervals.join(", ") }), why(), h("div", {}, h("button", { class: "main" }, "Alterar lista")))),
      h("section", {}, h("h2", {}, "Parâmetros"), h("form", { onsubmit: go("set_param", (d) => ({ name: d.name, value: Number(d.value) })) }, select("Parâmetro", "name", st.params.map((p) => [p.name, `${p.description}: ${num(p.value)}`])), field("Novo valor", "value", { type: "number", step: "any" }), why(), h("div", {}, h("button", { class: "main" }, "Alterar parâmetro")))),
      h("section", {}, h("h2", {}, "Importar série CSV"), h("p", {}, "Para ações, índices ou qualquer ativo sem conector. Colunas: open_time, open, high, low, close, volume."), h("form", { onsubmit: guard(async (e) => { const fd = new FormData(e.target), file = fd.get("file"); if (file.size > 850000) throw new Error("O arquivo passa de 850 KB. Divida em partes."); const d = data(e.target); delete d.file; const reason = d.reason; delete d.reason; await request("import_series", { ...d, symbol: d.symbol.toUpperCase(), currency: d.currency.toUpperCase(), csv: await file.text() }, reason); }) }, h("div", { class: "grid2" }, field("Código", "symbol"), field("Bolsa ou venue", "venue"), field("Classe de ativo", "asset_class"), field("Moeda", "currency", { placeholder: "BRL" }), select("Intervalo", "interval", ["1d", "1w", "4h", "1h", "15m"]), select("Preços", "adjustment", ["bruto", "ajustado"]), field("Fonte dos dados", "source"), field("Arquivo", "file", { type: "file", accept: ".csv,text/csv" })), why(), h("div", {}, h("button", { class: "main" }, "Importar série"))))),
    h("section", {}, h("h2", {}, "Matriz de risco"), h("p", {}, `Nível de operação atual: ${st.operating_level}.`), table(["Ação", "#Risco", "Papel mínimo"], st.actions.map((a) => [a.title, num(a.risk), a.role])),
      admin && h("div", { class: "cols" }, h("form", { onsubmit: go("set_operating_level", (d) => ({ level: Number(d.level) })) }, h("h3", {}, "Alterar nível de operação"), select("Nível", "level", ["1", "2", "3", "4"], String(st.operating_level)), why(), h("div", {}, h("button", {}, "Alterar nível"))), h("form", { onsubmit: go("set_risk_matrix", (d) => ({ action: d.action, risk: Number(d.risk) })) }, h("h3", {}, "Aumentar o risco de uma ação"), select("Ação", "action", st.actions.map((a) => [a.name, a.title])), select("Risco", "risk", ["3", "4"]), why(), h("div", {}, h("button", {}, "Alterar risco"))))),
    admin && h("section", {}, h("h2", {}, "Usuários"), table(["Usuário", "Papel", "ID do Telegram", "Duas etapas", "Situação", ""], us.map((u) => [u.username, u.role, u.telegram_id || "sem vínculo", u.mfa ? "ativa" : "desligada", u.active ? (u.has_password ? "ativo" : "sem senha") : "desativado", u.active && (me.role === "owner" || RANK[u.role] < RANK[me.role]) ? h("span", {}, h("button", { onclick: guard(async () => { const r = await api(`/api/users/${u.id}/invite`, {}); open("Convite para " + u.username, h("p", {}, "Entregue este link só a essa pessoa. Vale 24 horas e um único uso; ela define a própria senha."), h("input", { readonly: true, value: `${location.origin}/#convite=${r.token}`, onfocus: (e) => e.target.select(), "aria-label": "Link do convite" }), h("div", { class: "row" }, cancel("Fechar"))); }) }, "Gerar convite"), " ", h("button", { onclick: revoke(`/api/users/${u.id}/revoke`) }, "Encerrar sessões"), " ", u.mfa ? h("button", { onclick: () => ask("Remover a verificação em duas etapas de " + u.username, "reset_mfa", () => ({ username: u.username })) }, "Remover duas etapas") : "") : ""])),
      h("form", { onsubmit: go("upsert_user", (d) => ({ username: d.username, role: d.role, telegram_id: d.telegram_id ? Number(d.telegram_id) : null, active: d.active === "sim" })) }, h("h3", {}, "Criar ou alterar usuário"), h("div", { class: "grid2" }, field("Usuário", "username", { pattern: "[A-Za-z0-9._\\-]{3,32}", autocomplete: "off" }), select("Papel", "role", ["viewer", "operator", "admin", "owner"]), field("ID do Telegram, se houver", "telegram_id", { type: "number", optional: true }), select("Ativo", "active", ["sim", "não"])), why(), h("div", {}, h("button", { class: "main" }, "Salvar usuário")))),
    h("section", {}, h("h2", {}, "Histórico de configurações"), st.history.length ? table(["Quando", "Quem", "O quê", "Antes", "Depois", "Motivo"], st.history.map((x) => [when(x.at), x.actor, x.key, ...changed(x), x.reason])) : h("p", {}, "Nada foi alterado desde a instalação.")),
    au && h("section", {}, h("h2", {}, "Auditoria"), h("p", { class: au.chain_ok ? "good" : "bad" }, au.chain_ok ? "Cadeia íntegra: nenhum registro foi alterado." : "A cadeia não confere. Investigue antes de continuar."), table(["Quando", "Quem", "Canal", "Evento", "Detalhe"], au.events.slice(0, 50).map((x) => [when(x.at), x.actor, x.channel, x.event, show(x.detail)])))];
};
// Mostra só as chaves que mudaram.
function changed(x) {
  const a = JSON.parse(x.old_json), b = JSON.parse(x.new_json);
  if (typeof a !== "object" || Array.isArray(a)) return [show(a), show(b)];
  const keys = Object.keys(b).filter((k) => JSON.stringify(a[k]) !== JSON.stringify(b[k])), pick = (o) => show(Object.fromEntries(keys.map((k) => [k, o[k]])));
  return [pick(a), pick(b)];
}
function mfaDialog() {
  open("Verificação em duas etapas", h("p", {}, "Você vai precisar de um aplicativo autenticador no celular."), h("form", { onsubmit: guard(async (e) => {
    const f = new FormData(e.target), r = await api("/api/mfa/start", { password: f.get("password"), ...(f.get("code") ? { code: f.get("code") } : {}) });
    open("Cadastre a chave no aplicativo", h("p", {}, "No aplicativo, escolha inserir chave manualmente. Conta: RichBot. Tipo: baseada em tempo."), h("p", { class: "big" }, r.secret.match(/.{4}/g).join(" ")), h("p", {}, h("a", { href: r.uri }, "Abrir direto no aplicativo, se estiver no celular")), h("p", { class: "src" }, "Guarde a chave em lugar seguro. Ela não será mostrada de novo."),
      h("form", { onsubmit: guard(async (e2) => { await api("/api/mfa/confirm", { code: new FormData(e2.target).get("code") }); dlg.close(); toast("Verificação em duas etapas ativada."); await start(); }) }, codeField(), h("div", { class: "row" }, h("button", { class: "main" }, "Ativar"), cancel())));
  }) }, passField("Sua senha", "password", "current-password"), me.mfa && codeField(), h("div", { class: "row" }, h("button", { class: "main" }, "Continuar"), cancel())));
}
const TABS = [["agora", "Agora"], ["mercado", "Mercado"], ["simulacoes", "Simulações"], ["memoria", "Memória"], ["aprovacoes", "Aprovações"], ["contexto", "Contexto e FIIs"], ["ajustes", "Ajustes"]];
async function header() {
  const o = await api("/api/overview");
  top.replaceChildren(h("div", { class: "bar" }, h("span", { class: "brand" }, "RichBot"), h("span", { class: "src who" }, `${me.username}, ${me.role}`),
    o.paused ? can("admin") && h("button", { class: "main", onclick: () => ask("Retomar monitoramento", "resume", () => ({})) }, "Retomar") : can("operator") && h("button", { class: "stop", onclick: () => open("Pausar tudo", h("p", {}, "A coleta e as simulações param agora. Nenhum dado é apagado."), h("form", { onsubmit: guard(async (e) => { await api("/api/pause", { reason: data(e.target).reason }); dlg.close(); toast("Sistema pausado."); await render(); }) }, field("Motivo", "reason", { minlength: 3 }), h("div", { class: "row" }, h("button", { class: "stop" }, "Pausar tudo"), cancel()))) }, "Pausar tudo"),
    h("button", { onclick: guard(async () => { await api("/api/logout", {}); me = null; await start(); }) }, "Sair")),
    h("nav", { "aria-label": "Telas" }, TABS.map(([k, t]) => h("button", { "aria-current": k === view ? "page" : null, onclick: guard(async () => { view = k; await render(); main.focus(); scrollTo(0, 0); }) }, k === "aprovacoes" && o.pending_approvals ? `${t} (${o.pending_approvals})` : t))));
}
async function render() {
  const n = ++seq;
  await header();
  let kids;
  try { kids = await V[view](); } catch (e) { kids = [h("section", {}, h("h2", {}, "Esta tela não carregou"), h("p", {}, e.message), h("button", { onclick: guard(render) }, "Tentar de novo"))]; }
  if (n === seq) main.replaceChildren(...kids.flat(9).filter(Boolean));
}
const gate = (title, text, submit, btn, ...f) => { top.replaceChildren(); main.replaceChildren(h("section", { class: "gate" }, h("h1", { class: "big" }, title), h("p", {}, text), h("form", { onsubmit: guard(submit) }, f, h("div", {}, h("button", { class: "main" }, btn))))); };
const raw = (e, k) => new FormData(e.target).get(k);
async function start() {
  const inv = location.hash.match(/^#convite=([\w-]+)$/);
  if (inv) return gate("Defina sua senha", "Use ao menos 12 caracteres.", async (e) => { await api("/api/accept-invite", { token: inv[1], password: raw(e, "password") }); history.replaceState(null, "", "/"); toast("Senha definida. Entre com seu usuário."); await start(); }, "Definir senha", field("Nova senha", "password", { type: "password", minlength: 12, autocomplete: "new-password" }));
  try { me = await api("/api/me"); return await render(); } catch { me = null; }
  const s = await api("/api/state");
  if (s.needs_setup) return gate("Configuração inicial", "Crie o primeiro owner com o token definido no painel do servidor.", async (e) => { const d = data(e.target); me = await api("/api/setup", { token: d.token, username: d.username, password: raw(e, "password"), telegram_id: d.telegram_id ? Number(d.telegram_id) : null }); await start(); }, "Criar owner", field("Token de configuração", "token", { type: "password", autocomplete: "off" }), field("Usuário", "username", { autocomplete: "username" }), field("Senha, 12 caracteres ou mais", "password", { type: "password", minlength: 12, autocomplete: "new-password" }), field("Seu ID do Telegram, se for usar o bot", "telegram_id", { type: "number", optional: true }));
  gate("Entrar no RichBot", "Monitoramento e análise de mercado, somente leitura.", async (e) => { const code = raw(e, "code"); try { await api("/api/login", { username: data(e.target).username, password: raw(e, "password"), ...(code ? { code } : {}) }); } catch (err) { if (err.mfa && !e.target.elements.code) e.target.insertBefore(codeField(), e.target.lastChild).querySelector("input").focus(); throw err; } await start(); }, "Entrar", field("Usuário", "username", { autocomplete: "username" }), field("Senha", "password", { type: "password", autocomplete: "current-password" }));
}
setInterval(() => { if (me && !dlg.open && !document.hidden && (view === "agora" || view === "aprovacoes")) { polling = true; render().catch((e) => toast(e.message)).finally(() => { polling = false; }); } }, 30000);
start().catch((e) => { main.replaceChildren(h("section", {}, h("h2", {}, "O painel não abriu"), h("p", {}, e.message))); });
