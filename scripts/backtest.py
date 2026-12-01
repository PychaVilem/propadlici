#!/usr/bin/env python3
"""Propadlíci – jednorázový dlouhý backtest (bez AI).

Projde posledních N let týdenních cen univerza (USA + Evropa, stejné filtry jako týdenní výběr),
pro každý týden vybere 8 největších propadů a spočítá výnos po 1, 4 a 12 týdnech vs. benchmark.

Použití:
  python scripts/backtest.py             # 10 let
  python scripts/backtest.py --years 5   # kratší období
  python scripts/backtest.py --no-sectors  # bez stahování sektorů (rychlejší)

Výstup: data/backtest.json (souhrny pro stránku) a data/backtest_cases.json (jednotlivé případy pro
hledání podobných propadů).

Omezení (píše se i na stránku):
- survivorship bias: seznam firem je dnešní, zkrachovalé a převzaté firmy v něm chybí,
- tržní kapitalizace = dnešní počet akcií × tehdejší cena (přibližně),
- objem a kapitalizace se přepočítávají dnešními kurzy měn.
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date, timedelta

import numpy as np
import pandas as pd

from common import (DATA, ccy_of, download_prices, fill_sector, fx_history, get_meta, get_profile, load_config, load_json,
                    log, market_of, nasdaq_sectors, now_iso, save_json, to_usd)
from update import eu_universe, us_universe

H = {"r1": 1, "r4": 4, "r12": 12}


def to_friday(idx: pd.DatetimeIndex) -> pd.DatetimeIndex:
    return pd.DatetimeIndex([d + pd.Timedelta(days=(4 - d.weekday()) % 7) for d in idx])


def weekly(close: pd.DataFrame, vol: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Týdenní svíčky Yahoo (datum = pondělí) -> páteční index, sloučení duplicit."""
    close = close.copy()
    close.index = to_friday(close.index)
    close = close.groupby(level=0).last()
    vol = vol.copy()
    vol.index = to_friday(vol.index)
    vol = vol.groupby(level=0).sum(min_count=1)
    return close, vol.reindex(close.index)


def bucket_drop(chg: float) -> str:
    a = -chg
    return "do 5 %" if a < 5 else "5–10 %" if a < 10 else "10–20 %" if a < 20 else "20 % a víc"


def bucket_size(mc_bn: float) -> str:
    return "2–10 mld. USD" if mc_bn < 10 else "10–50 mld. USD" if mc_bn < 50 else "nad 50 mld. USD"


def stats(df: pd.DataFrame) -> dict:
    out = {"n": int(len(df))}
    for k in H:
        s = df[k].dropna()
        out[f"avg_{k}"] = round(float(s.mean()), 2) if len(s) else None
        out[f"med_{k}"] = round(float(s.median()), 2) if len(s) else None
        b = df[[k, "b" + k[1:]]].dropna()
        out[f"beat_{k}"] = round(float((b[k] > b["b" + k[1:]]).mean() * 100), 1) if len(b) else None
        out[f"excess_{k}"] = round(float((b[k] - b["b" + k[1:]]).mean()), 2) if len(b) else None
        out[f"pos_{k}"] = round(float((s > 0).mean() * 100), 1) if len(s) else None
    return out


def group(df: pd.DataFrame, key: str, order: list[str] | None = None) -> list[dict]:
    res = [{"key": k, **stats(g)} for k, g in df.groupby(key)]
    if order:
        res.sort(key=lambda x: order.index(x["key"]) if x["key"] in order else 99)
    else:
        res.sort(key=lambda x: -x["n"])
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=int, default=10)
    ap.add_argument("--top", type=int, default=None, help="počet propadů na týden (výchozí podle config.json)")
    ap.add_argument("--no-sectors", action="store_true")
    ap.add_argument("--max-checks", type=int, default=150, help="kolik kandidátů na týden max. kontrolovat")
    args = ap.parse_args()

    cfg = load_config()
    top = args.top or int(cfg.get("pocet_propadu", 8))
    meta = load_json(DATA / "meta_cache.json", {})
    end = date.today()
    start = end - timedelta(days=int(365.25 * args.years) + 7 * 16)
    universe = {**us_universe(), **eu_universe()}
    log.info("Backtest %d let, univerzum %d tickerů", args.years, len(universe))

    fx = fx_history(end - timedelta(days=30), end, cfg)
    fx_now = {c: float(fx[c].dropna().iloc[-1]) for c in fx.columns}

    close, vol = download_prices(list(universe), start, end, cfg, interval="1wk")
    close, vol = weekly(close, vol)
    close = close[close.index <= pd.Timestamp(end)]
    log.info("Týdenní ceny: %d týdnů × %d tickerů", *close.shape)

    b_usa, b_eu = cfg.get("benchmark_usa", "SPY"), cfg.get("benchmark_evropa", "^STOXX")
    bd, _ = download_prices([b_usa, b_eu], start - timedelta(days=300), end, cfg)
    bw = bd.copy()
    bw.index = to_friday(bw.index)
    bw = bw.groupby(level=0).last().reindex(close.index).ffill()
    ma200 = bd.rolling(200, min_periods=150).mean()
    above = (bd > ma200).astype(float).where(ma200.notna())
    above.index = to_friday(above.index)
    above = above.groupby(level=0).last().reindex(close.index).ffill()

    # dolarový objem (průměr 4 týdnů, denní ~ týdenní / 5), převod dnešními kurzy
    ccy_rate = pd.Series({t: fx_now.get(ccy_of(t), 1.0) / fx_now["USD"] for t in close.columns})
    dvol = (close * vol / 5).rolling(4, min_periods=2).mean() / ccy_rate
    chg = close / close.shift(1) - 1
    min_dv = cfg["min_prumerny_denni_objem_usd"]
    min_mc = cfg["min_trzni_kapitalizace_usd"]

    last_close = close.ffill().iloc[-1]
    rows = []
    idx = close.index
    last_i = len(idx) - 1
    t0 = time.time()
    first_i = max(1, len(idx) - int(args.years * 52.18) - 1)
    for i in range(first_i, last_i + 1):
        F = idx[i]
        c = chg.iloc[i]
        ok = c[(c > -0.97) & (c < -0.0) & (close.iloc[i] > 1) & (dvol.iloc[i] >= min_dv)].dropna().sort_values()
        picked, names = [], set()
        checked = 0
        for t in ok.index:
            if len(picked) >= top or checked >= args.max_checks:
                break
            checked += 1
            # zjevná chyba dat: hluboký propad, který se další týden celý vrátí
            if i < last_i and ok[t] < -0.35:
                nxt = close.iloc[i + 1][t]
                if pd.notna(nxt) and abs(nxt / close.iloc[i - 1][t] - 1) < 0.05:
                    continue
            m = get_meta(t, meta)
            if not m.get("shares"):
                continue
            mc = to_usd(m["shares"] * float(close.iloc[i][t]), ccy_of(t), fx_now)
            if mc < min_mc:
                continue
            # dnešní počet akcií × tehdejší cena nedává smysl u firem s velkým ředěním / zpětným splitem
            if mc > 10 * to_usd(m["shares"] * float(last_close[t]), ccy_of(t), fx_now):
                continue
            nm = (m.get("name") or universe.get(t, {}).get("name") or t).lower()
            if nm in names:
                continue
            names.add(nm)
            picked.append((t, mc))
        bench = b_usa
        for t, mc in picked:
            bench = b_usa if market_of(t) == "USA" else b_eu
            p0 = float(close.iloc[i][t])
            row = {"date": str(F.date()), "ticker": t, "market": market_of(t), "chg": round(float(ok[t]) * 100, 2),
                   "mc_bn": round(mc / 1e9, 1), "regime": None if pd.isna(above.iloc[i].get(bench)) else
                   ("nad 200d průměrem" if above.iloc[i][bench] > 0.5 else "pod 200d průměrem")}
            for k, h in H.items():
                j = i + h
                if j <= last_i and pd.notna(close.iloc[j][t]):
                    row[k] = round((float(close.iloc[j][t]) / p0 - 1) * 100, 2)
                else:
                    row[k] = None
                b0, b1 = bw.iloc[i].get(bench), bw.iloc[j].get(bench) if j <= last_i else None
                row["b" + k[1:]] = round((b1 / b0 - 1) * 100, 2) if b0 and b1 and pd.notna(b0) and pd.notna(b1) else None
            rows.append(row)
        if (i - first_i) % 26 == 0:
            log.info("Týden %s (%d/%d), případů %d, %.0f s", F.date(), i - first_i + 1, last_i - first_i + 1,
                     len(rows), time.time() - t0)
            save_json(DATA / "meta_cache.json", meta)
    save_json(DATA / "meta_cache.json", meta)

    df = pd.DataFrame(rows)
    log.info("Případů celkem: %d", len(df))
    nasdaq = nasdaq_sectors()
    for t in df["ticker"].unique():
        fill_sector(t, meta, nasdaq)
    if not args.no_sectors:
        tick = sorted(t for t in df["ticker"].unique() if not meta.get(t, {}).get("sector"))
        log.info("Sektory přes Yahoo: %d tickerů", len(tick))
        for n_, t in enumerate(tick, 1):
            get_profile(t, meta)
            time.sleep(0.3)
            if n_ % 100 == 0:
                log.info("Sektory: %d/%d", n_, len(tick))
                save_json(DATA / "meta_cache.json", meta)
        save_json(DATA / "meta_cache.json", meta)
    df["sector"] = df["ticker"].map(lambda t: meta.get(t, {}).get("sector") or "Neuvedeno")
    df["name"] = df["ticker"].map(lambda t: meta.get(t, {}).get("name") or universe.get(t, {}).get("name") or t)
    df["drop_b"] = df["chg"].map(bucket_drop)
    df["size_b"] = df["mc_bn"].map(bucket_size)
    df["year"] = df["date"].str[:4]

    done = df[df["r12"].notna() | df["r4"].notna()]
    doc = {
        "updated": now_iso(),
        "params": {"years": args.years, "top": top, "min_mc_usd": min_mc, "min_dvol_usd": min_dv,
                   "benchmarks": {"USA": b_usa, "Evropa": b_eu}, "from": rows[0]["date"] if rows else None,
                   "to": rows[-1]["date"] if rows else None},
        "weeks": int(df["date"].nunique()) if len(df) else 0,
        "overall": stats(df),
        "by_market": group(df, "market", ["USA", "Evropa"]),
        "by_drop": group(df, "drop_b", ["do 5 %", "5–10 %", "10–20 %", "20 % a víc"]),
        "by_size": group(df, "size_b", ["2–10 mld. USD", "10–50 mld. USD", "nad 50 mld. USD"]),
        "by_regime": group(df[df["regime"].notna()], "regime", ["nad 200d průměrem", "pod 200d průměrem"]),
        "by_sector": group(df, "sector"),
        "by_year": group(df, "year", sorted(df["year"].unique())),
        "warnings": [
            "Survivorship bias: seznam firem je dnešní. Firmy, které mezitím zkrachovaly nebo byly převzaty, v backtestu chybí, "
            "takže výsledky propadů vycházejí lépe, než by byly ve skutečnosti.",
            "Tržní kapitalizace je přibližná (dnešní počet akcií × tehdejší cena) a měny se přepočítávají dnešními kurzy. "
            "Firmy, u kterých by tak vyšla víc než 10× vyšší než dnes (velké ředění, zpětné splity), jsou vyřazené – "
            "i to výsledek mírně zkresluje.",
            "Bez poplatků, daní a skluzu; nákup za páteční zavírací cenu.",
        ],
        "completed_cases": int(len(done)),
    }
    save_json(DATA / "backtest.json", doc)
    fields = ["date", "ticker", "name", "market", "sector", "chg", "mc_bn", "regime", "r1", "r4", "r12", "b1", "b4", "b12"]
    save_json(DATA / "backtest_cases.json", {"updated": doc["updated"], "fields": fields,
                                             "rows": [[None if (isinstance(v, float) and np.isnan(v)) else v for v in r]
                                                      for r in df[fields].itertuples(index=False, name=None)]})
    log.info("Hotovo: %s", {k: doc["overall"][k] for k in ("n", "avg_r4", "beat_r4", "avg_r12")})


if __name__ == "__main__":
    sys.exit(main())
