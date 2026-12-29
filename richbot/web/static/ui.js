// Todo texto entra por textContent: nenhum dado vira HTML.
export function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(9).filter((x) => x !== null && x !== undefined && x !== false).map((x) => (x instanceof Node ? x : String(x))));
  return el;
}
const NS = "http://www.w3.org/2000/svg";
function s(tag, attrs, text) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (text !== undefined) el.textContent = text;
  return el;
}
const dt = new Intl.DateTimeFormat("pt-BR", { timeZone: "America/Sao_Paulo", day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit" });
const dOnly = new Intl.DateTimeFormat("pt-BR", { timeZone: "America/Sao_Paulo", day: "2-digit", month: "2-digit", year: "2-digit" });
export const when = (ms) => (ms ? dt.format(ms) : "não disponível");
export const day = (ms) => (ms ? dOnly.format(ms) : "não disponível");
export const num = (x, d) => (x === null || x === undefined ? "não disponível" : Number(x).toLocaleString("pt-BR", d === undefined ? { maximumSignificantDigits: 7 } : { minimumFractionDigits: d, maximumFractionDigits: d }));
export const pct = (x, d = 2) => (x === null || x === undefined ? "não disponível" : num(x, d) + "%");
export function ago(ms) {
  if (ms === null || ms === undefined) return "não disponível";
  const m = Math.round(ms / 60000);
  if (m < 1) return "menos de 1 min";
  if (m < 90) return `${m} min`;
  return m < 2880 ? `${Math.round(m / 60)} h` : `${Math.round(m / 1440)} dias`;
}
export function show(v) {
  if (v === null || v === undefined) return "vazio";
  if (typeof v === "boolean") return v ? "sim" : "não";
  if (Array.isArray(v)) return v.map(show).join(", ") || "vazio";
  if (typeof v === "object") return Object.entries(v).map(([k, x]) => `${k}: ${show(x)}`).join("; ") || "vazio";
  if (typeof v === "number" && !Number.isInteger(v)) return num(v);
  return String(v);
}
export const kind = (k) => h("span", { class: "kind " + { real: "", est: "est", sim: "sim" }[k] }, { real: "Dado real", est: "Estimativa", sim: "Simulação" }[k]);
export function table(heads, rows) {
  return h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, heads.map((t) => h("th", { class: t.startsWith("#") ? "n" : null, scope: "col" }, t.replace("#", ""))))),
    h("tbody", {}, rows.map((r) => h("tr", {}, r.map((c, i) => h("td", { class: heads[i].startsWith("#") ? "n" : null }, c)))))));
}
let timer;
export function toast(t) {
  const el = document.getElementById("toast");
  el.textContent = t;
  clearTimeout(timer);
  timer = setTimeout(() => { el.textContent = ""; }, 7000);
}

// --- gráficos ---
// Em tela estreita o desenho encolhe, para o texto manter tamanho legível.
let W = 760;
const H = 290, L = 8, R = 72, T = 14, B = 26;
const axis = (v) => Number(v).toLocaleString("pt-BR", { maximumSignificantDigits: 5 });
function frame(lo, hi, label, n, xlab, fmt) {
  W = innerWidth < 640 ? 370 : 760;
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": label });
  const y = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo || 1));
  const own = W, x = (i) => L + (own - L - R) * (n < 2 ? 0.5 : i / (n - 1));
  for (let i = 0; i <= 4; i++) {
    const v = lo + ((hi - lo) * i) / 4;
    svg.append(s("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: "var(--grid)" }), s("text", { x: W - R + 8, y: y(v) + 4 }, fmt(v)));
  }
  for (const i of [0, Math.floor((n - 1) / 2), n - 1]) svg.append(s("text", { x: x(i), y: H - 7, "text-anchor": i === 0 ? "start" : i === n - 1 ? "end" : "middle" }, xlab(i)));
  return { svg, x, y };
}
function hover(svg, x, n, text) {
  const vw = W, box = h("div", { class: "chart" }, svg), tip = h("div", { class: "tip", hidden: true });
  const line = s("line", { y1: T, y2: H - B, stroke: "var(--ink-2)", "stroke-dasharray": "3 3", visibility: "hidden" });
  svg.append(line);
  box.append(tip);
  const move = (ev) => {
    const r = svg.getBoundingClientRect(), px = ((ev.clientX - r.left) / r.width) * vw;
    const i = Math.max(0, Math.min(n - 1, Math.round(((px - L) / (vw - L - R)) * (n - 1))));
    line.setAttribute("x1", x(i)); line.setAttribute("x2", x(i)); line.setAttribute("visibility", "visible");
    tip.hidden = false; tip.textContent = text(i);
    const left = (x(i) / vw) * r.width;
    tip.style.left = (left > r.width / 2 ? Math.max(0, left - tip.offsetWidth - 10) : left + 10) + "px";
  };
  svg.addEventListener("pointermove", move);
  svg.addEventListener("pointerdown", move);
  svg.addEventListener("pointerleave", () => { tip.hidden = true; line.setAttribute("visibility", "hidden"); });
  return box;
}
const span = (vals) => { const lo = Math.min(...vals), hi = Math.max(...vals), p = (hi - lo) * 0.05 || hi * 0.01 || 1; return [lo - p, hi + p]; };
export function candleChart(rows, label) {
  const [lo, hi] = span(rows.flatMap((r) => [r.low, r.high]));
  const f = frame(lo, hi, label, rows.length, (i) => day(rows[i].open_time), axis);
  const w = Math.max(1.5, ((W - L - R) / rows.length) * 0.65);
  rows.forEach((r, i) => {
    const up = r.close >= r.open, c = up ? "var(--s1)" : "var(--s2)", top = f.y(Math.max(r.open, r.close)), h2 = Math.max(1, Math.abs(f.y(r.open) - f.y(r.close)));
    const o = r.closed ? 1 : 0.45;
    f.svg.append(s("line", { x1: f.x(i), x2: f.x(i), y1: f.y(r.high), y2: f.y(r.low), stroke: c, opacity: o }), s("rect", { x: f.x(i) - w / 2, y: top, width: w, height: h2, fill: up ? "var(--sheet)" : c, stroke: c, opacity: o }));
  });
  return hover(f.svg, f.x, rows.length, (i) => { const r = rows[i]; return `${when(r.open_time)}${r.closed ? "" : " (aberta)"}\nAbertura ${num(r.open)}\nMáxima ${num(r.high)}\nMínima ${num(r.low)}\nFechamento ${num(r.close)}\nVolume ${num(r.volume)}`; });
}
const path = (xs, y, x) => xs.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join("");
export const legend = (items) => h("div", { class: "legend" }, items.map(([t, c, d]) => { const g = s("svg", { viewBox: "0 0 22 10", "aria-hidden": "true" }); g.append(s("line", { x1: 0, x2: 22, y1: 5, y2: 5, stroke: c, "stroke-width": 3, ...(d ? { "stroke-dasharray": d } : {}) })); return h("span", {}, g, t); }));
export function equityChart(curve, label) {
  const a = curve.map((r) => r[1] * 100), b = curve.map((r) => r[2] * 100), [lo, hi] = span([...a, ...b]);
  const f = frame(lo, hi, label, curve.length, (i) => day(curve[i][0]), (v) => num(v, 0));
  f.svg.append(s("path", { d: path(b, f.y, f.x), fill: "none", stroke: "var(--s2)", "stroke-width": 2, "stroke-dasharray": "6 4" }), s("path", { d: path(a, f.y, f.x), fill: "none", stroke: "var(--s1)", "stroke-width": 2 }));
  return h("div", {}, legend([["Estratégia", "var(--s1)"], ["Comprar e manter", "var(--s2)", "6 4"]]), hover(f.svg, f.x, curve.length, (i) => `${day(curve[i][0])}\nEstratégia ${num(a[i], 1)}\nComprar e manter ${num(b[i], 1)}`));
}
export function fanChart(r, label) {
  const bands = [[0, ...Array(5).fill(r.start_price)], ...r.bands], [lo, hi] = span(bands.flatMap((b) => b.slice(1)));
  const f = frame(lo, hi, label, bands.length, (i) => (i === 0 ? "agora" : `${i} velas`), axis);
  const area = (a, b) => path(bands.map((k) => k[a]), f.y, f.x) + bands.map((k, i) => [i, k[b]]).reverse().map(([i, v]) => `L${f.x(i).toFixed(1)} ${f.y(v).toFixed(1)}`).join("") + "Z";
  f.svg.append(s("path", { d: area(1, 5), fill: "var(--s1)", opacity: 0.16 }), s("path", { d: area(2, 4), fill: "var(--s1)", opacity: 0.26 }), s("path", { d: path(bands.map((k) => k[3]), f.y, f.x), fill: "none", stroke: "var(--s1)", "stroke-width": 2 }));
  return h("div", {}, h("p", { class: "src" }, "Linha: mediana. Faixa escura: metade central dos caminhos. Faixa clara: 90% deles."), hover(f.svg, f.x, bands.length, (i) => { const b = bands[i]; return `${i} velas à frente\n95%: ${num(b[5])}\n75%: ${num(b[4])}\nMediana: ${num(b[3])}\n25%: ${num(b[2])}\n5%: ${num(b[1])}`; }));
}
