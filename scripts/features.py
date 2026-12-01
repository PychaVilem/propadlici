"""Propadlíci – rozšíření týdenní aktualizace.

- podobné případy z minulosti (k nejbližších sousedů, počítá Python, AI jen 1–2 věty vysvětlení)
- nadcházející události (katalyzátory) ze zpráv
- kontrola důvodu nákupu
- týdenní osobní report + „Co si zaslouží pozornost“
- data pro heatmapu trhu
"""
from __future__ import annotations

import math
import re
from datetime import date, timedelta

from common import (AI, DATA, S_STR, S_URLS, ccy_of, fetch_news, fill_sector, get_meta, get_profile, keep_urls,
                    load_json, log, market_cap_usd, nasdaq_sectors, news_lines, now_iso, price_on, save_json, str_schema)


def need_text(*fields):
    def check(d):
        for f in fields:
            if not isinstance(d.get(f), str) or not d[f].strip():
                raise ValueError(f"prázdné pole {f}")
    return check


def fp(x, d=1):
    return "?" if x is None else f"{x:+.{d}f} %"


# ---------------------------------------------------------------- heatmapa
def heatmap(cfg, col, last, meta, fx_now) -> list[dict]:
    """Dlaždice největších firem: velikost = tržní kapitalizace, barva = týdenní změna."""
    out = []
    names = {r[0]: r[1] for r in load_json(DATA / "tickers.json", {}).get("rows", [])}
    nasdaq = nasdaq_sectors()
    for t in cfg.get("heatmapa", []):
        ser = col(t)
        p1, p0 = price_on(ser, last), price_on(ser, last - timedelta(days=7))
        if not p1:
            continue
        m = get_meta(t, meta)
        mc = market_cap_usd(t, m, p1, fx_now)
        if not mc:
            continue
        get_profile(t, meta)
        fill_sector(t, meta, nasdaq)
        out.append({"ticker": t, "name": m.get("name") or names.get(t) or t, "sector": m.get("sector") or "Ostatní",
                    "mc_bn": round(mc / 1e9, 1), "chg": round((p1 / p0 - 1) * 100, 2) if p0 else None})
    return sorted(out, key=lambda x: -x["mc_bn"])


# ---------------------------------------------------------------- podobné případy (kNN)
W_SECTOR, W_COLOR, W_CHG, W_SIZE, W_MARKET = 1.5, 1.0, 1.0, 0.7, 0.3


def case_pool(weeks: dict) -> list[dict]:
    """Uzavřené případy (známý výnos po 4 týdnech) z backtestu a z historie výběrů."""
    pool = []
    bt = load_json(DATA / "backtest_cases.json", {})
    f = bt.get("fields", [])
    for r in bt.get("rows", []):
        x = dict(zip(f, r))
        if x.get("r4") is None:
            continue
        pool.append({"src": "backtest", "date": x["date"], "ticker": x["ticker"], "name": x.get("name") or x["ticker"],
                     "sector": x.get("sector") or "Neuvedeno", "market": x.get("market"), "chg": x["chg"],
                     "mc_bn": x.get("mc_bn"), "kategorie": None, "duvod": None,
                     "r1": x.get("r1"), "r4": x.get("r4"), "r12": x.get("r12"), "b4": x.get("b4")})
    for w in weeks.values():
        for s in w["losers"]:
            r = s.get("returns", {})
            if r.get("4w") is None:
                continue
            pool.append({"src": "vyber", "date": w["date"], "ticker": s["ticker"], "name": s["name"],
                         "sector": s.get("sector") or "Neuvedeno", "market": s.get("market"), "chg": s["change_pct"],
                         "mc_bn": (s.get("market_cap_usd") or 0) / 1e9 or None, "kategorie": s.get("kategorie"),
                         "duvod": s.get("duvod") if s.get("ai") == "ok" else None,
                         "r1": r.get("1w"), "r4": r.get("4w"), "r12": r.get("12w"), "b4": s.get("bench_returns", {}).get("4w")})
    return pool


def distance(s: dict, c: dict) -> float:
    d = abs(s["change_pct"] - c["chg"]) / 5 * W_CHG
    if (s.get("sector") or "Neuvedeno") != c["sector"] or c["sector"] == "Neuvedeno":
        d += W_SECTOR
    if s.get("kategorie") and c.get("kategorie") and s["kategorie"] != c["kategorie"]:
        d += W_COLOR
    mc = (s.get("market_cap_usd") or 0) / 1e9
    if mc and c.get("mc_bn"):
        d += abs(math.log10(mc) - math.log10(c["mc_bn"])) / math.log10(5) * W_SIZE
    else:
        d += W_SIZE
    if s.get("market") != c.get("market"):
        d += W_MARKET
    return d


def find_similar(s: dict, week: str, pool: list[dict], k: int = 10) -> dict | None:
    limit = str(date.fromisoformat(week) - timedelta(days=28))  # jen případy s už známým výnosem po 4 týdnech
    cands = [c for c in pool if c["date"] <= limit and abs(c["chg"] - s["change_pct"]) <= 5
             and not (c["ticker"] == s["ticker"] and c["date"] == week)]
    if not cands:
        return None
    best = sorted(cands, key=lambda c: distance(s, c))[:k]
    r4 = [c["r4"] for c in best]
    beat = [c for c in best if c.get("b4") is not None]
    avg = lambda xs: round(sum(xs) / len(xs), 2) if xs else None
    cases = [{key: c.get(key) for key in ("src", "date", "ticker", "name", "sector", "chg", "mc_bn", "kategorie",
                                          "r1", "r4", "r12", "b4")} | {"dist": round(distance(s, c), 2)} for c in best]
    return {"n": len(best), "up4": sum(1 for x in r4 if x > 0), "avg4": avg(r4),
            "avg1": avg([c["r1"] for c in best if c.get("r1") is not None]),
            "avg12": avg([c["r12"] for c in best if c.get("r12") is not None]),
            "beat4": sum(1 for c in beat if c["r4"] > c["b4"]), "n_beat": len(beat),
            "cases": cases, "_duvody": [c["duvod"] for c in best if c.get("duvod")]}


SYSTEM_SIMILAR = """Jsi pečlivý analytik. Dostaneš aktuální propad akcie a seznam nejpodobnějších případů z minulosti \
(vybraných výpočtem podle sektoru, velikosti propadu, barvy a velikosti firmy) s jejich výnosy. \
Napiš 1–2 věty česky, co z těchto čísel vyplývá (např. jak často se podobné propady do 4 týdnů vrátily nahoru \
a jak velký byl rozptyl). Vycházej jen z předaných čísel a důvodů. Zmiň, pokud je případů málo nebo jsou si \
podobné jen částečně. Žádná předpověď pro tuto akcii, žádné doporučení."""


def similar_text(ai: AI, s: dict, sim: dict) -> str | None:
    lines = [f"Aktuální propad: {s['name']} ({s['ticker']}), sektor {s.get('sector')}, {fp(s['change_pct'])} za týden, "
             f"tržní kapitalizace {round((s.get('market_cap_usd') or 0) / 1e9, 1)} mld. USD, barva {s.get('kategorie') or 'neurčena'}.",
             f"Důvod podle zpráv: {s.get('duvod') or 'nezjištěn'}", "",
             f"Podobné případy ({sim['n']}): po 4 týdnech nahoře {sim['up4']}×, průměr {fp(sim['avg4'])}, "
             f"průměr po 1 týdnu {fp(sim['avg1'])}, po 12 týdnech {fp(sim['avg12'])}, "
             f"lepší než index {sim['beat4']} z {sim['n_beat']}."]
    for c in sim["cases"]:
        lines.append(f"- {c['date']} {c['name']} ({c['ticker']}), {c['sector']}, propad {fp(c['chg'])}, "
                     f"{c.get('mc_bn') or '?'} mld. USD, barva {c.get('kategorie') or '–'}: "
                     f"+1 t. {fp(c.get('r1'))}, +4 t. {fp(c.get('r4'))}, +12 t. {fp(c.get('r12'))}")
    if sim["_duvody"]:
        lines.append("Důvody některých podobných propadů (podle AI ze zpráv):")
        lines += [f"- {d}" for d in sim["_duvody"][:5]]
    d = ai.json("klasifikace", SYSTEM_SIMILAR, "\n".join(lines), str_schema(text=S_STR), need_text("text"),
                label=f"podobné {s['ticker']}", max_tokens=3000)
    return d["text"].strip() if d else None


def run_similar(ai: AI, weeks: dict, ai_from: date):
    pool = case_pool(weeks)
    log.info("Podobné případy: %d uzavřených případů v databázi", len(pool))
    for wd, w in weeks.items():
        for s in w["losers"]:
            old = s.get("podobne") or {}
            sim = find_similar(s, wd, pool)
            if not sim:
                s["podobne"] = None
                continue
            duvody = sim.pop("_duvody")
            same = [c["ticker"] + c["date"] for c in old.get("cases", [])] == [c["ticker"] + c["date"] for c in sim["cases"]]
            sim["text"], sim["ai"] = (old.get("text"), old.get("ai", "neprobehlo")) if same else (None, "neprobehlo")
            sim["_duvody"] = duvody
            if ai.client and date.fromisoformat(wd) >= ai_from and sim["ai"] != "ok":
                txt = similar_text(ai, s, sim)
                sim["text"], sim["ai"] = (txt, "ok") if txt else ("AI analýza selhala", "selhalo")
            sim.pop("_duvody", None)
            s["podobne"] = sim


# ---------------------------------------------------------------- katalyzátory
SYSTEM_EVENTS = """Dostaneš titulky a souhrny zpráv k jedné firmě a dnešní datum. Vypiš budoucí události \
s konkrétním datem, které ve zprávách SKUTEČNĚ jsou: valná hromada, rozhodnutí regulátora nebo soudu, \
termín převzetí / fúze / nabídky, splatnost dluhu, výplata nebo rozhodný den dividendy, den investorů, \
spuštění produktu apod. Hospodářské výsledky vynech (ty má aplikace z jiného zdroje).

Pravidla:
- Jen události s datem po dnešku, které je ve zprávě uvedené (nebo jednoznačně dopočitatelné). \
Pokud je uveden jen měsíc nebo čtvrtletí, událost vynech.
- "datum" ve formátu YYYY-MM-DD, "nazev" krátce česky (max. 10 slov), "url" = odkaz na zprávu, ze které to máš.
- Když žádná taková událost ve zprávách není, vrať prázdný seznam."""

EVENTS_SCHEMA = str_schema(udalosti={"type": "array", "items": str_schema(datum=S_STR, nazev=S_STR, url=S_STR)})


def run_catalysts(ai: AI, calendar: dict, tickers: set, open_tickers: set, names: dict):
    if not ai.client:
        return
    today = date.today()
    checked = calendar.setdefault("catalysts_checked", {})
    events = [e for e in calendar["events"] if not (e.get("type") == "udalost" and e["ticker"] in tickers
                                                    and checked.get(e["ticker"]) != str(today))]
    for t in sorted(tickers):
        if checked.get(t) == str(today):
            continue
        news = fetch_news(t, today - timedelta(days=21), today, limit=20)
        checked[t] = str(today)
        if not news:
            continue
        urls = {n["url"] for n in news}
        user = "\n".join([f"Dnes je {today}. Firma: {names.get(t) or t} ({t}).", "", "Zprávy:", *news_lines(news)])

        def check(d):
            if not isinstance(d.get("udalosti"), list):
                raise ValueError("udalosti nejsou seznam")

        d = ai.json("klasifikace", SYSTEM_EVENTS, user, EVENTS_SCHEMA, check, label=f"události {t}", max_tokens=3000)
        for u in (d or {}).get("udalosti", []):
            try:
                dt = date.fromisoformat(u["datum"][:10])
            except (ValueError, TypeError, KeyError):
                continue
            if not (today < dt <= today + timedelta(days=180)) or u.get("url") not in urls or not u.get("nazev"):
                continue
            events.append({"ticker": t, "name": names.get(t) or t, "date": str(dt), "type": "udalost",
                           "title": u["nazev"].strip(), "url": u["url"],
                           "source": "pozice" if t in open_tickers else "výběr"})
            log.info("Událost %s %s: %s", t, dt, u["nazev"])
    calendar["events"] = sorted(events, key=lambda e: e["date"])
    calendar["catalysts_checked"] = {k: v for k, v in checked.items() if v >= str(today - timedelta(days=30))}


# ---------------------------------------------------------------- kontrola důvodu nákupu
SYSTEM_REASON = """Investor si koupil akcii z určitého důvodu (1 věta). Dostaneš ten důvod, vývoj ceny \
a nové zprávy k firmě za poslední týden. Posuď, jestli důvod nákupu podle těchto zpráv stále platí:

- "plati": zprávy důvod nezpochybňují (nebo žádné podstatné nové zprávy nejsou),
- "zmena": objevilo se něco, co důvod částečně mění nebo oslabuje a stojí za pozornost,
- "neplati": zprávy důvod nákupu přímo vyvracejí (např. kupoval kvůli převzetí a to padlo).

"veta" = 1 věta česky proč. "zdroje" = jen URL zpráv ze seznamu, ze kterých jsi vycházel. \
Pohyb ceny sám o sobě důvod nevyvrací. Neraď, co dělat s pozicí."""

REASON_SCHEMA = str_schema(stav={"type": "string", "enum": ["plati", "zmena", "neplati"]}, veta=S_STR, zdroje=S_URLS)


def run_reason_checks(ai: AI, portfolio: list[dict], col, last: date) -> dict:
    doc = load_json(DATA / "checks.json", {"positions": {}})
    pos_doc = doc.setdefault("positions", {})
    open_ids = {p.get("id") for p in portfolio if not p.get("sold")}
    for pid in list(pos_doc):
        if pid not in open_ids:
            pos_doc.pop(pid)
    for p in portfolio:
        if p.get("sold") or not p.get("reason") or not p.get("id"):
            continue
        prev = pos_doc.get(p["id"])
        if prev and prev.get("week") == str(last) and prev.get("reason") == p["reason"]:
            continue
        ser = col(p["ticker"])
        now_p, wk_p = price_on(ser, last), price_on(ser, last - timedelta(days=7))
        buy = p.get("price")
        news = fetch_news(p["ticker"], last - timedelta(days=7), date.today())
        if not news:
            res = {"stav": "plati", "veta": "Za poslední týden nebyly nalezeny žádné nové zprávy, důvod nákupu se nemění.",
                   "zdroje": [], "ai": "bez_zprav"}
        elif not ai.client:
            continue
        else:
            urls = {n["url"] for n in news}
            user = "\n".join([
                f"Akcie: {p['ticker']}, koupeno {p['date']} za {buy} {p.get('currency')}.",
                f"Důvod nákupu: {p['reason']}",
                f"Cena za týden: {fp((now_p / wk_p - 1) * 100) if now_p and wk_p else '?'}, "
                f"od nákupu: {fp((now_p / buy - 1) * 100) if now_p and buy else '?'}.",
                f"Minulé hodnocení: {prev['stav']} – {prev['veta']}" if prev else "Minulé hodnocení: žádné.",
                "", "Zprávy za poslední týden:", *news_lines(news)])

            def check(d):
                need_text("veta")(d)
                if d.get("stav") not in ("plati", "zmena", "neplati"):
                    raise ValueError("neplatný stav")
                d["zdroje"] = keep_urls(d.get("zdroje"), urls)

            d = ai.json("klasifikace", SYSTEM_REASON, user, REASON_SCHEMA, check, label=f"důvod {p['ticker']}")
            res = ({**d, "ai": "ok"} if d else
                   {"stav": prev["stav"] if prev else "plati", "veta": "AI analýza selhala", "zdroje": [], "ai": "selhalo"})
        res.update({"ticker": p["ticker"], "week": str(last), "reason": p["reason"], "prev": prev.get("stav") if prev else None})
        pos_doc[p["id"]] = res
        log.info("Důvod %s: %s – %s", p["ticker"], res["stav"], res["veta"][:80])
    doc["updated"] = now_iso()
    save_json(DATA / "checks.json", doc)
    return pos_doc


# ---------------------------------------------------------------- čísla pro report
def portfolio_numbers(portfolio: list[dict], col, fx, last: date) -> dict:
    """Výsledek portfolia za týden (v EUR) a jednotlivé pozice."""
    prev = last - timedelta(days=7)

    def eur(amount, ccy, d):
        if ccy == "EUR":
            return amount
        r = price_on(fx[ccy], d, 10) if ccy in fx.columns else None
        return amount / r if r else None

    rows, v_now, v_prev, cost = [], 0.0, 0.0, 0.0
    for p in portfolio:
        if p.get("sold") or not p.get("price") or not p.get("qty"):
            continue
        ser = col(p["ticker"])
        ccy = p.get("currency") or ccy_of(p["ticker"])
        d0 = date.fromisoformat(p["date"])
        pn = price_on(ser, last)
        if pn is None:
            continue
        pp = price_on(ser, prev) if d0 <= prev else p["price"]
        c = eur(p["qty"] * p["price"], ccy, d0)
        vn, vp = eur(p["qty"] * pn, ccy, last), eur(p["qty"] * (pp or p["price"]), ccy, prev if d0 <= prev else d0)
        if None in (c, vn, vp):
            continue
        c += p.get("fee") or 0
        v_now, v_prev, cost = v_now + vn, v_prev + vp, cost + c
        rows.append({"id": p.get("id"), "ticker": p["ticker"], "week_pct": round((pn / (pp or p["price"]) - 1) * 100, 2),
                     "total_pct": round((vn / c - 1) * 100, 2), "value_eur": round(vn, 2), "pnl_eur": round(vn - c, 2)})
    return {"positions": rows, "value_eur": round(v_now, 2), "week_eur": round(v_now - v_prev, 2),
            "week_pct": round((v_now / v_prev - 1) * 100, 2) if v_prev else None,
            "pnl_eur": round(v_now - cost, 2), "pnl_pct": round((v_now / cost - 1) * 100, 2) if cost else None}


def color_numbers(weeks: dict) -> dict:
    out = {}
    for k in ("zelena", "zluta", "cervena"):
        xs = [s for w in weeks.values() for s in w["losers"] if s.get("kategorie") == k and s.get("returns", {}).get("4w") is not None]
        out[k] = {"n": len(xs), "avg4": round(sum(s["returns"]["4w"] for s in xs) / len(xs), 2) if xs else None,
                  "beat": sum(1 for s in xs if s["returns"]["4w"] > s.get("bench_returns", {}).get("4w", 1e9))}
    return out


def simulation_numbers(weeks: dict, col, fx, cfg: dict, last: date) -> dict:
    """Zjednodušená simulace: každý týden částka do největšího propadu vs. do světového ETF (držet napořád)."""
    amount = float(cfg.get("simulace_castka_eur", 10))
    fee = float(cfg.get("simulace_poplatek_smena_pct", 0.15)) / 100
    etf = (cfg.get("svetovy_etf") or ["VWCE.DE"])[0]

    def rate(ccy, d):
        if ccy == "EUR":
            return 1.0
        return price_on(fx[ccy], d, 10) if ccy in fx.columns else None

    res = {"strategie": [0.0, 0.0], "etf": [0.0, 0.0]}
    for wd in sorted(weeks):
        F = date.fromisoformat(wd)
        L = sorted(weeks[wd]["losers"], key=lambda s: s["change_pct"])[:1]
        for key, t, p0, ccy in ([("strategie", L[0]["ticker"], L[0]["price_at_pick"], L[0]["currency"])] if L else []) + \
                [("etf", etf, price_on(col(etf), F), ccy_of(etf))]:
            r0, r1, p1 = rate(ccy, F), rate(ccy, last), price_on(col(t), last, 10)
            if not (p0 and r0 and r1 and p1):
                continue
            units = amount * (1 - fee) * r0 / p0
            res[key][0] += amount
            res[key][1] += units * p1 / r1
    return {k: {"investovano": round(v[0], 2), "hodnota": round(v[1], 2),
                "vynos_pct": round((v[1] / v[0] - 1) * 100, 2) if v[0] else None} for k, v in res.items()} | {"etf_ticker": etf}


# ---------------------------------------------------------------- týdenní report + pozornost
SYSTEM_REPORT = """Píšeš krátký týdenní osobní report pro drobného investora, který sleduje velké týdenní \
propady akcií. Dostaneš JEN čísla a fakta z jeho aplikace.

"report": max. 6 vět česky, souvislý text bez nadpisu a odrážek. Obsah: výsledek portfolia za týden, \
nejlepší a nejhorší pozice, co ho čeká příští týden (události z podkladů), jak si vedou barvy propadů \
a simulace strategie proti ETF. Když portfolio nemá pozice, napiš to jednou větou.

"pozornost": max. 5 nejdůležitějších položek z celého týdne, které si zaslouží pozornost – přednostně \
jeho pozice se změnou důvodu nákupu (⚠️/❌), blížící se výsledky a události jeho pozic, velké pohyby \
jeho pozic, potom výrazné propady/růsty týdne. Každá položka: "titulek" (max. 8 slov), "text" (1 věta), \
"ticker" (nebo prázdný řetězec), "typ" (duvod | vysledky | udalost | pohyb | trh).

Žádné obecné rady, žádná doporučení k nákupu či prodeji, žádné předpovědi."""

REPORT_SCHEMA = str_schema(
    report=S_STR,
    pozornost={"type": "array", "items": str_schema(
        titulek=S_STR, text=S_STR, ticker=S_STR,
        typ={"type": "string", "enum": ["duvod", "vysledky", "udalost", "pohyb", "trh"]})})


def run_report(ai: AI, cfg, weeks, portfolio, calendar, market, checks, col, fx, last: date):
    doc = load_json(DATA / "reports.json", {"items": []})
    items = [r for r in doc.get("items", []) if r.get("week") != str(last) or r.get("ai") != "ok"]
    if any(r.get("week") == str(last) and r.get("ai") == "ok" for r in doc.get("items", [])) or not ai.client:
        return
    pf = portfolio_numbers(portfolio, col, fx, last)
    colors = color_numbers(weeks)
    sim = simulation_numbers(weeks, col, fx, cfg, last)
    cur = weeks.get(str(last), {"losers": [], "gainers": []})
    today = date.today()
    soon = [e for e in calendar.get("events", []) if today.isoformat() <= e["date"] <= str(today + timedelta(days=14))]
    allowed = {p["ticker"] for p in portfolio} | {s["ticker"] for s in cur["losers"] + cur["gainers"]} | {e["ticker"] for e in soon}

    L = [f"Týden do {last}.", "", "PORTFOLIO (EUR):"]
    if pf["positions"]:
        L.append(f"Hodnota {pf['value_eur']} EUR, za týden {pf['week_eur']:+.2f} EUR ({fp(pf['week_pct'], 2)}), "
                 f"celkem zisk/ztráta {pf['pnl_eur']:+.2f} EUR ({fp(pf['pnl_pct'], 2)}).")
        for r in sorted(pf["positions"], key=lambda r: r["week_pct"]):
            c = checks.get(r["id"]) or {}
            L.append(f"- {r['ticker']}: týden {fp(r['week_pct'])}, od nákupu {fp(r['total_pct'])}, hodnota {r['value_eur']} EUR"
                     + (f"; kontrola důvodu nákupu: {c.get('stav')} ({c.get('veta')})" if c else ""))
    else:
        L.append("Žádné otevřené pozice s cenou.")
    L += ["", "UDÁLOSTI V PŘÍŠTÍCH 14 DNECH (pozice / nedávné výběry):"]
    L += [f"- {e['date']} {e['ticker']} ({e['source']}): {e.get('title') or 'výsledky'}" for e in soon] or ["- žádné"]
    L += ["", "TRH TENTO TÝDEN:"]
    L += [f"- {i['name']}: {fp(i.get('change_pct'), 2)}" for i in market.get("indices", [])]
    L += ["", "NEJVĚTŠÍ PROPADY TÝDNE:"]
    L += [f"- {s['ticker']} {fp(s['change_pct'])} ({s.get('kategorie') or '–'}): {s.get('duvod') or '–'}" for s in cur["losers"][:5]]
    L += ["NEJVĚTŠÍ RŮSTY TÝDNE:"]
    L += [f"- {s['ticker']} {fp(s['change_pct'])}: {s.get('duvod') or '–'}" for s in cur["gainers"][:3]]
    L += ["", "BARVY PROPADŮ (průměrný výnos po 4 týdnech, uzavřené případy):"]
    L += [f"- {k}: n={v['n']}, průměr {fp(v['avg4'])}, lepší než index {v['beat']}×" for k, v in colors.items()]
    L += ["", f"SIMULACE ({cfg.get('simulace_castka_eur', 10)} EUR týdně): největší propad týdne – investováno "
          f"{sim['strategie']['investovano']} EUR, hodnota {sim['strategie']['hodnota']} EUR ({fp(sim['strategie']['vynos_pct'])}); "
          f"ETF {sim['etf_ticker']} – investováno {sim['etf']['investovano']} EUR, hodnota {sim['etf']['hodnota']} EUR "
          f"({fp(sim['etf']['vynos_pct'])})."]

    def check(d):
        need_text("report")(d)
        if len(re.findall(r"[.!?](\s|$)", d["report"].strip())) > 7:
            raise ValueError("report je moc dlouhý")
        if not isinstance(d.get("pozornost"), list):
            raise ValueError("pozornost není seznam")
        d["pozornost"] = [{**x, "ticker": x["ticker"].strip().upper() if x.get("ticker", "").strip().upper() in allowed else ""}
                          for x in d["pozornost"][:5]]

    d = ai.json("shrnuti", SYSTEM_REPORT, "\n".join(L), REPORT_SCHEMA, check, label="týdenní report", max_tokens=8000)
    entry = {"week": str(last), "created": now_iso(), "portfolio": pf, "simulace": sim,
             **({"text": d["report"].strip(), "pozornost": d["pozornost"], "ai": "ok"} if d else
                {"text": "AI analýza selhala", "pozornost": [], "ai": "selhalo"})}
    doc["items"] = sorted(items + [entry], key=lambda r: r["week"], reverse=True)[:104]
    doc["updated"] = now_iso()
    save_json(DATA / "reports.json", doc)
    log.info("Report: %s", entry["text"][:120])


# ---------------------------------------------------------------- vstupní bod z update.py
def run_weekly(ai, cfg, weeks, portfolio, calendar, market, prices, fx, col, last, open_tickers, recent, names, meta):
    ai_from = last - timedelta(days=7 * (int(cfg.get("ai_tydny_zpet", 2)) - 1))
    run_similar(ai, weeks, ai_from)
    run_catalysts(ai, calendar, open_tickers | recent, open_tickers, names)
    checks = run_reason_checks(ai, portfolio, col, last)
    run_report(ai, cfg, weeks, portfolio, calendar, market, checks, col, fx, last)
