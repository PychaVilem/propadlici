#!/usr/bin/env python3
"""Propadlíci – týdenní aktualizace dat.

Použití:
  python scripts/update.py               # zpracuje poslední uzavřený týden
  python scripts/update.py --backfill 8  # doplní posledních 8 týdnů
  python scripts/update.py --no-ai       # bez volání Claude API
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CACHE = ROOT / ".cache"
CACHE.mkdir(exist_ok=True)
DATA.mkdir(exist_ok=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("update")
logging.getLogger("yfinance").setLevel(logging.CRITICAL)
logging.getLogger("httpx").setLevel(logging.WARNING)
try:
    yf.set_tz_cache_location(str(CACHE / "yf_tz"))
except Exception:
    pass

SUFFIX_CCY = {
    "": "USD", ".L": "GBp", ".DE": "EUR", ".PA": "EUR", ".AS": "EUR", ".MI": "EUR",
    ".MC": "EUR", ".BR": "EUR", ".LS": "EUR", ".IR": "EUR", ".VI": "EUR", ".HE": "EUR",
    ".SW": "CHF", ".ST": "SEK", ".CO": "DKK", ".OL": "NOK", ".WA": "PLN", ".PR": "CZK",
}
FX_CCYS = ["USD", "GBP", "CHF", "SEK", "DKK", "NOK", "PLN", "CZK"]


# ---------------------------------------------------------------- utilities
def load_json(path: Path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: Path, obj):
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, default=str)
    tmp.replace(path)


def suffix(ticker: str) -> str:
    if "." in ticker and not ticker.startswith("^"):
        return "." + ticker.rsplit(".", 1)[1]
    return ""


def ccy_of(ticker: str) -> str:
    """Měna kotace podle přípony. GBp (pence) převádíme na GBP."""
    c = SUFFIX_CCY.get(suffix(ticker), "USD")
    return "GBP" if c == "GBp" else c


def market_of(ticker: str) -> str:
    return "USA" if suffix(ticker) == "" else "Evropa"


def last_completed_friday(now: datetime | None = None) -> date:
    now = now or datetime.now(timezone.utc)
    d = now.date()
    offset = (d.weekday() - 4) % 7
    f = d - timedelta(days=offset)
    if offset == 0 and now.hour < 21:
        f -= timedelta(days=7)
    return f


def r2(x, n=4):
    return None if x is None or pd.isna(x) else round(float(x), n)


def price_on(series: pd.Series | None, d: date, max_age_days: int = 6):
    """Poslední zavírací cena v den d nebo před ním (max. max_age_days staré)."""
    if series is None:
        return None
    s = series.loc[: pd.Timestamp(d)].dropna()
    if s.empty or (pd.Timestamp(d) - s.index[-1]).days > max_age_days:
        return None
    return float(s.iloc[-1])


# ---------------------------------------------------------------- universe
def http_get(url: str, **kw) -> requests.Response:
    for attempt in range(3):
        try:
            r = requests.get(url, timeout=60, headers={"User-Agent": "Mozilla/5.0 propadlici"}, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            log.warning("GET %s selhal (%s), zkouším znovu", url, e)
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"Nelze stáhnout {url}")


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
        rows.append([t, name, ccy_of(t)])
    save_json(DATA / "tickers.json", {"updated": str(date.today()), "fields": ["ticker", "name", "currency"], "rows": rows})


# ---------------------------------------------------------------- prices
def _extract(df: pd.DataFrame, field: str, tickers: list[str]) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        lv0 = df.columns.get_level_values(0)
        if field in lv0:
            out = df[field]
        else:  # group_by="ticker"
            out = df.xs(field, axis=1, level=1)
    else:
        out = df[[field]].rename(columns={field: tickers[0]})
    return out


def download_prices(tickers: list[str], start: date, end: date, cfg: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Hromadné stažení denních cen po dávkách, s kešováním mezivýsledků."""
    tickers = sorted(set(tickers))
    key = hashlib.md5(("|".join(tickers) + f"{start}{end}").encode()).hexdigest()[:10]
    folder = CACHE / "prices" / f"{start}_{end}_{key}"
    folder.mkdir(parents=True, exist_ok=True)
    size = int(cfg.get("davka_tickeru", 200))
    closes, vols = [], []
    batches = [tickers[i:i + size] for i in range(0, len(tickers), size)]
    for i, batch in enumerate(batches):
        f = folder / f"{i}.pkl"
        if f.exists():
            c, v = pd.read_pickle(f)
        else:
            c = v = pd.DataFrame()
            for attempt in range(3):
                try:
                    df = yf.download(batch, start=str(start), end=str(end + timedelta(days=1)),
                                     interval="1d", auto_adjust=False, progress=False,
                                     threads=True, group_by="column")
                    c = _extract(df, "Close", batch)
                    v = _extract(df, "Volume", batch)
                    missing = [t for t in batch if t not in c.columns or c[t].dropna().empty]
                    if len(missing) > len(batch) * 0.5 and attempt < 2:
                        raise RuntimeError(f"{len(missing)} chybí")
                    break
                except Exception as e:  # síť, rate-limit…
                    log.warning("Dávka %d/%d: %s – opakuji", i + 1, len(batches), e)
                    time.sleep(10 * (attempt + 1))
            pd.to_pickle((c, v), f)
            time.sleep(float(cfg.get("pauza_mezi_davkami_s", 2)))
        log.info("Ceny: dávka %d/%d (%d tickerů)", i + 1, len(batches), len(batch))
        closes.append(c)
        vols.append(v)
    close = pd.concat([c for c in closes if not c.empty], axis=1) if any(not c.empty for c in closes) else pd.DataFrame()
    vol = pd.concat([v for v in vols if not v.empty], axis=1) if any(not v.empty for v in vols) else pd.DataFrame()
    close = close.loc[:, ~close.columns.duplicated()]
    vol = vol.loc[:, ~vol.columns.duplicated()]
    close.index = pd.to_datetime(close.index).tz_localize(None).normalize()
    if not vol.empty:
        vol.index = pd.to_datetime(vol.index).tz_localize(None).normalize()
    # Londýn kotuje v pencích -> libry
    gbp = [c for c in close.columns if suffix(c) == ".L"]
    close[gbp] = close[gbp] / 100.0
    return close.sort_index(), vol.sort_index()


# ---------------------------------------------------------------- FX
def fx_history(start: date, end: date, cfg: dict) -> pd.DataFrame:
    """Kolik jednotek měny za 1 EUR (denně)."""
    pairs = {f"EUR{c}=X": c for c in FX_CCYS}
    close, _ = download_prices(list(pairs), start, end, cfg)
    close = close.rename(columns=pairs).ffill()
    close["EUR"] = 1.0
    return close


def to_usd(amount_local: float, ccy: str, fx_now: dict) -> float:
    return amount_local / fx_now.get(ccy, 1.0) * fx_now["USD"]


# ---------------------------------------------------------------- metadata
def _age(iso: str | None) -> int:
    return (date.today() - date.fromisoformat(iso)).days if iso else 10**6


def get_meta(ticker: str, meta: dict) -> dict:
    """Počet akcií přes fast_info (rychlé, nepotřebuje autorizaci Yahoo). Kešuje se 45 dní."""
    m = meta.setdefault(ticker, {})
    if m.get("shares") and _age(m.get("fetched")) < 45:
        return m
    if _age(m.get("shares_tried")) < 1:  # dnes už neúspěšně zkoušeno
        return m
    m["shares_tried"] = str(date.today())
    try:
        fi = yf.Ticker(ticker).fast_info
        shares = fi["shares"]
        if shares:
            m.update({"shares": int(shares), "currency": fi["currency"], "fetched": str(date.today())})
    except Exception:
        pass
    return m


def get_profile(ticker: str, meta: dict) -> dict:
    """Název a sektor přes Ticker.info – jen pro finální výběr (Yahoo toto omezuje)."""
    m = meta.setdefault(ticker, {})
    if m.get("sector") or _age(m.get("profile_tried")) < 7:
        return m
    m["profile_tried"] = str(date.today())
    try:
        info = yf.Ticker(ticker).info or {}
        if info.get("longName") or info.get("shortName"):
            m["name"] = info.get("longName") or info.get("shortName")
        for k_out, k_in in (("sector", "sector"), ("industry", "industry"), ("exchange", "fullExchangeName")):
            if info.get(k_in):
                m[k_out] = info[k_in]
    except Exception:
        pass
    return m


def market_cap_usd(ticker: str, m: dict, price_local: float, fx_now: dict):
    ccy = ccy_of(ticker)
    if m.get("shares") and price_local:
        return to_usd(m["shares"] * price_local, ccy, fx_now)
    return None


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


# ---------------------------------------------------------------- news
def _ts(v):
    if v is None:
        return None
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v, tz=timezone.utc)
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except Exception:
        return None


def fetch_news(ticker: str, start: date, end: date) -> list[dict]:
    items = []
    try:
        raw = yf.Ticker(ticker).news or []
    except Exception:
        raw = []
    for it in raw:
        c = it.get("content", it) if isinstance(it, dict) else {}
        title = c.get("title")
        url = ((c.get("canonicalUrl") or {}).get("url") or (c.get("clickThroughUrl") or {}).get("url")
               or c.get("link") or it.get("link"))
        when = _ts(c.get("pubDate") or c.get("displayTime") or it.get("providerPublishTime"))
        prov = (c.get("provider") or {}).get("displayName") or c.get("publisher")
        if title and url:
            items.append({"title": title, "url": url, "date": when, "source": prov,
                          "summary": (c.get("summary") or "")[:400]})
    key = os.environ.get("FINNHUB_API_KEY")
    if key and suffix(ticker) == "":
        try:
            r = requests.get("https://finnhub.io/api/v1/company-news", timeout=30, params={
                "symbol": ticker, "from": str(start), "to": str(end), "token": key})
            for n in (r.json() or [])[:20]:
                items.append({"title": n.get("headline"), "url": n.get("url"), "date": _ts(n.get("datetime")),
                              "source": n.get("source"), "summary": (n.get("summary") or "")[:400]})
        except Exception as e:
            log.warning("Finnhub %s: %s", ticker, e)
    lo = datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc)
    hi = datetime.combine(end + timedelta(days=2), datetime.min.time(), tzinfo=timezone.utc)
    seen, out = set(), []
    for n in items:
        if not n["title"] or n["title"] in seen:
            continue
        if n["date"] and not (lo <= n["date"] <= hi):
            continue
        seen.add(n["title"])
        n["date"] = n["date"].date().isoformat() if n["date"] else None
        out.append(n)
    return out[:15]


# ---------------------------------------------------------------- AI
SYSTEM_LOSER = """Jsi pečlivý finanční analytik. Dostaneš akcii, která za poslední týden výrazně klesla, \
a seznam titulků zpráv, které k ní skript stáhl. Úkolem je česky a stručně vysvětlit, PROČ klesla, \
a zařadit propad do kategorie:

- "zelena": padá celé odvětví nebo trh, firma sama nic špatného neoznámila; nebo firma splnila \
očekávání a akcie přesto spadla (např. vybírání zisků, příliš vysoká očekávání).
- "zluta": smíšené zprávy, nejasná nebo nejednoznačná příčina.
- "cervena": firma má skutečný problém – snížený výhled, účetní problémy, vyšetřování, odchod CEO, \
ztráta velkého zákazníka, nedostatek peněz, vydání nových akcií (ředění) apod.

Pravidla:
- Vycházej VÝHRADNĚ z dodaných titulků a souhrnů. Nic si nevymýšlej a nedoplňuj z vlastní paměti.
- Pokud ze zpráv důvod nevyplývá (nebo zprávy chybí), dej "zluta" a napiš to výslovně \
(např. "Ze stažených zpráv důvod propadu nevyplývá.").
- "duvod" má 1–2 věty česky.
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
- Vycházej VÝHRADNĚ z dodaných titulků a souhrnů. Nic si nevymýšlej a nedoplňuj z vlastní paměti.
- Pokud ze zpráv důvod nevyplývá (nebo zprávy chybí), dej "nejasne" a napiš to výslovně.
- "duvod" má 1–2 věty česky.
- "zdroje" obsahuje jen URL článků ze seznamu, ze kterých jsi skutečně vycházel (může být prázdné)."""

KATEGORIE = ["zelena", "zluta", "cervena"]
TYPY = ["vysledky", "zpravy_firmy", "odvetvi_trh", "prevzeti", "spekulace", "nejasne"]


def schema_for(kind: str) -> dict:
    field, enum = ("kategorie", KATEGORIE) if kind == "loser" else ("typ", TYPY)
    return {
        "type": "object",
        "properties": {
            "duvod": {"type": "string"},
            "zdroje": {"type": "array", "items": {"type": "string"}},
            field: {"type": "string", "enum": enum},
        },
        "required": ["duvod", "zdroje", field],
        "additionalProperties": False,
    }


class AI:
    def __init__(self, cfg: dict, enabled: bool):
        self.model = cfg.get("model", "claude-haiku-5-5")
        self.client = None
        if enabled and os.environ.get("ANTHROPIC_API_KEY"):
            import anthropic
            self.anthropic = anthropic
            self.client = anthropic.Anthropic()
        elif enabled:
            log.warning("ANTHROPIC_API_KEY není nastaven – AI analýza se přeskočí")

    def _call(self, system: str, user: str, schema: dict | None, max_tokens: int = 4000):
        kw = {"model": self.model, "max_tokens": max_tokens, "system": system,
              "messages": [{"role": "user", "content": user}],
              "output_config": {"effort": "low"}}
        if schema:
            kw["output_config"]["format"] = {"type": "json_schema", "schema": schema}
        r = self.client.messages.create(**kw)
        if r.stop_reason == "refusal":
            raise ValueError("model odmítl odpovědět")
        if r.stop_reason == "max_tokens":
            raise ValueError("odpověď useknuta")
        return next(b.text for b in r.content if b.type == "text")

    def analyze(self, stock: dict, kind: str, news: list[dict]) -> dict | None:
        field, enum = ("kategorie", KATEGORIE) if kind == "loser" else ("typ", TYPY)
        smer = "klesla" if kind == "loser" else "vzrostla"
        lines = [f"Akcie: {stock['name']} ({stock['ticker']}), burza {stock.get('exchange')}, "
                 f"sektor {stock.get('sector')}.",
                 f"Za týden {smer} o {abs(stock['change_pct']):.1f} %.", "", "Zprávy:"]
        if not news:
            lines.append("(žádné zprávy nebyly nalezeny)")
        for i, n in enumerate(news, 1):
            lines.append(f"{i}. [{n.get('date') or '?'}] {n['title']} ({n.get('source') or ''}) – {n['url']}")
            if n.get("summary"):
                lines.append(f"   Souhrn: {n['summary']}")
        user = "\n".join(lines)
        urls = {n["url"] for n in news}
        system = SYSTEM_LOSER if kind == "loser" else SYSTEM_GAINER
        for attempt in range(2):
            try:
                data = json.loads(self._call(system, user, schema_for(kind)))
                if not isinstance(data.get("duvod"), str) or not data["duvod"].strip():
                    raise ValueError("chybí duvod")
                if data.get(field) not in enum:
                    raise ValueError(f"neplatné {field}")
                if not isinstance(data.get("zdroje"), list):
                    raise ValueError("zdroje nejsou seznam")
                data["zdroje"] = [u for u in data["zdroje"] if u in urls]  # žádné vymyšlené odkazy
                return data
            except (json.JSONDecodeError, ValueError, StopIteration, KeyError, TypeError) as e:
                log.warning("AI %s pokus %d: %s", stock["ticker"], attempt + 1, e)
            except self.anthropic.APIError as e:
                log.warning("AI %s pokus %d: API chyba %s", stock["ticker"], attempt + 1, e)
                time.sleep(5)
        return None

    def week_summary(self, market: dict, week: dict) -> str | None:
        lines = ["Týdenní změny indexů:"]
        lines += [f"- {i['name']}: {i['change_pct']:+.2f} %" for i in market.get("indices", []) if i.get("change_pct") is not None]
        lines.append("Sektory USA:")
        lines += [f"- {s['name']}: {s['change_pct']:+.2f} %" for s in market.get("sectors", []) if s.get("change_pct") is not None]
        for label, key in (("Největší propady", "losers"), ("Největší růsty", "gainers")):
            lines.append(f"{label}:")
            for s in week.get(key, []):
                lines.append(f"- {s['name']} ({s['ticker']}) {s['change_pct']:+.1f} %: {s.get('duvod') or 'důvod nezjištěn'}")
        system = ("Jsi finanční novinář. Napiš česky 3–4 věty, co tento týden hýbalo trhy. "
                  "Vycházej VÝHRADNĚ z dodaných dat a důvodů, nic si nevymýšlej. Bez nadpisu, bez odrážek, "
                  "bez investičních doporučení.")
        for attempt in range(2):
            try:
                txt = self._call(system, "\n".join(lines), None, max_tokens=3000).strip()
                if txt:
                    return txt
            except Exception as e:
                log.warning("AI shrnutí pokus %d: %s", attempt + 1, e)
        return None


# ---------------------------------------------------------------- history & verdicts
HORIZONS = {"1w": 1, "2w": 2, "4w": 4, "8w": 8, "12w": 12}


def update_stock_history(s: dict, F: date, last: date, series: pd.Series | None, bench: pd.Series | None):
    s["bench"] = s.get("bench") or None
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


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", type=int, default=0, help="doplnit posledních N týdnů")
    ap.add_argument("--no-ai", action="store_true")
    ap.add_argument("--force", action="store_true", help="přepočítat výběr i u existujících týdnů")
    args = ap.parse_args()

    cfg = load_json(ROOT / "config.json", {})
    weeks_doc = load_json(DATA / "weeks.json", {"weeks": []})
    weeks = {w["date"]: w for w in weeks_doc.get("weeks", [])}
    meta = load_json(DATA / "meta_cache.json", {})
    watch = load_json(DATA / "watchlist.json", {"tickers": []})
    ai = AI(cfg, not args.no_ai)

    last = last_completed_friday()
    n = max(args.backfill, 1)
    targets = [last - timedelta(days=7 * i) for i in range(n)]
    todo = sorted(F for F in targets if args.force or str(F) not in weeks)
    log.info("Poslední uzavřený pátek: %s, ke zpracování: %s", last, [str(t) for t in todo])

    # FX – potřeba pro filtry i frontend
    earliest_needed = min([last - timedelta(days=7 * 14)] + [date.fromisoformat(d) for d in weeks]
                          + ([date.fromisoformat(watch["since"])] if watch.get("since") else []) + todo)
    fx = fx_history(earliest_needed - timedelta(days=10), date.today(), cfg)
    fx_now = {c: float(fx[c].dropna().iloc[-1]) for c in fx.columns}

    # 1–2) výběr propadů a růstů
    universe = {**us_universe(), **eu_universe()}
    write_ticker_list(universe, meta)
    if todo:
        start = min(todo) - timedelta(days=7 + 40)
        close, vol = download_prices(list(universe), start, last, cfg)
        log.info("Staženo cen: %d tickerů", close.shape[1])
        for F in todo:
            losers, gainers = select_week(F, close, vol, universe, meta, fx_now, cfg)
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
                    if s.get("ai") == "ok" or s.get("ai") == "selhalo":
                        continue
                    news = fetch_news(s["ticker"], F - timedelta(days=7), F)
                    res = ai.analyze(s, kind, news)
                    if res:
                        s.update({"duvod": res["duvod"], "zdroje": res["zdroje"], field: res[field], "ai": "ok"})
                    else:
                        s.update({"duvod": "AI analýza selhala", "zdroje": [],
                                  field: "zluta" if kind == "loser" else "nejasne", "ai": "selhalo"})
                    log.info("AI %s %s: %s", s["ticker"], s.get(field), (s["duvod"] or "")[:80])

    # 5–6) historie a verdikty – stáhnout ceny sledovaných tickerů
    picks = [(date.fromisoformat(w["date"]), s) for w in weeks.values() for s in w["losers"] + w["gainers"]]
    tracked = {s["ticker"] for _, s in picks} | set(watch.get("tickers", []))
    benches = {cfg.get("benchmark_usa", "SPY"), cfg.get("benchmark_evropa", "^STOXX")}
    extra = set(cfg.get("indexy", {})) | set(cfg.get("sektory_usa", {})) | set(cfg.get("svetovy_etf", [])) | benches
    first = min([F for F, _ in picks] + [last - timedelta(days=7 * 13)]
                + ([date.fromisoformat(watch["since"])] if watch.get("since") else []))
    tclose, _ = download_prices(sorted(tracked | extra), first - timedelta(days=14), date.today(), cfg)

    def col(t):
        return tclose[t] if t in tclose.columns and not tclose[t].dropna().empty else None

    for F, s in picks:
        b = cfg["benchmark_usa"] if s["market"] == "USA" else cfg["benchmark_evropa"]
        s["bench"] = b
        update_stock_history(s, F, last, col(s["ticker"]), col(b))

    weeks_doc = {"updated": datetime.now(timezone.utc).isoformat(timespec="minutes"),
                 "last_friday": str(last),
                 "weeks": sorted(weeks.values(), key=lambda w: w["date"], reverse=True)}

    # týdenní ceny pro frontend (portfolio, simulace)
    fridays = []
    d = first
    while d.weekday() != 4:
        d += timedelta(days=1)
    while d <= last:
        fridays.append(d)
        d += timedelta(days=7)
    names = {s["ticker"]: s["name"] for _, s in picks}
    prices = {"updated": weeks_doc["updated"], "dates": [str(f) for f in fridays], "tickers": {}}
    for t in sorted(tracked | set(cfg.get("svetovy_etf", [])) | benches):
        ser = col(t)
        if ser is None:
            continue
        last_valid = ser.dropna()
        prices["tickers"][t] = {
            "name": names.get(t) or meta.get(t, {}).get("name") or t,
            "currency": "EUR" if t.startswith("^STOXX") else ccy_of(t),
            "closes": [r2(price_on(ser, f)) for f in fridays],
            "last_price": r2(last_valid.iloc[-1]),
            "last_date": str(last_valid.index[-1].date()),
        }
    save_json(DATA / "prices.json", prices)

    # 10) kurzy
    fxw = {"updated": weeks_doc["updated"], "base": "EUR",
           "note": "Kolik jednotek měny dostanu za 1 EUR",
           "rates": {c: round(v, 6) for c, v in fx_now.items()},
           "history": {"dates": [str(f) for f in fridays],
                       **{c: [r2(price_on(fx[c], f, 10), 6) for f in fridays] for c in fx.columns}}}
    save_json(DATA / "fx.json", fxw)

    # 7–8) přehled trhu
    market = load_json(DATA / "market.json", {})
    prev_idx = {i["ticker"]: i for i in market.get("indices", [])} if market.get("week") == str(last - timedelta(days=7)) else {}
    market.update({
        "updated": weeks_doc["updated"],
        "week": str(last),
        "indices": [{"ticker": t, "name": nm, "change_pct": weekly_change(col(t), last),
                     "close": r2(price_on(col(t), last), 2)} for t, nm in cfg["indexy"].items()],
        "sectors": [{"ticker": t, "name": nm, "change_pct": weekly_change(col(t), last)}
                    for t, nm in cfg["sektory_usa"].items()],
    })
    # Yahoo u některých indexů (PX) nemá historii – dopočti z hodnoty uložené minulý týden
    for i in market["indices"]:
        p = prev_idx.get(i["ticker"], {}).get("close")
        if i["change_pct"] is None and p and i["close"]:
            i["change_pct"] = round((i["close"] / p - 1) * 100, 2)
    cur = weeks.get(str(last))
    if ai.client and cur and (market.get("summary_week") != str(last) or not market.get("summary")):
        txt = ai.week_summary(market, cur)
        market["summary"] = txt or "AI shrnutí týdne selhalo."
        market["summary_week"] = str(last)
    elif market.get("summary_week") != str(last):
        market["summary"] = None
    save_json(DATA / "market.json", market)

    # 9) kalendář výsledků
    recent = {s["ticker"] for F, s in picks if F > last - timedelta(days=28)}
    cal_tickers = recent | set(watch.get("tickers", []))
    events = []
    for t in sorted(cal_tickers):
        try:
            c = yf.Ticker(t).calendar or {}
            dates = c.get("Earnings Date") or []
            dates = dates if isinstance(dates, list) else [dates]
        except Exception:
            dates = []
        future = sorted(d for d in dates if isinstance(d, date) and d >= date.today())
        if future:
            events.append({"ticker": t, "name": names.get(t) or meta.get(t, {}).get("name") or t,
                           "date": str(future[0]),
                           "source": "pozice" if t in watch.get("tickers", []) else "výběr"})
    save_json(DATA / "calendar.json", {"updated": weeks_doc["updated"],
                                       "events": sorted(events, key=lambda e: e["date"])})

    save_json(DATA / "weeks.json", weeks_doc)
    save_json(DATA / "meta_cache.json", meta)
    log.info("Hotovo. Týdnů: %d", len(weeks))


if __name__ == "__main__":
    sys.exit(main())
