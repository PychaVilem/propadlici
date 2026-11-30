/* Propadlíci – statický frontend. Čte jen data/*.json a localStorage. */
"use strict";

const D = { weeks: null, market: null, calendar: null, fx: null, prices: null, config: null, tickers: null };
let TICKERS = null; // Map ticker -> {name, currency}
function tickerMap() {
  if (!TICKERS) {
    TICKERS = new Map();
    (D.tickers?.rows || []).forEach(([t, name, currency]) => TICKERS.set(t, { name, currency }));
  }
  return TICKERS;
}
const LS_KEY = "propadlici.nakupy.v1";
const LS_SIM = "propadlici.simulace.v1";
let charts = [];

/* ------------------------------------------------------------ formáty */
const nf = (d = 2) => new Intl.NumberFormat("cs-CZ", { minimumFractionDigits: d, maximumFractionDigits: d });
const fmtNum = (x, d = 2) => (x == null || isNaN(x) ? "–" : nf(d).format(x));
const fmtPct = (x, d = 1) => (x == null || isNaN(x) ? "–" : (x > 0 ? "+" : "") + nf(d).format(x) + " %");
const fmtEUR = (x, d = 2) => (x == null || isNaN(x) ? "–" : nf(d).format(x) + " €");
const CCY_SYM = { EUR: "€", USD: "$", GBP: "£", CZK: "Kč", CHF: "CHF", SEK: "SEK", DKK: "DKK", NOK: "NOK", PLN: "zł" };
const fmtMoney = (x, ccy, d = 2) => (x == null || isNaN(x) ? "–" : nf(d).format(x) + " " + (CCY_SYM[ccy] || ccy));
const fmtDate = (iso) => {
  if (!iso) return "–";
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  return `${d}. ${m}. ${y}`;
};
const cls = (x) => (x == null ? "" : x > 0 ? "up" : x < 0 ? "down" : "");
const pctSpan = (x, d = 1) => `<span class="num ${cls(x)}">${fmtPct(x, d)}</span>`;
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const todayIso = () => new Date().toISOString().slice(0, 10);
const addDays = (iso, n) => { const d = new Date(iso + "T12:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
const daysBetween = (a, b) => Math.round((new Date(b + "T12:00:00Z") - new Date(a + "T12:00:00Z")) / 86400000);

const KAT = { zelena: "Zelená", zluta: "Žlutá", cervena: "Červená" };
const TYP = { vysledky: "Výsledky", zpravy_firmy: "Zprávy firmy", odvetvi_trh: "Odvětví / trh", prevzeti: "Převzetí", spekulace: "Spekulace", nejasne: "Nejasné" };
const VERDIKT = { ano: "ANO", ne: "NE", ceka: "čeká se" };
const H = ["1w", "2w", "4w", "8w", "12w"];

/* ------------------------------------------------------------ data */
async function getJSON(path) {
  try {
    const r = await fetch(path, { cache: "no-cache" });
    if (!r.ok) return null;
    return await r.json();
  } catch { return null; }
}
async function loadAll() {
  const [weeks, market, calendar, fx, prices, config, tickers] = await Promise.all(
    ["data/weeks.json", "data/market.json", "data/calendar.json", "data/fx.json", "data/prices.json", "config.json", "data/tickers.json"].map(getJSON));
  Object.assign(D, { weeks, market, calendar, fx, prices, config, tickers });
}
const allWeeks = () => (D.weeks?.weeks || []);
const allPicks = () => allWeeks().flatMap((w) => [
  ...w.losers.map((s) => ({ ...s, kind: "loser", week: w.date })),
  ...w.gainers.map((s) => ({ ...s, kind: "gainer", week: w.date })),
]);

/* kurz: kolik jednotek měny za 1 EUR */
function rateNow(ccy) {
  if (!ccy || ccy === "EUR") return 1;
  return D.fx?.rates?.[ccy] ?? null;
}
function rateAt(ccy, iso) {
  if (!ccy || ccy === "EUR") return 1;
  const h = D.fx?.history;
  if (h && h[ccy]) {
    let val = null;
    for (let i = 0; i < h.dates.length; i++) {
      if (h.dates[i] <= iso && h[ccy][i] != null) val = h[ccy][i];
      if (h.dates[i] > iso) break;
    }
    if (val != null) return val;
  }
  return rateNow(ccy);
}
const toEUR = (amount, ccy, iso) => { const r = iso ? rateAt(ccy, iso) : rateNow(ccy); return r ? amount / r : null; };

/* týdenní řada cen tickeru: [{date, price}] */
function priceSeries(ticker) {
  const t = D.prices?.tickers?.[ticker];
  if (t) return D.prices.dates.map((d, i) => ({ date: d, price: t.closes[i] })).filter((x) => x.price != null);
  const picks = allPicks().filter((p) => p.ticker === ticker);
  const m = new Map();
  picks.forEach((p) => (p.history || []).forEach((h) => m.set(h.date, h.price)));
  return [...m.entries()].sort().map(([date, price]) => ({ date, price }));
}
function priceAtFrom(series, iso) {
  let v = null;
  for (const x of series) { if (x.date <= iso) v = x.price; else break; }
  return v;
}
function tickerInfo(ticker) {
  const t = D.prices?.tickers?.[ticker];
  const p = allPicks().find((x) => x.ticker === ticker);
  const u = tickerMap().get(ticker);
  return { name: t?.name || p?.name || u?.name || ticker, currency: t?.currency || p?.currency || u?.currency || guessCcy(ticker) };
}
function guessCcy(t) {
  const m = { L: "GBP", DE: "EUR", PA: "EUR", AS: "EUR", MI: "EUR", MC: "EUR", BR: "EUR", LS: "EUR", IR: "EUR", VI: "EUR", HE: "EUR", SW: "CHF", ST: "SEK", CO: "DKK", OL: "NOK", WA: "PLN", PR: "CZK" };
  const s = t.includes(".") ? t.split(".").pop() : "";
  return m[s] || "USD";
}
function currentPrice(ticker) {
  const t = D.prices?.tickers?.[ticker];
  if (t?.last_price != null) return { price: t.last_price, date: t.last_date };
  const s = priceSeries(ticker);
  return s.length ? { price: s[s.length - 1].price, date: s[s.length - 1].date } : null;
}

/* ------------------------------------------------------------ nákupy */
function loadPurchases() {
  try { return JSON.parse(localStorage.getItem(LS_KEY)) || []; } catch { return []; }
}
function savePurchases(list) {
  try { localStorage.setItem(LS_KEY, JSON.stringify(list)); } catch { alert("Nelze uložit do localStorage."); }
}
function evalPosition(p) {
  const costEUR = toEUR(p.qty * p.price, p.currency, p.date) + (p.fee || 0);
  const out = { ...p, costEUR };
  if (p.sold) {
    out.valueEUR = toEUR(p.qty * p.sold.price, p.currency, p.sold.date) - (p.sold.fee || 0);
    out.pnlEUR = out.valueEUR - costEUR;
  } else {
    const cp = currentPrice(p.ticker);
    out.curPrice = cp?.price ?? null;
    out.curDate = cp?.date;
    out.noPrice = !cp;  // bez ceny počítáme s nákupní cenou, ať to nevypadá jako ztráta 100 %
    out.valueEUR = cp ? toEUR(p.qty * cp.price, p.currency) : costEUR - (p.fee || 0);
    out.pnlEUR = out.valueEUR != null ? out.valueEUR - costEUR : null;
    const s = priceSeries(p.ticker);
    if (s.length >= 2) out.weekChg = (s[s.length - 1].price / s[s.length - 2].price - 1) * 100;
    if (cp && s.length >= 1 && cp.date > s[s.length - 1].date) out.weekChg = (cp.price / s[s.length - 1].price - 1) * 100;
  }
  out.pnlPct = out.pnlEUR != null ? (out.pnlEUR / costEUR) * 100 : null;
  return out;
}
function portfolioSummary() {
  const list = loadPurchases().map(evalPosition);
  const open = list.filter((p) => !p.sold), closed = list.filter((p) => p.sold);
  const sum = (a, f) => a.reduce((s, x) => s + (f(x) ?? 0), 0);
  const investedOpen = sum(open, (p) => p.costEUR);
  const value = sum(open, (p) => p.valueEUR);
  const unreal = sum(open, (p) => p.pnlEUR);
  const real = sum(closed, (p) => p.pnlEUR);
  const investedAll = sum(list, (p) => p.costEUR);
  return { list, open, closed, investedOpen, investedAll, value, unreal, real, total: unreal + real };
}
function portfolioSeries() {
  const list = loadPurchases();
  if (!list.length || !D.prices) return [];
  const first = list.map((p) => p.date).sort()[0];
  return D.prices.dates.filter((d) => d >= addDays(first, -6)).map((d) => {
    let v = 0, inv = 0;
    for (const p of list) {
      if (p.date > d) continue;
      if (p.sold && p.sold.date <= d) continue;
      const pr = priceAtFrom(priceSeries(p.ticker), d) ?? p.price;
      v += toEUR(p.qty * pr, p.currency, d);
      inv += toEUR(p.qty * p.price, p.currency, p.date) + (p.fee || 0);
    }
    return { date: d, value: v, invested: inv };
  });
}

/* ------------------------------------------------------------ UI pomocníci */
const $ = (sel, root = document) => root.querySelector(sel);
function destroyCharts() { charts.forEach((c) => c.destroy()); charts = []; }
function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
function lineChart(canvas, labels, datasets, opts = {}) {
  if (!window.Chart) { canvas.parentElement.innerHTML = '<p class="muted small">Graf se nepodařilo načíst (Chart.js).</p>'; return; }
  const grid = css("--border"), text = css("--muted");
  const c = new Chart(canvas, {
    type: "line",
    data: { labels: labels.map(fmtDate), datasets },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: datasets.length > 1, labels: { color: text, boxWidth: 12 } },
        tooltip: { callbacks: { label: (ctx) => `${ctx.dataset.label}: ${opts.fmt ? opts.fmt(ctx.parsed.y) : fmtNum(ctx.parsed.y)}` } },
      },
      scales: {
        x: { ticks: { color: text, maxRotation: 0, autoSkip: true, maxTicksLimit: 6 }, grid: { color: grid } },
        y: { ticks: { color: text, callback: (v) => (opts.fmt ? opts.fmt(v) : fmtNum(v)) }, grid: { color: grid } },
      },
      elements: { point: { radius: labels.length > 30 ? 0 : 2 } },
    },
  });
  charts.push(c);
  return c;
}
const PALETTE = ["#2563eb", "#16a34a", "#dc2626", "#ca8a04", "#7c3aed", "#0891b2"];

function katBadge(s) {
  if (s.kind === "gainer" || s.typ !== undefined && s.kategorie === undefined) {
    return s.typ ? `<span class="badge">${TYP[s.typ]}</span>` : `<span class="badge">bez AI</span>`;
  }
  return s.kategorie ? `<span class="badge ${s.kategorie}"><span class="dot ${s.kategorie}"></span>${KAT[s.kategorie]}</span>` : `<span class="badge">bez AI</span>`;
}
function whyText(s) {
  if (s.duvod) return esc(s.duvod);
  const recent = allWeeks().slice(0, D.config?.ai_tydny_zpet || 2).some((w) => w.date === s.week);
  return `<span class="muted">${recent ? "Důvod zatím nezjištěn – AI analýza ještě neproběhla." : "Bez AI analýzy (dělá se jen pro poslední 2 týdny)."}</span>`;
}
function stockCard(s, kind) {
  const k = kind === "loser" ? (s.kategorie ? `k-${s.kategorie}` : "") : "";
  return `<div class="card stock ${k}" data-ticker="${esc(s.ticker)}" data-week="${esc(s.week)}" data-kind="${kind}" tabindex="0">
    <div class="row1"><span class="tick">${esc(s.ticker)}</span><span class="chg num ${cls(s.change_pct)}">${fmtPct(s.change_pct)}</span></div>
    <div class="name" title="${esc(s.name)}">${esc(s.name)} · ${esc(s.market)}</div>
    <div>${katBadge({ ...s, kind })} <span class="muted small">${fmtMoney(s.price_at_pick, s.currency)}</span></div>
    <div class="why">${whyText(s)}</div>
  </div>`;
}
function bindStockClicks(root) {
  root.querySelectorAll("[data-ticker][data-week]").forEach((el) => {
    const open = () => openStockModal(el.dataset.ticker, el.dataset.week, el.dataset.kind);
    el.addEventListener("click", open);
    el.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
  });
}
function emptyState(msg) {
  return `<div class="card empty">${msg}</div>`;
}
const NO_DATA = `Data ještě nejsou k dispozici. Spusť <code>python scripts/update.py --backfill 8</code>
  nebo workflow v GitHub Actions a stránku obnov. (Při otevření přes <code>file://</code> prohlížeč data nenačte –
  použij <code>python -m http.server</code>.)`;

/* ------------------------------------------------------------ modal s grafem */
function openStockModal(ticker, week, kind) {
  const w = allWeeks().find((x) => x.date === week);
  const s = w && [...w.losers, ...w.gainers].find((x) => x.ticker === ticker);
  if (!s) return;
  const modal = $("#modal");
  $("#modal-title").innerHTML = `${esc(s.name)} <span class="muted">(${esc(s.ticker)})</span>`;
  const hist = s.history?.length ? s.history : [{ date: week, price: s.price_at_pick }];
  const isLoser = kind === "loser" || s.kategorie !== undefined;
  const src = (s.zdroje || []).map((u, i) => `<a href="${esc(u)}" target="_blank" rel="noopener">zdroj ${i + 1}</a>`).join("");
  $("#modal-body").innerHTML = `
    <p>${katBadge({ ...s, kind: isLoser ? "loser" : "gainer" })} Vybráno ${fmtDate(week)} při
      <b class="num">${fmtMoney(s.price_at_pick, s.currency)}</b>, týdenní změna ${pctSpan(s.change_pct)} ·
      ${esc(s.sector)} · ${esc(s.exchange || "")}</p>
    <p>${whyText({ ...s, week })}</p>
    ${src ? `<p class="sources">${src}</p>` : ""}
    <div class="chart-box"><canvas id="modal-chart"></canvas></div>
    <div class="table-wrap"><table><tr>${H.map((h) => `<th class="r">+${h.replace("w", " t.")}</th>`).join("")}<th>${isLoser ? "Vyplatilo se koupit?" : "Pokračoval růst?"}</th></tr>
    <tr>${H.map((h) => `<td class="r">${pctSpan(s.returns?.[h])}<br><span class="muted small">index ${fmtPct(s.bench_returns?.[h])}</span></td>`).join("")}
    <td>${VERDIKT[s.verdict] || "čeká se"}</td></tr></table></div>
    <p style="margin-top:1rem"><button class="primary" id="btn-bought">Koupil jsem</button></p>`;
  destroyModalChart();
  modalChart = lineChart($("#modal-chart"), hist.map((h) => h.date), [
    { label: "Cena", data: hist.map((h) => h.price), borderColor: PALETTE[0], backgroundColor: PALETTE[0], tension: 0.2 },
    { label: "Cena při výběru", data: hist.map(() => s.price_at_pick), borderColor: css("--muted"), borderDash: [6, 4], pointRadius: 0 },
  ], { fmt: (v) => fmtMoney(v, s.currency) });
  charts = charts.filter((c) => c !== modalChart);
  $("#btn-bought").onclick = () => {
    modal.close();
    const last = hist[hist.length - 1];
    location.hash = `#nakupy?ticker=${encodeURIComponent(s.ticker)}&price=${last.price}&date=${todayIso()}&ccy=${s.currency}`;
  };
  modal.showModal();
}
let modalChart = null;
function destroyModalChart() { if (modalChart) { modalChart.destroy(); modalChart = null; } }

/* ------------------------------------------------------------ stránka: Přehled */
function renderPrehled(root) {
  const m = D.market;
  const w = allWeeks()[0];
  let h = `<section class="hero"><div class="card">
      <div class="muted small">Aktualizace: ${m?.updated ? fmtDate(m.updated) : "–"}${w ? ` · týden do ${fmtDate(w.date)}` : ""}</div>
      <h1 style="font-size:1.3rem;margin-top:.3rem">Týden na trzích</h1>
      <p class="summary">${m?.summary ? esc(m.summary) : '<span class="muted">AI shrnutí týdne zatím není k dispozici.</span>'}</p>
    </div></section>`;

  // portfolio
  const P = portfolioSummary();
  h += `<h2>Moje portfolio</h2>`;
  if (!P.list.length) {
    h += emptyState(`Zatím žádné nákupy. Přidej je na stránce <a href="#nakupy">Moje nákupy</a>.`);
  } else {
    const pct = P.investedAll ? (P.total / P.investedAll) * 100 : null;
    h += `<div class="kpis">
      <div class="card kpi"><div class="label">Hodnota</div><div class="value">${fmtEUR(P.value)}</div></div>
      <div class="card kpi"><div class="label">Investováno (otevřené)</div><div class="value">${fmtEUR(P.investedOpen)}</div></div>
      <div class="card kpi"><div class="label">Zisk / ztráta</div><div class="value ${cls(P.total)}">${fmtEUR(P.total)}</div><div class="small ${cls(pct)}">${fmtPct(pct)}</div></div>
      <div class="card kpi"><div class="label">Realizovaný</div><div class="value ${cls(P.real)}">${fmtEUR(P.real)}</div></div>
      <div class="card kpi"><div class="label">Nerealizovaný</div><div class="value ${cls(P.unreal)}">${fmtEUR(P.unreal)}</div></div>
    </div>
    <div class="card"><div class="chart-box small"><canvas id="pf-chart"></canvas></div></div>
    <h2>Moje pozice</h2>`;
    if (!P.open.length) h += emptyState("Žádné otevřené pozice.");
    else h += `<div class="card table-wrap"><table>
      <tr><th>Akcie</th><th class="r">Kusů</th><th class="r">Nákup</th><th class="r">Aktuálně</th><th class="r">Týden</th><th class="r">Hodnota</th><th class="r">Zisk / ztráta</th></tr>
      ${P.open.map((p) => `<tr class="${p.weekChg != null && p.weekChg < -10 ? "alert" : ""}">
        <td><b>${esc(p.ticker)}</b> <span class="muted small">${esc(tickerInfo(p.ticker).name)}</span>${p.weekChg != null && p.weekChg < -10 ? ' <span class="badge cervena">−10 %+ za týden</span>' : ""}</td>
        <td class="r num">${fmtNum(p.qty, 4)}</td>
        <td class="r num">${fmtMoney(p.price, p.currency)}</td>
        <td class="r num">${p.curPrice != null ? fmtMoney(p.curPrice, p.currency) : '<span class="muted">bez ceny</span>'}</td>
        <td class="r">${pctSpan(p.weekChg)}</td>
        <td class="r num">${fmtEUR(p.valueEUR)}</td>
        <td class="r num ${cls(p.pnlEUR)}">${fmtEUR(p.pnlEUR)}<br><span class="small">${fmtPct(p.pnlPct)}</span></td></tr>`).join("")}
    </table></div>`;
  }

  if (!w) {
    h += `<h2>Propady tohoto týdne</h2>` + emptyState(NO_DATA);
    root.innerHTML = h;
    drawPortfolioChart();
    return;
  }
  h += `<h2>Propady tohoto týdne <span class="muted small">(${fmtDate(addDays(w.date, -7))} – ${fmtDate(w.date)})</span></h2>
    <div class="grid cols-4">${w.losers.map((s) => stockCard({ ...s, week: w.date }, "loser")).join("") || emptyState("Žádné propady.")}</div>
    <h2>Co letí nahoru</h2>
    <div class="grid cols-4">${w.gainers.map((s) => stockCard({ ...s, week: w.date }, "gainer")).join("") || emptyState("Žádné růsty.")}</div>`;

  // trh
  h += `<h2>Trh tento týden</h2><div class="card">`;
  if (m?.indices?.length) {
    h += `<div class="indices">${m.indices.map((i) => `<div class="card index"><div class="muted small">${esc(i.name)}</div><div class="num" style="font-weight:650">${pctSpan(i.change_pct, 2)}</div></div>`).join("")}</div>`;
    h += `<div class="heat">${(m.sectors || []).map((s) => `<div style="background:${heatColor(s.change_pct)}">${esc(s.name)}<b>${fmtPct(s.change_pct)}</b></div>`).join("")}</div>
      <p class="muted small" style="margin:.5rem 0 0">Sektory USA podle sektorových ETF (XLK, XLF, …).</p>`;
  } else h += `<p class="muted">Přehled trhu zatím není.</p>`;
  h += `</div>`;

  // kalendář
  const myTickers = new Set(P.open.map((p) => p.ticker));
  const recent = new Set(allWeeks().slice(0, 4).flatMap((x) => [...x.losers, ...x.gainers].map((s) => s.ticker)));
  const limit = addDays(todayIso(), 14);
  const ev = (D.calendar?.events || []).filter((e) => e.date >= todayIso() && e.date <= limit && (myTickers.has(e.ticker) || recent.has(e.ticker) || e.source === "pozice"));
  h += `<h2>Blíží se výsledky <span class="muted small">(příštích 14 dní)</span></h2>`;
  h += ev.length ? `<div class="card table-wrap"><table><tr><th>Datum</th><th>Firma</th><th>Proč sleduji</th></tr>
    ${ev.map((e) => `<tr><td class="num">${fmtDate(e.date)}</td><td><b>${esc(e.ticker)}</b> <span class="muted small">${esc(e.name)}</span></td><td>${myTickers.has(e.ticker) || e.source === "pozice" ? '<span class="badge">moje pozice</span>' : '<span class="badge">nedávný výběr</span>'}</td></tr>`).join("")}
    </table></div>` : emptyState("V příštích 14 dnech nikdo ze sledovaných nereportuje.");

  // strategie
  const st = colorStats();
  const sim = runSimulation({ amount: D.config?.simulace_castka_eur || 10, hold: 0, fee: D.config?.simulace_poplatek_smena_pct ?? 0.15, world: "VWCE.DE" });
  h += `<h2>Jak si vede strategie</h2><div class="grid cols-2">
    <div class="card"><h3 style="font-size:1rem">Propady podle barvy (po 4 týdnech)</h3><table>
      <tr><th>Barva</th><th class="r">Počet</th><th class="r">Ø výnos 4 t.</th><th class="r">Lepší než index</th></tr>
      ${["zelena", "zluta", "cervena"].map((k) => `<tr><td><span class="dot ${k}"></span>${KAT[k]}</td><td class="r">${st[k].n}</td><td class="r">${pctSpan(st[k].avg4)}</td><td class="r num">${st[k].beat == null ? "–" : fmtNum(st[k].beat, 0) + " %"}</td></tr>`).join("")}
    </table><p class="muted small">Podrobnosti na stránce <a href="#statistika">Statistika</a>.</p></div>
    <div class="card"><h3 style="font-size:1rem">Simulace ${fmtEUR(D.config?.simulace_castka_eur || 10, 0)} týdně</h3><table>
      <tr><th>Pravidlo</th><th class="r">Investováno</th><th class="r">Výnos</th></tr>
      ${sim.filter((r) => ["a", "b", "d"].includes(r.id)).map((r) => `<tr><td>${esc(r.label)}</td><td class="r num">${fmtEUR(r.invested)}</td><td class="r">${pctSpan(r.ret)}</td></tr>`).join("")}
    </table><p class="muted small">Nastavení na stránce <a href="#simulace">Simulace</a>.</p></div></div>`;

  root.innerHTML = h;
  bindStockClicks(root);
  drawPortfolioChart();
}
function heatColor(x) {
  if (x == null) return "#6b7280";
  const a = Math.min(Math.abs(x) / 4, 1);
  return x >= 0 ? `rgba(22,163,74,${0.35 + a * 0.6})` : `rgba(220,38,38,${0.35 + a * 0.6})`;
}
function drawPortfolioChart() {
  const c = $("#pf-chart");
  if (!c) return;
  const s = portfolioSeries();
  if (s.length < 2) { c.parentElement.innerHTML = '<p class="muted small">Graf se zobrazí po prvních týdenních datech.</p>'; return; }
  lineChart(c, s.map((x) => x.date), [
    { label: "Hodnota", data: s.map((x) => x.value), borderColor: PALETTE[0], backgroundColor: PALETTE[0], tension: 0.2 },
    { label: "Investováno", data: s.map((x) => x.invested), borderColor: css("--muted"), borderDash: [6, 4], pointRadius: 0, stepped: true },
  ], { fmt: (v) => fmtEUR(v, 0) });
}

/* ------------------------------------------------------------ stránka: Historie */
const histFilter = { market: "vse", color: "vse", sector: "vse" };
function renderHistorie(root) {
  const weeks = allWeeks();
  if (!weeks.length) { root.innerHTML = `<h1>Historie</h1>` + emptyState(NO_DATA); return; }
  const sectors = [...new Set(allPicks().map((p) => p.sector).filter(Boolean))].sort((a, b) => a.localeCompare(b, "cs"));
  root.innerHTML = `<h1>Historie výběrů</h1>
    <div class="filters">
      <label>Trh<select id="f-market"><option value="vse">Vše</option><option value="USA">USA</option><option value="Evropa">Evropa</option></select></label>
      <label>Barva / typ<select id="f-color"><option value="vse">Vše</option>
        ${Object.entries(KAT).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}
        ${Object.entries(TYP).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}
        <option value="bez">Bez AI</option></select></label>
      <label>Sektor<select id="f-sector"><option value="vse">Vše</option>${sectors.map((s) => `<option>${esc(s)}</option>`).join("")}</select></label>
    </div><div id="hist-list"></div>`;
  ["market", "color", "sector"].forEach((k) => {
    const el = $(`#f-${k}`);
    el.value = histFilter[k];
    el.onchange = () => { histFilter[k] = el.value; drawHist(); };
  });
  drawHist();
}
function passFilter(s) {
  if (histFilter.market !== "vse" && s.market !== histFilter.market) return false;
  if (histFilter.sector !== "vse" && s.sector !== histFilter.sector) return false;
  if (histFilter.color !== "vse") {
    const v = s.kategorie ?? s.typ ?? null;
    if (histFilter.color === "bez") return !v;
    if (v !== histFilter.color) return false;
  }
  return true;
}
function histTable(list, kind, week) {
  if (!list.length) return `<p class="muted small">Nic neodpovídá filtru.</p>`;
  return `<div class="table-wrap"><table>
    <tr><th>Akcie</th><th>${kind === "loser" ? "Barva" : "Typ"}</th><th class="r">Změna týdne</th><th class="r">Cena při výběru</th>
    ${H.map((h) => `<th class="r">+${h.replace("w", " t.")}</th>`).join("")}<th class="r">vs. index (4 t.)</th><th>${kind === "loser" ? "Vyplatilo se?" : "Pokračoval?"}</th></tr>
    ${list.map((s) => {
      const vs = s.returns?.["4w"] != null && s.bench_returns?.["4w"] != null ? s.returns["4w"] - s.bench_returns["4w"] : null;
      return `<tr class="click" data-ticker="${esc(s.ticker)}" data-week="${week}" data-kind="${kind}" tabindex="0">
        <td><b>${esc(s.ticker)}</b><br><span class="muted small">${esc(s.name)}</span></td>
        <td>${katBadge({ ...s, kind })}</td>
        <td class="r">${pctSpan(s.change_pct)}</td>
        <td class="r num">${fmtMoney(s.price_at_pick, s.currency)}</td>
        ${H.map((h) => `<td class="r">${pctSpan(s.returns?.[h])}</td>`).join("")}
        <td class="r">${pctSpan(vs)}</td>
        <td><b class="${s.verdict === "ano" ? "up" : s.verdict === "ne" ? "down" : "muted"}">${VERDIKT[s.verdict] || "čeká se"}</b></td></tr>`;
    }).join("")}</table></div>`;
}
function drawHist() {
  const box = $("#hist-list");
  box.innerHTML = allWeeks().map((w, i) => {
    const L = w.losers.filter(passFilter), G = w.gainers.filter(passFilter);
    return `<details class="week" ${i === 0 ? "open" : ""}><summary><span>Týden do ${fmtDate(w.date)}</span>
      <span class="muted small">${L.length} propadů · ${G.length} růstů</span></summary>
      <div class="inner"><h3 style="font-size:1rem">Propady</h3>${histTable(L, "loser", w.date)}
      <h3 style="font-size:1rem;margin-top:1rem">Růsty</h3>${histTable(G, "gainer", w.date)}</div></details>`;
  }).join("");
  bindStockClicks(box);
}

/* ------------------------------------------------------------ stránka: Statistika */
function groupStats(list, key, values) {
  const res = {};
  for (const v of values) {
    const g = list.filter((s) => (s[key] ?? null) === v);
    const r4 = g.filter((s) => s.returns?.["4w"] != null);
    const r12 = g.filter((s) => s.returns?.["12w"] != null);
    const b4 = r4.filter((s) => s.bench_returns?.["4w"] != null);
    const avg = (a, h) => (a.length ? a.reduce((x, s) => x + s.returns[h], 0) / a.length : null);
    res[v ?? "null"] = {
      n: g.length, n4: r4.length, n12: r12.length,
      avg1: avg(g.filter((s) => s.returns?.["1w"] != null), "1w"),
      avg4: avg(r4, "4w"), avg12: avg(r12, "12w"),
      beat: b4.length ? (b4.filter((s) => s.returns["4w"] > s.bench_returns["4w"]).length / b4.length) * 100 : null,
    };
  }
  return res;
}
const colorStats = () => groupStats(allPicks().filter((p) => p.kind === "loser"), "kategorie", ["zelena", "zluta", "cervena", null]);
function statsTable(st, labels) {
  return `<div class="table-wrap"><table><tr><th></th><th class="r">Počet</th><th class="r">Ø +1 t.</th><th class="r">Ø +4 t.</th><th class="r">Ø +12 t.</th><th class="r">Lepší než index (4 t.)</th></tr>
    ${Object.entries(labels).map(([k, lab]) => {
      const s = st[k];
      return `<tr><td>${lab}</td><td class="r">${s.n}</td><td class="r">${pctSpan(s.avg1)}</td>
        <td class="r">${pctSpan(s.avg4)} <span class="muted small">(n=${s.n4})</span></td>
        <td class="r">${pctSpan(s.avg12)} <span class="muted small">(n=${s.n12})</span></td>
        <td class="r num">${s.beat == null ? "–" : fmtNum(s.beat, 0) + " %"}</td></tr>`;
    }).join("")}</table></div>`;
}
function renderStatistika(root) {
  if (!allWeeks().length) { root.innerHTML = `<h1>Statistika</h1>` + emptyState(NO_DATA); return; }
  const picks = allPicks();
  const L = picks.filter((p) => p.kind === "loser"), G = picks.filter((p) => p.kind === "gainer");
  const sl = groupStats(L, "kategorie", ["zelena", "zluta", "cervena", null]);
  const sg = groupStats(G, "typ", [...Object.keys(TYP), null]);
  const allL = groupStats(L.map((s) => ({ ...s, x: 1 })), "x", [1])[1];
  const allG = groupStats(G.map((s) => ({ ...s, x: 1 })), "x", [1])[1];
  root.innerHTML = `<h1>Statistika</h1>
    <p class="muted">Výnosy se počítají od zavírací ceny v pátek výběru. „Lepší než index“ = výnos po 4 týdnech vyšší než SPY (USA) nebo STOXX 600 (Evropa) za stejné období.
    Málo případů = statistika zatím nic neříká.</p>
    <h2>Propady podle barvy</h2><div class="card">${statsTable({ ...sl, vse: allL }, {
      zelena: '<span class="dot zelena"></span>Zelená', zluta: '<span class="dot zluta"></span>Žlutá', cervena: '<span class="dot cervena"></span>Červená', null: '<span class="muted">Bez AI (starší týdny)</span>', vse: "<b>Všechny propady</b>" })}</div>
    <h2>Růsty podle typu <span class="muted small">– pokračuje růst?</span></h2><div class="card">${statsTable({ ...sg, vse: allG }, {
      ...TYP, null: '<span class="muted">Bez AI (starší týdny)</span>', vse: "<b>Všechny růsty</b>" })}</div>`;
}

/* ------------------------------------------------------------ simulace */
const RULES = [
  { id: "a", label: "a) Největší zelený propad", pick: (w) => { const g = w.losers.filter((s) => s.kategorie === "zelena").sort((x, y) => x.change_pct - y.change_pct); return g.slice(0, 1); } },
  { id: "b", label: "b) Největší propad (jakákoli barva)", pick: (w) => [...w.losers].sort((x, y) => x.change_pct - y.change_pct).slice(0, 1) },
  { id: "c", label: "c) Všechny zelené propady rovnoměrně", pick: (w) => w.losers.filter((s) => s.kategorie === "zelena") },
  { id: "d", label: "d) ETF S&P 500 (SPY)", etf: "SPY" },
  { id: "e", label: "e) ETF celý svět", etf: "WORLD" },
];
function runSimulation({ amount, hold, fee, world }) {
  const weeks = [...allWeeks()].reverse();
  if (!weeks.length) return [];
  const last = D.weeks.last_friday || weeks[weeks.length - 1].date;
  const timeline = [];
  for (let d = weeks[0].date; d <= last; d = addDays(d, 7)) timeline.push(d);
  const byDate = Object.fromEntries(weeks.map((w) => [w.date, w]));
  const f = fee / 100;
  return RULES.map((rule) => {
    const lots = []; let cash = 0, invested = 0; const series = []; let skipped = 0;
    for (const t of timeline) {
      const w = byDate[t];
      if (w) {
        let buys = [];
        if (rule.etf) {
          const tk = rule.etf === "WORLD" ? world : rule.etf;
          const ser = priceSeries(tk);
          if (ser.length) buys = [{ ticker: tk, currency: tickerInfo(tk).currency, series: ser }];
        } else {
          buys = rule.pick(w).map((s) => ({ ticker: s.ticker, currency: s.currency, series: s.history?.length ? s.history : [{ date: w.date, price: s.price_at_pick }] }));
        }
        const valid = buys.map((b) => ({ ...b, p: priceAtFrom(b.series, t) })).filter((b) => b.p);
        if (valid.length) {
          invested += amount;
          const per = amount / valid.length;
          valid.forEach((b) => lots.push({ ...b, units: (per * (1 - f) * rateAt(b.currency, t)) / b.p, buy: t, sold: false }));
        } else skipped++;
      }
      let value = cash;
      for (const lot of lots) {
        if (lot.sold) continue;
        const p = priceAtFrom(lot.series, t) ?? lot.p;
        const v = (lot.units * p) / rateAt(lot.currency, t);
        if (hold && daysBetween(lot.buy, t) >= hold * 7) { cash += v * (1 - f); value += v * (1 - f); lot.sold = true; }
        else value += v;
      }
      series.push({ date: t, value, invested });
    }
    let peak = -Infinity, dd = 0;
    series.forEach((s) => { if (!s.invested) return; const r = s.value / s.invested; peak = Math.max(peak, r); dd = Math.min(dd, r / peak - 1); });
    const lastS = series[series.length - 1] || { value: 0, invested: 0 };
    return { ...rule, series, invested: lastS.invested, value: lastS.value, ret: lastS.invested ? (lastS.value / lastS.invested - 1) * 100 : null, dd: dd * 100, skipped };
  });
}
function loadSimSettings() {
  const def = { amount: D.config?.simulace_castka_eur || 10, hold: 0, fee: D.config?.simulace_poplatek_smena_pct ?? 0.15, world: "VWCE.DE", rules: ["a", "b", "c", "d", "e"] };
  try { return { ...def, ...JSON.parse(localStorage.getItem(LS_SIM) || "{}") }; } catch { return def; }
}
function renderSimulace(root) {
  if (!allWeeks().length) { root.innerHTML = `<h1>Simulace</h1>` + emptyState(NO_DATA); return; }
  const s = loadSimSettings();
  root.innerHTML = `<h1>Simulace pravidelného investování</h1>
    <p class="muted">Každý týden v pátek nákup za zavírací cenu výběru. Částka v EUR se směňuje do měny akcie (poplatek za směnu při nákupu i prodeji).
    Pravidla a) a c) potřebují AI kategorii – týdny bez ní se přeskočí.</p>
    <div class="card"><div class="form">
      <label>Částka týdně (€)<input id="s-amount" type="number" min="1" step="1" value="${s.amount}"></label>
      <label>Držení<select id="s-hold"><option value="0">Napořád</option><option value="4">Prodej po 4 týdnech</option><option value="8">Prodej po 8 týdnech</option><option value="12">Prodej po 12 týdnech</option></select></label>
      <label>Poplatek za směnu (%)<input id="s-fee" type="number" min="0" step="0.01" value="${s.fee}"></label>
      <label>Světový ETF<select id="s-world"><option value="VWCE.DE">VWCE (EUR)</option><option value="ACWI">ACWI (USD)</option></select></label>
    </div><div class="tabs-inline">${RULES.map((r) => `<label class="check"><input type="checkbox" value="${r.id}" class="s-rule" ${s.rules.includes(r.id) ? "checked" : ""}>${r.label}</label>`).join("")}</div></div>
    <div class="card" style="margin-top:.75rem"><div class="chart-box"><canvas id="sim-chart"></canvas></div></div>
    <div class="card table-wrap" style="margin-top:.75rem" id="sim-table"></div>`;
  $("#s-hold").value = String(s.hold);
  $("#s-world").value = s.world;
  const update = () => {
    const st = {
      amount: Math.max(1, Number($("#s-amount").value) || 10), hold: Number($("#s-hold").value),
      fee: Math.max(0, Number($("#s-fee").value) || 0), world: $("#s-world").value,
      rules: [...document.querySelectorAll(".s-rule:checked")].map((x) => x.value),
    };
    try { localStorage.setItem(LS_SIM, JSON.stringify(st)); } catch {}
    const res = runSimulation(st).filter((r) => st.rules.includes(r.id));
    destroyCharts();
    if (res.length && res[0].series.length) {
      lineChart($("#sim-chart"), res[0].series.map((x) => x.date), [
        ...res.map((r, i) => ({ label: r.label, data: r.series.map((x) => x.value), borderColor: PALETTE[i % 6], backgroundColor: PALETTE[i % 6], tension: 0.2 })),
        { label: "Investováno (max.)", data: res[0].series.map((x) => Math.max(...res.map((r) => r.series.find((y) => y.date === x.date)?.invested || 0))), borderColor: css("--muted"), borderDash: [6, 4], pointRadius: 0, stepped: true },
      ], { fmt: (v) => fmtEUR(v, 0) });
    }
    $("#sim-table").innerHTML = `<table><tr><th>Pravidlo</th><th class="r">Investováno</th><th class="r">Hodnota</th><th class="r">Výnos</th><th class="r">Nejhorší propad</th><th class="r">Přeskočené týdny</th></tr>
      ${res.map((r) => `<tr><td>${esc(r.label)}</td><td class="r num">${fmtEUR(r.invested)}</td><td class="r num">${fmtEUR(r.value)}</td><td class="r">${pctSpan(r.ret)}</td><td class="r">${pctSpan(r.dd)}</td><td class="r">${r.skipped}</td></tr>`).join("")}
      </table><p class="muted small">Nejhorší propad = největší pokles poměru hodnota / investováno od předchozího maxima. Hodnota je bez poplatku za případný prodej.</p>`;
  };
  root.querySelectorAll("input, select").forEach((el) => el.addEventListener("change", update));
  update();
}

/* ------------------------------------------------------------ stránka: Moje nákupy */
function renderNakupy(root, params) {
  const list = loadPurchases().map(evalPosition);
  const names = new Map(tickerMap());
  allPicks().forEach((p) => names.set(p.ticker, { name: p.name, currency: p.currency }));
  Object.entries(D.prices?.tickers || {}).forEach(([t, x]) => { if (!names.has(t)) names.set(t, { name: x.name, currency: x.currency }); });
  const tickers = [...names.keys()].sort();
  const pre = Object.fromEntries(params);
  root.innerHTML = `<h1>Moje nákupy</h1>
    <div class="card"><h3 style="font-size:1rem">Nový nákup</h3>
    <form id="buy-form" class="form" autocomplete="off">
      <label class="wide ac-wrap">Akcie (ticker nebo název)<input name="ticker" required value="${esc(pre.ticker || "")}" placeholder="např. Nvidia, NVDA, SAP, ČEZ" autocomplete="off" role="combobox" aria-autocomplete="list" aria-controls="ac-list">
        <div class="ac-list" id="ac-list" role="listbox" hidden></div></label>
      <label>Datum<input name="date" type="date" required value="${esc(pre.date || todayIso())}"></label>
      <label>Cena za kus<input name="price" type="number" step="any" min="0" required value="${esc(pre.price || "")}"></label>
      <label>Měna<select name="currency">${Object.keys(CCY_SYM).map((c) => `<option ${c === (pre.ccy || "USD") ? "selected" : ""}>${c}</option>`).join("")}</select></label>
      <label>Zadávám<select name="mode"><option value="eur">Částku v EUR</option><option value="qty">Počet kusů</option></select></label>
      <label>Hodnota<input name="amount" type="number" step="any" min="0" required placeholder="€ nebo kusy"></label>
      <label>Poplatek (€)<input name="fee" type="number" step="any" min="0" value="0"></label>
      <label class="wide">Poznámka<input name="note" maxlength="200"></label>
      <button class="primary" type="submit">Přidat nákup</button>
    </form>
    <p class="muted small" style="margin:0">Akcie, které aplikace zatím nesleduje (třeba starší nákupy), nemají aktuální cenu. Po přidání klikni dole na
      <b>Exportovat</b>, nahraj <code>watchlist.json</code> do složky <code>data/</code> v repu a spusť workflow – od té doby se jejich cena stahuje.</p></div>

    <h2>Otevřené pozice</h2><div id="open-box"></div>
    <h2>Uzavřené pozice</h2><div id="closed-box"></div>

    <h2>Záloha a synchronizace</h2>
    <div class="card"><p class="small muted">Nákupy jsou uložené jen v tomto prohlížeči. Export stáhne zálohu <code>nakupy.json</code> a soubor
      <code>watchlist.json</code> – ten nahraj do repa do složky <code>data/</code>, aby skript sledoval ceny a výsledky i u akcií mimo výběry.</p>
      <div class="tabs-inline"><button id="btn-export">Exportovat</button>
      <label class="check"><span>Importovat zálohu</span><input type="file" id="file-import" accept="application/json,.json"></label></div></div>`;

  const form = $("#buy-form");
  setupTickerSearch(form.ticker, $("#ac-list"), tickers, names);
  form.ticker.addEventListener("change", () => {
    const t = form.ticker.value.trim().toUpperCase();
    form.currency.value = tickerInfo(t).currency;
    const cp = currentPrice(t);
    if (cp && !form.price.value) form.price.value = cp.price;
  });
  if (pre.ticker && !pre.ccy) form.ticker.dispatchEvent(new Event("change"));
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(form));
    const price = Number(fd.price), amount = Number(fd.amount);
    if (!(price > 0) || !(amount > 0)) return alert("Zadej kladnou cenu a hodnotu.");
    let qty = amount;
    if (fd.mode === "eur") {
      const r = rateAt(fd.currency, fd.date);
      if (!r) return alert("Chybí kurz měny – zadej počet kusů.");
      qty = (amount * r) / price;
    }
    const tk = fd.ticker.trim().toUpperCase();
    if (!names.has(tk) && !confirm(`Ticker „${tk}“ v seznamu není. Zkontroluj formát Yahoo (např. NVDA, SAP.DE, CEZ.PR). Přesto přidat?`)) return;
    const all = loadPurchases();
    all.push({ id: Date.now().toString(36), ticker: tk, date: fd.date, price, currency: fd.currency, qty, fee: Number(fd.fee) || 0, note: fd.note || "" });
    savePurchases(all);
    history.replaceState(null, "", "#nakupy");
    route();
  });

  const open = list.filter((p) => !p.sold), closed = list.filter((p) => p.sold);
  $("#open-box").innerHTML = open.length ? `<div class="card table-wrap"><table>
    <tr><th>Akcie</th><th>Datum</th><th class="r">Kusů</th><th class="r">Nákup</th><th class="r">Aktuálně</th><th class="r">Náklad</th><th class="r">Hodnota</th><th class="r">Zisk / ztráta</th><th></th></tr>
    ${open.map((p) => `<tr><td><b>${esc(p.ticker)}</b><br><span class="muted small">${esc(p.note)}</span></td><td class="num">${fmtDate(p.date)}</td>
      <td class="r num">${fmtNum(p.qty, 4)}</td><td class="r num">${fmtMoney(p.price, p.currency)}</td>
      <td class="r num">${p.curPrice != null ? fmtMoney(p.curPrice, p.currency) + `<br><span class="muted small">${fmtDate(p.curDate)}</span>` : '<span class="muted small">cena zatím není –<br>exportuj watchlist</span>'}</td>
      <td class="r num">${fmtEUR(p.costEUR)}</td><td class="r num">${fmtEUR(p.valueEUR)}</td>
      <td class="r num ${cls(p.pnlEUR)}">${fmtEUR(p.pnlEUR)}<br><span class="small">${fmtPct(p.pnlPct)}</span></td>
      <td><button class="small" data-sell="${p.id}">Prodat</button> <button class="small danger" data-del="${p.id}" title="Smazat">✕</button></td></tr>
      <tr id="sell-${p.id}" hidden><td colspan="9"><form class="form sell-form" data-id="${p.id}">
        <label>Datum prodeje<input name="date" type="date" required value="${todayIso()}"></label>
        <label>Cena za kus (${p.currency})<input name="price" type="number" step="any" min="0" required value="${p.curPrice ?? ""}"></label>
        <label>Poplatek (€)<input name="fee" type="number" step="any" min="0" value="0"></label>
        <button class="primary" type="submit">Potvrdit prodej</button></form></td></tr>`).join("")}
    </table></div>` : emptyState("Žádné otevřené pozice.");

  $("#closed-box").innerHTML = closed.length ? `<div class="card table-wrap"><table>
    <tr><th>Akcie</th><th>Nákup</th><th>Prodej</th><th class="r">Kusů</th><th class="r">Náklad</th><th class="r">Výnos z prodeje</th><th class="r">Realizovaný zisk</th><th></th></tr>
    ${closed.map((p) => `<tr><td><b>${esc(p.ticker)}</b><br><span class="muted small">${esc(p.note)}</span></td>
      <td class="num">${fmtDate(p.date)}<br>${fmtMoney(p.price, p.currency)}</td><td class="num">${fmtDate(p.sold.date)}<br>${fmtMoney(p.sold.price, p.currency)}</td>
      <td class="r num">${fmtNum(p.qty, 4)}</td><td class="r num">${fmtEUR(p.costEUR)}</td><td class="r num">${fmtEUR(p.valueEUR)}</td>
      <td class="r num ${cls(p.pnlEUR)}">${fmtEUR(p.pnlEUR)}<br><span class="small">${fmtPct(p.pnlPct)}</span></td>
      <td><button class="small danger" data-del="${p.id}" title="Smazat">✕</button></td></tr>`).join("")}
    </table></div>` : emptyState("Zatím nic prodaného.");

  root.querySelectorAll("[data-sell]").forEach((b) => b.onclick = () => { const r = $(`#sell-${b.dataset.sell}`); r.hidden = !r.hidden; });
  root.querySelectorAll("[data-del]").forEach((b) => b.onclick = () => {
    if (!confirm("Opravdu smazat tento záznam?")) return;
    savePurchases(loadPurchases().filter((p) => p.id !== b.dataset.del)); route();
  });
  root.querySelectorAll(".sell-form").forEach((f) => f.addEventListener("submit", (e) => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(f));
    const all = loadPurchases();
    const p = all.find((x) => x.id === f.dataset.id);
    if (!p || !(Number(fd.price) > 0)) return;
    p.sold = { date: fd.date, price: Number(fd.price), fee: Number(fd.fee) || 0 };
    savePurchases(all); route();
  }));
  $("#btn-export").onclick = exportData;
  $("#file-import").onchange = (e) => importData(e.target.files[0]);
}
/* našeptávač akcií: hledá v tickeru (od začátku) i v názvu (kdekoli), bez ohledu na diakritiku */
const norm = (s) => String(s || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
function setupTickerSearch(input, box, tickers, names) {
  const index = tickers.map((t) => ({ t, name: names.get(t)?.name || t, nt: norm(t), nn: norm(names.get(t)?.name) }));
  let items = [], active = -1;
  const close = () => { box.hidden = true; active = -1; input.setAttribute("aria-expanded", "false"); };
  const choose = (i) => {
    if (!items[i]) return;
    input.value = items[i].t;
    close();
    input.dispatchEvent(new Event("change"));
  };
  const show = () => {
    const q = norm(input.value.trim());
    if (!q) return close();
    const score = (x) => (x.nt === q ? 0 : x.nt.startsWith(q) ? 1 : x.nn.startsWith(q) ? 2 : x.nn.includes(q) ? 3 : 9);
    items = index.map((x) => ({ ...x, s: score(x) })).filter((x) => x.s < 9)
      .sort((a, b) => a.s - b.s || a.t.length - b.t.length || a.t.localeCompare(b.t)).slice(0, 12);
    active = -1;
    if (!items.length) {
      box.innerHTML = `<div class="ac-empty">Nic nenalezeno – zkus ticker ve formátu Yahoo (např. NVDA, SAP.DE, CEZ.PR).</div>`;
    } else {
      box.innerHTML = items.map((x, i) => `<div class="ac-item" role="option" data-i="${i}"><b>${esc(x.t)}</b> <span class="muted">${esc(x.name)}</span></div>`).join("");
    }
    box.hidden = false;
    input.setAttribute("aria-expanded", "true");
  };
  const mark = () => box.querySelectorAll(".ac-item").forEach((el, i) => el.classList.toggle("active", i === active));
  input.addEventListener("input", show);
  input.addEventListener("focus", () => { if (input.value) show(); });
  input.addEventListener("keydown", (e) => {
    if (box.hidden) return;
    if (e.key === "ArrowDown") { active = Math.min(active + 1, items.length - 1); mark(); e.preventDefault(); }
    else if (e.key === "ArrowUp") { active = Math.max(active - 1, 0); mark(); e.preventDefault(); }
    else if (e.key === "Enter" && items.length) { choose(active >= 0 ? active : 0); e.preventDefault(); }
    else if (e.key === "Escape") close();
  });
  box.addEventListener("mousedown", (e) => { const el = e.target.closest(".ac-item"); if (el) { e.preventDefault(); choose(+el.dataset.i); } });
  input.addEventListener("blur", () => setTimeout(close, 100));
}
function download(name, obj) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(obj, null, 1)], { type: "application/json" }));
  a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
function exportData() {
  const list = loadPurchases();
  download("nakupy.json", { app: "propadlici", version: 1, exported: new Date().toISOString(), purchases: list });
  const open = list.filter((p) => !p.sold);
  setTimeout(() => download("watchlist.json", {
    tickers: [...new Set(open.map((p) => p.ticker))].sort(),
    since: list.map((p) => p.date).sort()[0] || null,
    updated: todayIso(),
  }), 400);
}
async function importData(file) {
  if (!file) return;
  try {
    const obj = JSON.parse(await file.text());
    const list = Array.isArray(obj) ? obj : obj.purchases;
    if (!Array.isArray(list) || list.some((p) => !p.ticker || !p.date || !(p.qty > 0) || !(p.price > 0))) throw new Error("neplatný formát");
    if (!confirm(`Načíst ${list.length} záznamů? Současné nákupy v prohlížeči se nahradí.`)) return;
    savePurchases(list); route();
  } catch (e) { alert("Import selhal: " + e.message); }
}

/* ------------------------------------------------------------ router */
const PAGES = { prehled: renderPrehled, historie: renderHistorie, statistika: renderStatistika, simulace: renderSimulace, nakupy: renderNakupy };
function route() {
  const [page0, query] = (location.hash.slice(1) || "prehled").split("?");
  const page = PAGES[page0] ? page0 : "prehled";
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.page === page));
  destroyCharts();
  const root = $("#app");
  try { PAGES[page](root, new URLSearchParams(query || "")); }
  catch (e) { console.error(e); root.innerHTML = emptyState("Při vykreslení stránky nastala chyba: " + esc(e.message)); }
  window.scrollTo(0, 0);
}
$("#modal-close").onclick = () => $("#modal").close();
$("#modal").addEventListener("close", destroyModalChart);
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") $("#modal").close(); });
window.addEventListener("hashchange", route);
loadAll().then(route);
