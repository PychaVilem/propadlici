"""Propadlíci – společné funkce pro skripty (ceny, kurzy, metadata, zprávy, AI)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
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
log = logging.getLogger("propadlici")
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


def load_config() -> dict:
    return load_json(ROOT / "config.json", {})


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="minutes")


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


def download_prices(tickers: list[str], start: date, end: date, cfg: dict,
                    interval: str = "1d") -> tuple[pd.DataFrame, pd.DataFrame]:
    """Hromadné stažení cen po dávkách, s kešováním mezivýsledků."""
    tickers = sorted(set(tickers))
    if not tickers:
        return pd.DataFrame(), pd.DataFrame()
    # data končící dnešním dnem se mohou během dne měnit -> klíč obsahuje i hodinu
    stamp = datetime.now().strftime("%H") if end >= date.today() else ""
    key = hashlib.md5(("|".join(tickers) + f"{start}{end}{interval}{stamp}").encode()).hexdigest()[:10]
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
                                     interval=interval, auto_adjust=False, progress=False,
                                     threads=True, group_by="column")
                    c = _extract(df, "Close", batch)
                    v = _extract(df, "Volume", batch)
                    missing = [t for t in batch if t not in c.columns or c[t].dropna().empty]
                    if len(batch) > 3 and len(missing) > len(batch) * 0.5 and attempt < 2:
                        raise RuntimeError(f"{len(missing)} chybí")
                    break
                except Exception as e:  # síť, rate-limit…
                    log.warning("Dávka %d/%d: %s – opakuji", i + 1, len(batches), e)
                    time.sleep(10 * (attempt + 1))
            pd.to_pickle((c, v), f)
            time.sleep(float(cfg.get("pauza_mezi_davkami_s", 2)))
        if len(batches) > 1:
            log.info("Ceny: dávka %d/%d (%d tickerů)", i + 1, len(batches), len(batch))
        closes.append(c)
        vols.append(v)
    close = pd.concat([c for c in closes if not c.empty], axis=1) if any(not c.empty for c in closes) else pd.DataFrame()
    vol = pd.concat([v for v in vols if not v.empty], axis=1) if any(not v.empty for v in vols) else pd.DataFrame()
    if close.empty:
        return close, vol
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


NASDAQ_TO_YAHOO = {
    "Technology": "Technology", "Health Care": "Healthcare", "Finance": "Financial Services",
    "Consumer Discretionary": "Consumer Cyclical", "Consumer Staples": "Consumer Defensive",
    "Industrials": "Industrials", "Energy": "Energy", "Utilities": "Utilities", "Real Estate": "Real Estate",
    "Basic Materials": "Basic Materials", "Telecommunications": "Communication Services",
}


def nasdaq_sectors() -> dict[str, str]:
    """Sektory všech akcií z USA jedním dotazem (NASDAQ screener), převedené na názvy sektorů Yahoo."""
    cache = CACHE / f"nasdaq_sectors_{date.today()}.json"
    if cache.exists():
        return load_json(cache, {})
    out = {}
    try:
        r = requests.get("https://api.nasdaq.com/api/screener/stocks", timeout=60,
                         params={"tableonly": "true", "limit": "10000", "download": "true"},
                         headers={"User-Agent": "Mozilla/5.0 propadlici", "Accept": "application/json"})
        for row in (r.json().get("data") or {}).get("rows") or []:
            sec = NASDAQ_TO_YAHOO.get((row.get("sector") or "").strip())
            sym = (row.get("symbol") or "").strip().replace("/", "-").replace(".", "-")
            if sec and sym:
                out[sym] = sec
    except Exception as e:
        log.warning("NASDAQ sektory: %s", e)
    if out:
        save_json(cache, out)
    log.info("NASDAQ sektory: %d akcií", len(out))
    return out


def fill_sector(ticker: str, meta: dict, nasdaq: dict) -> None:
    m = meta.setdefault(ticker, {})
    if not m.get("sector") and nasdaq.get(ticker):
        m["sector"] = nasdaq[ticker]
        m["sector_src"] = "nasdaq"


def market_cap_usd(ticker: str, m: dict, price_local: float, fx_now: dict):
    if m.get("shares") and price_local:
        return to_usd(m["shares"] * price_local, ccy_of(ticker), fx_now)
    return None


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


def fetch_news(ticker: str, start: date, end: date, limit: int = 15) -> list[dict]:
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
    return out[:limit]


def news_lines(news: list[dict]) -> list[str]:
    if not news:
        return ["(žádné zprávy nebyly nalezeny)"]
    out = []
    for i, n in enumerate(news, 1):
        out.append(f"{i}. [{n.get('date') or '?'}] {n['title']} ({n.get('source') or ''}) – {n['url']}")
        if n.get("summary"):
            out.append(f"   Souhrn: {n['summary']}")
    return out


# ---------------------------------------------------------------- AI
COMMON_RULES = """Obecná pravidla:
- Pracuj VÝHRADNĚ s daty, která dostaneš (ceny, čísla, titulky, souhrny, odkazy). Nic si nevymýšlej \
a nedoplňuj z vlastní paměti – žádná čísla, data ani události, které v podkladech nejsou.
- Když něco z podkladů nevyplývá, napiš to výslovně.
- Žádné předpovědi ceny a žádná doporučení koupit/prodat/držet. Jen vysvětlení, scénáře a fakta.
- Piš česky, věcně a stručně."""


class AI:
    """Volání Claude API: validovaný JSON, jedno opakování, logování spotřeby tokenů."""

    def __init__(self, cfg: dict, enabled: bool = True):
        self.cfg = cfg
        self.models = {"klasifikace": cfg.get("model_klasifikace", "claude-haiku-5-5"),
                       "shrnuti": cfg.get("model_shrnuti", "claude-sonnet-5-5")}
        self.usage: dict[str, dict] = {}
        self.client = None
        if enabled and os.environ.get("ANTHROPIC_API_KEY"):
            import anthropic
            self.anthropic = anthropic
            self.client = anthropic.Anthropic()
        elif enabled:
            log.warning("ANTHROPIC_API_KEY není nastaven – AI analýza se přeskočí")

    def _record(self, model: str, u):
        rec = self.usage.setdefault(model, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
        rec["calls"] += 1
        rec["input_tokens"] += (getattr(u, "input_tokens", 0) or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) \
            + (getattr(u, "cache_creation_input_tokens", 0) or 0)
        rec["output_tokens"] += getattr(u, "output_tokens", 0) or 0

    def _call(self, role: str, system: str, user: str, schema: dict | None, max_tokens: int) -> str:
        model = self.models[role]
        kw = {"model": model, "max_tokens": max_tokens, "system": system + "\n\n" + COMMON_RULES,
              "messages": [{"role": "user", "content": user}],
              "output_config": {"effort": "low"}}
        if schema:
            kw["output_config"]["format"] = {"type": "json_schema", "schema": schema}
        r = self.client.messages.create(**kw)
        self._record(model, r.usage)
        if r.stop_reason == "refusal":
            raise ValueError("model odmítl odpovědět")
        if r.stop_reason == "max_tokens":
            raise ValueError("odpověď useknuta")
        return next(b.text for b in r.content if b.type == "text")

    def json(self, role: str, system: str, user: str, schema: dict, validate=None,
             label: str = "", max_tokens: int = 6000) -> dict | None:
        """Vrátí validovaný dict, nebo None (= „AI analýza selhala“) po dvou neúspěšných pokusech."""
        if not self.client:
            return None
        for attempt in range(2):
            try:
                data = json.loads(self._call(role, system, user, schema, max_tokens))
                if not isinstance(data, dict):
                    raise ValueError("odpověď není objekt")
                if validate:
                    validate(data)
                return data
            except (json.JSONDecodeError, ValueError, StopIteration, KeyError, TypeError) as e:
                log.warning("AI %s pokus %d: %s", label, attempt + 1, e)
            except self.anthropic.APIError as e:
                log.warning("AI %s pokus %d: API chyba %s", label, attempt + 1, e)
                time.sleep(5)
        return None

    def cost(self) -> float:
        prices = self.cfg.get("ceny_usd_za_mtok", {})
        total = 0.0
        for model, u in self.usage.items():
            p_in, p_out = prices.get(model, [0, 0])
            total += u["input_tokens"] / 1e6 * p_in + u["output_tokens"] / 1e6 * p_out
        return total

    def save_usage(self, script: str):
        """Připíše spotřebu tohoto běhu do data/usage.json."""
        if not self.usage:
            return
        prices = self.cfg.get("ceny_usd_za_mtok", {})
        models = {}
        for model, u in self.usage.items():
            p_in, p_out = prices.get(model, [0, 0])
            models[model] = {**u, "cost_usd": round(u["input_tokens"] / 1e6 * p_in + u["output_tokens"] / 1e6 * p_out, 5)}
        doc = load_json(DATA / "usage.json", {"runs": []})
        doc["runs"].append({"time": now_iso(), "script": script, "models": models, "cost_usd": round(self.cost(), 5)})
        doc["runs"] = doc["runs"][-500:]
        doc["note"] = "Spotřeba tokenů Claude API po bězích; ceny podle config.json (USD za 1M tokenů)."
        save_json(DATA / "usage.json", doc)
        log.info("AI spotřeba: %s, cena %.4f USD", {m: (u["input_tokens"], u["output_tokens"]) for m, u in self.usage.items()}, self.cost())


def str_schema(**props) -> dict:
    """Pomocník pro JSON schéma objektu: všechna pole povinná."""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


S_STR = {"type": "string"}
S_URLS = {"type": "array", "items": {"type": "string"}}


def keep_urls(urls, allowed: set) -> list[str]:
    """Jen odkazy, které skript AI skutečně předal – žádné vymyšlené zdroje."""
    return [u for u in (urls or []) if u in allowed]


# ---------------------------------------------------------------- portfolio
def load_portfolio() -> list[dict]:
    """data/portfolio.json (+ starší data/watchlist.json jako seznam tickerů bez nákupů)."""
    doc = load_json(DATA / "portfolio.json", {})
    pos = doc.get("positions", []) if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
    out = []
    for p in pos:
        if not isinstance(p, dict) or not p.get("ticker"):
            continue
        p["ticker"] = str(p["ticker"]).strip().upper()
        out.append(p)
    return out


def save_portfolio(positions: list[dict]):
    doc = load_json(DATA / "portfolio.json", {})
    doc = doc if isinstance(doc, dict) else {}
    doc.update({"app": "propadlici", "version": 2, "positions": positions})
    save_json(DATA / "portfolio.json", doc)
