#!/usr/bin/env python3
"""Propadlíci – analýza jedné akcie na vyžádání (workflow „Analyzuj akcii“).

Použití: python scripts/analyze.py NVDA

Stáhne ceny a zprávy, Claude (model_shrnuti) z nich sestaví tři scénáře a argumenty proti nákupu.
Výsledek se přidá do data/analyses.json (stránka „Moje nákupy“ → Moje analýzy).
"""
from __future__ import annotations

import re
import sys
from datetime import date, timedelta

import yfinance as yf

from common import (AI, DATA, S_STR, S_URLS, ccy_of, download_prices, fetch_news, get_meta, get_profile, keep_urls,
                    load_config, load_json, log, market_of, news_lines, now_iso, price_on, save_json, str_schema)

SYSTEM = """Jsi pečlivý analytik. Dostaneš údaje o jedné akcii (ceny, změny, tržní kapitalizaci, termín výsledků) \
a zprávy za poslední měsíc. Sestav přehled pro drobného investora, který zvažuje nákup:

- "shrnuti": 1–2 věty, co se s akcií poslední dobou děje (jen podle podkladů).
- "scenare.rust": 2–4 body, co podle zpráv mluví pro růst.
- "scenare.pokles": 2–4 body, co podle zpráv mluví pro další pokles.
- "scenare.zavisi_na": 2–4 body, na čem vývoj závisí (události, čísla, rozhodnutí z podkladů).
- "proti": 3–5 nejsilnějších argumentů PROTI nákupu (role ďáblova advokáta), opět jen z podkladů a čísel.
- "zdroje": URL zpráv ze seznamu, ze kterých jsi vycházel.

Každý bod je jedna krátká věta. Když podklady k některé části nic neříkají, napiš to jako jediný bod \
(např. "Ze stažených zpráv nic konkrétního nevyplývá."). Žádné cílové ceny, předpovědi ani doporučení."""

LIST = {"type": "array", "items": S_STR}
SCHEMA = str_schema(shrnuti=S_STR, scenare=str_schema(rust=LIST, pokles=LIST, zavisi_na=LIST), proti=LIST, zdroje=S_URLS)


def pct(a, b):
    return round((a / b - 1) * 100, 2) if a and b else None


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    t = sys.argv[1].strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,14}", t):
        log.error("Neplatný ticker: %r", t)
        return 2
    cfg = load_config()
    meta = load_json(DATA / "meta_cache.json", {})
    known = {r[0]: r for r in load_json(DATA / "tickers.json", {}).get("rows", [])}
    today = date.today()

    bench = cfg.get("benchmark_usa", "SPY") if market_of(t) == "USA" else cfg.get("benchmark_evropa", "^STOXX")
    close, _ = download_prices([t, bench], today - timedelta(days=380), today, cfg)
    if t not in close.columns or close[t].dropna().empty:
        log.error("Pro %s nejsou na Yahoo žádné ceny – zkontroluj ticker (např. SAP.DE, CEZ.PR).", t)
        return 1
    s, b = close[t].dropna(), close[bench] if bench in close.columns else None
    last_d = s.index[-1].date()
    p = float(s.iloc[-1])
    ch = {k: pct(p, price_on(s, last_d - timedelta(days=d), 7)) for k, d in (("1w", 7), ("1m", 30), ("3m", 91), ("1y", 365))}
    bch = {k: pct(price_on(b, last_d), price_on(b, last_d - timedelta(days=d), 7)) if b is not None else None
           for k, d in (("1m", 30), ("3m", 91))}
    hi, lo = float(s.tail(252).max()), float(s.tail(252).min())
    m = get_meta(t, meta)
    get_profile(t, meta)
    name = m.get("name") or (known.get(t) or [t, t])[1]
    ccy = ccy_of(t)
    mc = (m.get("shares") or 0) * p
    try:
        cal = yf.Ticker(t).calendar or {}
        ed = cal.get("Earnings Date") or []
        ed = [d for d in (ed if isinstance(ed, list) else [ed]) if isinstance(d, date) and d >= today]
    except Exception:
        ed = []
    news = fetch_news(t, today - timedelta(days=30), today, limit=25)
    urls = {n["url"] for n in news}

    lines = [f"Dnes je {today}.", f"Akcie: {name} ({t}), sektor {m.get('sector') or 'neuveden'}, odvětví {m.get('industry') or 'neuvedeno'}.",
             f"Poslední cena {p:.2f} {ccy} ({last_d}). Tržní kapitalizace přibližně {mc / 1e9:.1f} mld. {ccy}." if mc else
             f"Poslední cena {p:.2f} {ccy} ({last_d}).",
             f"Změna: týden {ch['1w']} %, měsíc {ch['1m']} %, 3 měsíce {ch['3m']} %, rok {ch['1y']} %.",
             f"Benchmark {bench}: měsíc {bch['1m']} %, 3 měsíce {bch['3m']} %.",
             f"52týdenní maximum {hi:.2f}, minimum {lo:.2f} {ccy} (cena je {pct(p, hi)} % pod maximem).",
             f"Příští výsledky: {ed[0]}" if ed else "Termín příštích výsledků neznámý.",
             "", "Zprávy za poslední měsíc:", *news_lines(news)]

    def check(d):
        if not isinstance(d.get("shrnuti"), str):
            raise ValueError("chybí shrnuti")
        sc = d.get("scenare") or {}
        for k in ("rust", "pokles", "zavisi_na"):
            if not isinstance(sc.get(k), list) or not sc[k]:
                raise ValueError(f"prázdný scénář {k}")
        if not isinstance(d.get("proti"), list) or not d["proti"]:
            raise ValueError("chybí argumenty proti")
        d["zdroje"] = keep_urls(d.get("zdroje"), urls)

    ai = AI(cfg)
    res = ai.json("shrnuti", SYSTEM, "\n".join(lines), SCHEMA, check, label=f"analýza {t}", max_tokens=10000)
    item = {"ticker": t, "name": name, "date": str(today), "created": now_iso(), "price": round(p, 4), "currency": ccy,
            "chg_1w": ch["1w"], "chg_1m": ch["1m"], "chg_3m": ch["3m"], "news_count": len(news),
            "earnings": str(ed[0]) if ed else None,
            **({**res, "ai": "ok"} if res else {"ai": "selhalo", "shrnuti": "AI analýza selhala"})}
    doc = load_json(DATA / "analyses.json", {"items": []})
    doc["items"] = [item] + [x for x in doc.get("items", []) if not (x["ticker"] == t and x["date"] == item["date"])]
    doc["items"] = doc["items"][:40]
    doc["updated"] = now_iso()
    save_json(DATA / "analyses.json", doc)
    save_json(DATA / "meta_cache.json", meta)
    ai.save_usage(f"analyze.py {t}")
    log.info("Analýza %s: %s", t, item.get("ai"))
    return 0 if res else 1


if __name__ == "__main__":
    sys.exit(main())
