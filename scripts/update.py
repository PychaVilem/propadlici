#!/usr/bin/env python3
"""Propadlíci – týdenní aktualizace dat.

Použití:
  python scripts/update.py               # zpracuje poslední uzavřený týden
  python scripts/update.py --backfill 8  # doplní posledních 8 týdnů
  python scripts/update.py --no-ai       # bez volání Claude API
  python scripts/update.py --prices-only # jen ceny portfolia, kurzy a výnosy (bez výběru a bez AI)
"""
from __future__ import annotations

import argparse
import io
import sys
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import yfinance as yf

from common import (AI, DATA, CACHE, S_STR, S_URLS, ccy_of, download_prices, fetch_news, fill_sector, fx_history, get_meta, nasdaq_sectors,
                    get_profile, http_get, keep_urls, last_completed_friday, load_config, load_json,
                    load_portfolio, log, market_cap_usd, market_of, news_lines, now_iso, price_on, r2,
                    save_json, save_portfolio, str_schema, suffix, to_usd)
import features


# ---------------------------------------------------------------- universe
BAD_NAME = ("warrant", "preferred", " unit", "units", " right", "rights", " notes", "debenture",
            " etf", " etn", " fund", "depositary share", "%", "subordinated", "trust preferred",
            "acquisition corp", "beneficial interest")


def us_universe() -> dict[str, dict]:
    cache = CACHE / f"us_universe_{date.today()}.json"
    if cache.exists():
        return load_json(cache, {})
    out: dict[str, dict] = {}
    t1 = http_get("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt").text
    df = pd.read_csv(io.StringIO(t1), sep="|", dtype=str).iloc[:-1]
    df = df[(df["ETF"] == "N") & (df["Test Issue"] == "N")]
    for _, r in df.iterrows():
        out[r["Symbol"]] = {"name": r["Security Name"], "exchange": "NASDAQ"}
    t2 = http_get("https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt").text
    df = pd.read_csv(io.StringIO(t2), sep="|", dtype=str).iloc[:-1]
    df = df[(df["ETF"] == "N") & (df["Test Issue"] == "N") & (df["Exchange"].isin(["N", "A"]))]
    for _, r in df.iterrows():
        out[r["ACT Symbol"]] = {"name": r["Security Name"],
                                "exchange": "NYSE" if r["Exchange"] == "N" else "NYSE American"}
    res = {}
    for sym, info in out.items():
        if not isinstance(sym, str) or not sym or "$" in sym:
            continue
        name = str(info["name"]).lower()
        if any(b in name for b in BAD_NAME) and "american depositary" not in name:
            continue
        # třídy akcií BRK.B -> BRK-B; tečky s jinými příponami (warranty .W, units .U) vynech
        if "." in sym:
            base, cls = sym.split(".", 1)
            if cls not in ("A", "B", "C"):
                continue
            sym = f"{base}-{cls}"
        clean = info["name"].split(" - ")[0].replace(" Common Stock", "").replace(" Class A", "").strip()
        res[sym] = {"name": clean, "exchange": info["exchange"]}
    save_json(cache, res)
    log.info("USA univerzum: %d tickerů", len(res))
    return res


def eu_universe() -> dict[str, dict]:
    df = pd.read_csv(DATA / "universe_eu.csv", dtype=str, comment="#", keep_default_na=False)
    return {r["ticker"].strip(): {"name": (r.get("name") or "").strip() or None, "exchange": r["exchange"].strip()}
            for _, r in df.iterrows() if isinstance(r["ticker"], str)}


def write_ticker_list(universe: dict, meta: dict):
    """data/tickers.json – všechny akcie z univerza pro našeptávání ve formuláři nákupu."""
    rows = []
    for t, u in sorted(universe.items()):
        name = meta.get(t, {}).get("name") or u.get("name") or t
        rows.append([t, name, ccy_of(t), u.get("exchange") or ""])
    save_json(DATA / "tickers.json", {"updated": str(date.today()),
                                      "fields": ["ticker", "name", "currency", "exchange"], "rows": rows})


# ---------------------------------------------------------------- selection
def select_week(F: date, close: pd.DataFrame, vol: pd.DataFrame, universe: dict, meta: dict,
                fx_now: dict, cfg: dict) -> tuple[list[dict], list[dict]]:
    P = F - timedelta(days=7)
    tsF, tsP = pd.Timestamp(F), pd.Timestamp(P)
    win_f = close[(close.index <= tsF) & (close.index > tsF - pd.Timedelta(days=5))]
    win_p = close[(close.index <= tsP) & (close.index > tsP - pd.Timedelta(days=5))]
    if win_f.empty or win_p.empty:
        log.warning("Týden %s: chybí ceny", F)
        return [], []
    c1 = win_f.ffill().iloc[-1]
    c0 = win_p.ffill().iloc[-1]
    chg = (c1 / c0 - 1).dropna()
    chg = chg[(chg > -0.97) & (chg < 5)]  # zjevné chyby dat

    # průměrný denní objem v USD za 20 obchodních dní do pátku
    dv = (close.loc[:tsF].tail(20) * vol.loc[:tsF].tail(20)).mean()
    min_dv = cfg["min_prumerny_denni_objem_usd"]
    ok = []
    for t in chg.index:
        v = dv.get(t)
        if v is None or pd.isna(v):
            continue
        if to_usd(float(v), ccy_of(t), fx_now) >= min_dv:
            ok.append(t)
    chg = chg[ok]
    log.info("Týden %s: %d akcií po filtru objemu", F, len(chg))

    def pick(sorted_tickers, n):
        res, checked = [], 0
        for t in sorted_tickers:
            if len(res) >= n or checked > 150:
                break
            checked += 1
            m = get_meta(t, meta)
            mc = market_cap_usd(t, m, float(c1[t]), fx_now)
            if mc is None or mc < cfg["min_trzni_kapitalizace_usd"]:
                continue
            m = get_profile(t, meta)
            if suffix(t) == "":
                fill_sector(t, meta, nasdaq_sectors())
            u = universe.get(t, {})
            nm = (m.get("name") or u.get("name") or t).lower()
            if any((r["name"] or "").lower() == nm for r in res):
                continue  # jiná třída akcií téže firmy (např. CENT / CENTA)
            res.append({
                "ticker": t,
                "name": m.get("name") or u.get("name") or t,
                "market": market_of(t),
                "exchange": u.get("exchange") or m.get("exchange"),
                "sector": m.get("sector") or "Neuvedeno",
                "change_pct": round(float(chg[t]) * 100, 2),
                "price_at_pick": round(float(c1[t]), 4),
                "currency": ccy_of(t),
                "market_cap_usd": round(mc),
                "duvod": None, "zdroje": [], "ai": "neprobehlo",
                "history": [], "returns": {}, "bench_returns": {}, "verdict": "ceka",
            })
        return res

    losers = pick(chg.sort_values().index, cfg["pocet_propadu"])
    gainers = pick(chg.sort_values(ascending=False).index, cfg["pocet_rustu"])
    for x in losers:
        x["kategorie"] = None
    for x in gainers:
        x["typ"] = None
    return losers, gainers


# ---------------------------------------------------------------- AI: důvod pohybu
SYSTEM_LOSER = """Jsi pečlivý finanční analytik. Dostaneš akcii, která za poslední týden výrazně klesla, \
a seznam titulků zpráv, které k ní skript stáhl. Úkolem je česky a stručně vysvětlit, PROČ klesla, \
a zařadit propad do kategorie:

- "zelena": padá celé odvětví nebo trh, firma sama nic špatného neoznámila; nebo firma splnila \
očekávání a akcie přesto spadla (např. vybírání zisků, příliš vysoká očekávání).
- "zluta": smíšené zprávy, nejasná nebo nejednoznačná příčina.
- "cervena": firma má skutečný problém – snížený výhled, účetní problémy, vyšetřování, odchod CEO, \
ztráta velkého zákazníka, nedostatek peněz, vydání nových akcií (ředění) apod.

Pravidla:
- Pokud ze zpráv důvod nevyplývá (nebo zprávy chybí), dej "zluta" a napiš to výslovně \
(např. "Ze stažených zpráv důvod propadu nevyplývá.").
- "duvod" má 1–2 věty česky, první věta sama o sobě shrnuje hlavní příčinu.
- "zdroje" obsahuje jen URL článků ze seznamu, ze kterých jsi skutečně vycházel (může být prázdné)."""

SYSTEM_GAINER = """Jsi pečlivý finanční analytik. Dostaneš akcii, která za poslední týden výrazně vzrostla, \
a seznam titulků zpráv, které k ní skript stáhl. Úkolem je česky a stručně vysvětlit, PROČ vzrostla, \
a určit typ růstu:

- "vysledky": hospodářské výsledky nebo zvýšený výhled
- "zpravy_firmy": jiná zpráva firmy (nový produkt, zakázka, schválení, partnerství, buyback…)
- "odvetvi_trh": roste celé odvětví nebo trh, firma sama nic zásadního neoznámila
- "prevzeti": převzetí, fúze, nabídka na odkup nebo spekulace o ní podložená zprávou
- "spekulace": spekulativní pohyb (meme, short squeeze, fámy, krypto apod.)
- "nejasne": ze zpráv důvod nevyplývá

Pravidla:
- Pokud ze zpráv důvod nevyplývá (nebo zprávy chybí), dej "nejasne" a napiš to výslovně.
- "duvod" má 1–2 věty česky, první věta sama o sobě shrnuje hlavní příčinu.
- "zdroje" obsahuje jen URL článků ze seznamu, ze kterých jsi skutečně vycházel (může být prázdné)."""

KATEGORIE = ["zelena", "zluta", "cervena"]
TYPY = ["vysledky", "zpravy_firmy", "odvetvi_trh", "prevzeti", "spekulace", "nejasne"]


def analyze_move(ai: AI, stock: dict, kind: str, news: list[dict]) -> dict | None:
    field, enum = ("kategorie", KATEGORIE) if kind == "loser" else ("typ", TYPY)
    smer = "klesla" if kind == "loser" else "vzrostla"
    lines = [f"Akcie: {stock['name']} ({stock['ticker']}), burza {stock.get('exchange')}, sektor {stock.get('sector')}.",
             f"Za týden {smer} o {abs(stock['change_pct']):.1f} %.", "", "Zprávy:", *news_lines(news)]
    urls = {n["url"] for n in news}
    schema = str_schema(duvod=S_STR, zdroje=S_URLS, **{field: {"type": "string", "enum": enum}})

    def check(d):
        if not isinstance(d.get("duvod"), str) or not d["duvod"].strip():
            raise ValueError("chybí duvod")
        if d.get(field) not in enum:
            raise ValueError(f"neplatné {field}")
        d["zdroje"] = keep_urls(d.get("zdroje"), urls)

    return ai.json("klasifikace", SYSTEM_LOSER if kind == "loser" else SYSTEM_GAINER, "\n".join(lines), schema,
                   check, label=stock["ticker"])


def week_summary(ai: AI, market: dict, week: dict) -> str | None:
    lines = ["Týdenní změny indexů:"]
    lines += [f"- {i['name']}: {i['change_pct']:+.2f} %" for i in market.get("indices", []) if i.get("change_pct") is not None]
    lines.append("Sektory USA:")
    lines += [f"- {s['name']}: {s['change_pct']:+.2f} %" for s in market.get("sectors", []) if s.get("change_pct") is not None]
    for label, key in (("Největší propady", "losers"), ("Největší růsty", "gainers")):
        lines.append(f"{label}:")
        for s in week.get(key, []):
            lines.append(f"- {s['name']} ({s['ticker']}) {s['change_pct']:+.1f} %: {s.get('duvod') or 'důvod nezjištěn'}")
    system = "Jsi finanční novinář. Napiš 3–4 věty, co tento týden hýbalo trhy. Bez nadpisu, bez odrážek."
    d = ai.json("klasifikace", system, "\n".join(lines), str_schema(text=S_STR), features.need_text("text"),
                label="shrnutí týdne")
    return d["text"].strip() if d else None


# ---------------------------------------------------------------- history & verdicts
HORIZONS = {"1w": 1, "2w": 2, "4w": 4, "8w": 8, "12w": 12}


def update_stock_history(s: dict, F: date, last: date, series: pd.Series | None, bench: pd.Series | None):
    if series is None:
        return
    hist = {h["date"]: h["price"] for h in s.get("history", [])}
    hist[str(F)] = s["price_at_pick"]
    d = F + timedelta(days=7)
    while d <= last:
        p = price_on(series, d)
        if p is not None:
            hist[str(d)] = round(p, 4)
        d += timedelta(days=7)
    s["history"] = [{"date": k, "price": v} for k, v in sorted(hist.items())]
    b0 = price_on(bench, F) if bench is not None else None
    for key, k in HORIZONS.items():
        dk = F + timedelta(days=7 * k)
        if dk > last:
            continue
        p = hist.get(str(dk))
        if p is not None:
            s["returns"][key] = round((p / s["price_at_pick"] - 1) * 100, 2)
        bk = price_on(bench, dk) if bench is not None else None
        if b0 and bk:
            s["bench_returns"][key] = round((bk / b0 - 1) * 100, 2)
    if "4w" in s["returns"] and "4w" in s["bench_returns"]:
        s["verdict"] = "ano" if s["returns"]["4w"] > s["bench_returns"]["4w"] else "ne"
    else:
        s["verdict"] = "ceka"


def weekly_change(series: pd.Series | None, F: date):
    a, b = price_on(series, F), price_on(series, F - timedelta(days=7))
    return round((a / b - 1) * 100, 2) if a and b else None


# ---------------------------------------------------------------- portfolio
def fill_purchase_prices(portfolio: list[dict], col, fx) -> bool:
    """Nákupy bez ceny: doplní zavírací cenu v den nákupu (a počet kusů, pokud byla zadána částka v EUR)."""
    changed = False
    for p in portfolio:
        if p.get("price"):
            continue
        ser = col(p["ticker"])
        price = price_on(ser, date.fromisoformat(p["date"]), 6) if ser is not None else None
        if not price:
            continue
        p["price"] = round(price, 4)
        p["price_auto"] = True
        if not p.get("qty") and p.get("amount_eur"):
            ccy = p.get("currency") or ccy_of(p["ticker"])
            rate = price_on(fx[ccy], date.fromisoformat(p["date"]), 10) if ccy in fx.columns else None
            if rate:
                p["qty"] = round(p["amount_eur"] * rate / price, 6)
        p["upd"] = now_iso()
        changed = True
        log.info("Portfolio: %s %s doplněna cena %.4f", p["ticker"], p["date"], price)
    return changed


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", type=int, default=0, help="doplnit posledních N týdnů")
    ap.add_argument("--no-ai", action="store_true")
    ap.add_argument("--force", action="store_true", help="přepočítat výběr i u existujících týdnů")
    ap.add_argument("--prices-only", action="store_true", help="jen ceny, kurzy a výnosy – bez výběru a bez AI")
    args = ap.parse_args()

    cfg = load_config()
    weeks_doc = load_json(DATA / "weeks.json", {"weeks": []})
    weeks = {w["date"]: w for w in weeks_doc.get("weeks", [])}
    meta = load_json(DATA / "meta_cache.json", {})
    portfolio = load_portfolio()
    watch = load_json(DATA / "watchlist.json", {"tickers": []})  # starší formát, stále podporovaný
    ai = AI(cfg, not args.no_ai and not args.prices_only)

    last = last_completed_friday()
    n = max(args.backfill, 1)
    targets = [last - timedelta(days=7 * i) for i in range(n)]
    todo = [] if args.prices_only else sorted(F for F in targets if args.force or str(F) not in weeks)
    log.info("Poslední uzavřený pátek: %s, ke zpracování: %s", last, [str(t) for t in todo])

    port_tickers = {p["ticker"] for p in portfolio} | set(watch.get("tickers", []))
    port_dates = [date.fromisoformat(p["date"]) for p in portfolio if p.get("date")]
    if watch.get("since"):
        port_dates.append(date.fromisoformat(watch["since"]))
    port_since = min(port_dates) if port_dates else None

    # FX – potřeba pro filtry i frontend
    earliest_needed = min([last - timedelta(days=7 * 14)] + [date.fromisoformat(d) for d in weeks]
                          + ([port_since] if port_since else []) + todo)
    fx = fx_history(earliest_needed - timedelta(days=10), date.today(), cfg)
    fx_now = {c: float(fx[c].dropna().iloc[-1]) for c in fx.columns}

    # 1–2) výběr propadů a růstů
    full_close = None
    if not args.prices_only:
        universe = {**us_universe(), **eu_universe()}
        write_ticker_list(universe, meta)
        if todo:
            start = min(todo) - timedelta(days=7 + 40)
            full_close, vol = download_prices(list(universe), start, last, cfg)
            log.info("Staženo cen: %d tickerů", full_close.shape[1])
            for F in todo:
                losers, gainers = select_week(F, full_close, vol, universe, meta, fx_now, cfg)
                if not losers and not gainers:
                    continue
                weeks[str(F)] = {"date": str(F), "losers": losers, "gainers": gainers}
                save_json(DATA / "meta_cache.json", meta)

    # 3–4) zprávy + AI pro poslední týdny
    ai_from = last - timedelta(days=7 * (int(cfg.get("ai_tydny_zpet", 2)) - 1))
    if ai.client:
        for wd, w in weeks.items():
            F = date.fromisoformat(wd)
            if F < ai_from:
                continue
            for kind, key, field in (("loser", "losers", "kategorie"), ("gainer", "gainers", "typ")):
                for s in w[key]:
                    if s.get("ai") in ("ok", "selhalo"):
                        continue
                    news = fetch_news(s["ticker"], F - timedelta(days=7), F)
                    res = analyze_move(ai, s, kind, news)
                    if res:
                        s.update({"duvod": res["duvod"], "zdroje": res["zdroje"], field: res[field], "ai": "ok"})
                    else:
                        s.update({"duvod": "AI analýza selhala", "zdroje": [],
                                  field: "zluta" if kind == "loser" else "nejasne", "ai": "selhalo"})
                    log.info("AI %s %s: %s", s["ticker"], s.get(field), (s["duvod"] or "")[:80])

    # 5–6) historie a verdikty – stáhnout ceny sledovaných tickerů (výběry + portfolio)
    picks = [(date.fromisoformat(w["date"]), s) for w in weeks.values() for s in w["losers"] + w["gainers"]]
    tracked = {s["ticker"] for _, s in picks} | port_tickers
    benches = {cfg.get("benchmark_usa", "SPY"), cfg.get("benchmark_evropa", "^STOXX")}
    heat = set(cfg.get("heatmapa", []))
    extra = set(cfg.get("indexy", {})) | set(cfg.get("sektory_usa", {})) | set(cfg.get("svetovy_etf", [])) | benches | heat
    first = min([F for F, _ in picks] + [last - timedelta(days=7 * 13)] + ([port_since] if port_since else []))
    tclose, _ = download_prices(sorted(tracked | extra), first - timedelta(days=14), date.today(), cfg)

    def col(t):
        return tclose[t] if t in tclose.columns and not tclose[t].dropna().empty else None

    for F, s in picks:
        b = cfg["benchmark_usa"] if s["market"] == "USA" else cfg["benchmark_evropa"]
        s["bench"] = b
        update_stock_history(s, F, last, col(s["ticker"]), col(b))

    # portfolio: doplnit chybějící nákupní ceny z historie
    if fill_purchase_prices(portfolio, col, fx):
        save_portfolio(portfolio)

    updated = now_iso()
    weeks_doc = {"updated": updated, "last_friday": str(last),
                 "weeks": sorted(weeks.values(), key=lambda w: w["date"], reverse=True)}

    # týdenní ceny pro frontend (portfolio, simulace) + denní ceny pozic od data nákupu
    fridays = []
    d = first
    while d.weekday() != 4:
        d += timedelta(days=1)
    while d <= last:
        fridays.append(d)
        d += timedelta(days=7)
    names = {r[0]: r[1] for r in load_json(DATA / "tickers.json", {}).get("rows", [])}
    names.update({s["ticker"]: s["name"] for _, s in picks})
    prices = {"updated": updated, "dates": [str(f) for f in fridays], "tickers": {}, "daily": {}, "missing": []}
    for t in sorted(tracked | set(cfg.get("svetovy_etf", [])) | benches):
        ser = col(t)
        if ser is None:
            if t in port_tickers:
                prices["missing"].append(t)
            continue
        last_valid = ser.dropna()
        prices["tickers"][t] = {
            "name": names.get(t) or meta.get(t, {}).get("name") or t,
            "currency": "EUR" if t.startswith("^STOXX") else ccy_of(t),
            "closes": [r2(price_on(ser, f)) for f in fridays],
            "last_price": r2(last_valid.iloc[-1]),
            "last_date": str(last_valid.index[-1].date()),
        }
    for t in sorted(port_tickers):
        ser = col(t)
        if ser is None:
            continue
        starts = [date.fromisoformat(p["date"]) for p in portfolio if p["ticker"] == t and p.get("date")]
        since = (min(starts) if starts else port_since or last) - timedelta(days=10)
        s = ser.loc[pd.Timestamp(since):].dropna()
        prices["daily"][t] = {"dates": [str(x.date()) for x in s.index], "closes": [r2(v) for v in s.values]}
    save_json(DATA / "prices.json", prices)

    # 10) kurzy
    fxw = {"updated": updated, "base": "EUR", "note": "Kolik jednotek měny dostanu za 1 EUR",
           "rates": {c: round(v, 6) for c, v in fx_now.items()},
           "history": {"dates": [str(f) for f in fridays],
                       **{c: [r2(price_on(fx[c], f, 10), 6) for f in fridays] for c in fx.columns}}}
    save_json(DATA / "fx.json", fxw)

    # 7–8) přehled trhu
    market = load_json(DATA / "market.json", {})
    prev_idx = {i["ticker"]: i for i in market.get("indices", [])} if market.get("week") == str(last - timedelta(days=7)) else {}
    if market.get("week") != str(last):
        market["prev_indices"] = market.get("indices", [])
    market.update({
        "updated": updated,
        "week": str(last),
        "indices": [{"ticker": t, "name": nm, "change_pct": weekly_change(col(t), last),
                     "close": r2(price_on(col(t), last), 2)} for t, nm in cfg["indexy"].items()],
        "sectors": [{"ticker": t, "name": nm, "change_pct": weekly_change(col(t), last)}
                    for t, nm in cfg["sektory_usa"].items()],
    })
    # Yahoo u některých indexů (PX) nemá historii – dopočti z hodnoty uložené minulý týden
    prev_idx = prev_idx or {i["ticker"]: i for i in market.get("prev_indices", [])}
    for i in market["indices"]:
        p = prev_idx.get(i["ticker"], {}).get("close")
        if i["change_pct"] is None and p and i["close"]:
            i["change_pct"] = round((i["close"] / p - 1) * 100, 2)
    market["heatmap"] = features.heatmap(cfg, col, last, meta, fx_now)
    cur = weeks.get(str(last))
    if ai.client and cur and (market.get("summary_week") != str(last) or not market.get("summary")):
        txt = week_summary(ai, market, cur)
        market["summary"] = txt or "AI shrnutí týdne selhalo."
        market["summary_week"] = str(last)
    elif market.get("summary_week") != str(last) and not args.prices_only:
        market["summary"] = None
    save_json(DATA / "market.json", market)

    # 9) kalendář výsledků (+ katalyzátory ze zpráv)
    recent = {s["ticker"] for F, s in picks if F > last - timedelta(days=28)}
    open_tickers = {p["ticker"] for p in portfolio if not p.get("sold")} | set(watch.get("tickers", []))
    calendar = load_json(DATA / "calendar.json", {})
    # když Yahoo termín nevrátí (rate-limit), použij poslední známý budoucí termín
    prev_earn = {e["ticker"]: e for e in calendar.get("events", [])
                 if e.get("type", "vysledky") == "vysledky" and e.get("date", "") >= str(date.today())}
    events = []
    for t in sorted(recent | open_tickers):
        try:
            c = yf.Ticker(t).calendar or {}
            dates = c.get("Earnings Date") or []
            dates = dates if isinstance(dates, list) else [dates]
        except Exception:
            dates = []
        future = sorted(d for d in dates if isinstance(d, date) and d >= date.today())
        if future or t in prev_earn:
            events.append({"ticker": t, "name": names.get(t) or meta.get(t, {}).get("name") or t,
                           "date": str(future[0]) if future else prev_earn[t]["date"], "type": "vysledky",
                           "title": "Hospodářské výsledky", "source": "pozice" if t in open_tickers else "výběr", "url": None})
    # katalyzátory ze zpráv z minulého běhu zůstávají (týdenní běh je přepočítá)
    events += [e for e in calendar.get("events", []) if e.get("type") == "udalost" and e.get("date", "") >= str(date.today())]
    calendar.update({"updated": updated, "events": sorted(events, key=lambda e: e["date"])})

    if not args.prices_only:
        features.run_weekly(ai, cfg, weeks, portfolio, calendar, market, prices, fx, col, last, open_tickers,
                            recent, names, meta)
    save_json(DATA / "calendar.json", calendar)
    save_json(DATA / "weeks.json", weeks_doc)
    save_json(DATA / "meta_cache.json", meta)
    ai.save_usage("update.py --prices-only" if args.prices_only else "update.py")
    log.info("Hotovo. Týdnů: %d, pozic v portfoliu: %d", len(weeks), len(portfolio))


if __name__ == "__main__":
    sys.exit(main())
