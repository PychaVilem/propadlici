# Propadlíci

Osobní webová aplikace, která každý týden najde akcie s největším propadem a růstem
na trhu USA a Evropy, nechá AI (Claude) zjistit proč, sleduje, jestli se vyplatilo
kupovat „když byly dole“, simuluje pravidelné investování a eviduje tvoje nákupy.

> Důvody, kategorie, reporty a analýzy jsou odhad AI ze zpráv, ne investiční doporučení.

## Jak to funguje

```
GitHub Actions
  ├─ Týdenní aktualizace (pátek 21:30 UTC) → scripts/update.py
  │    ├─ seznam akcií: NASDAQ Trader (USA) + data/universe_eu.csv (Evropa)
  │    ├─ ceny: yfinance (hromadně po dávkách, keš v .cache/), i pro akcie z data/portfolio.json
  │    ├─ zprávy: yfinance (+ volitelně Finnhub) → Claude → důvod + barva/typ
  │    ├─ podobné případy z minulosti (výpočet v Pythonu) + 1–2 věty od Claude
  │    ├─ nadcházející události ze zpráv, kontrola důvodu nákupu, osobní report
  │    └─ zapíše data/*.json a commitne je do repa
  ├─ Aktualizovat ceny (ručně) → update.py --prices-only (bez AI)
  └─ Analyzuj akcii (ručně, vstup ticker) → scripts/analyze.py
scripts/backtest.py – jednorázový 10letý backtest (bez AI), spouští se lokálně
GitHub Pages
  └─ index.html + app.js + style.css čtou jen data/*.json (žádný API klíč ve frontendu)
```

| Soubor | Obsah |
|---|---|
| `data/portfolio.json` | **tvoje nákupy a prodeje** – stáhneš tlačítkem *Uložit portfolio* a nahraješ do repa |
| `data/weeks.json` | týdny s propady a růsty, historie cen, výnosy po 1–12 týdnech, verdikty, podobné případy |
| `data/prices.json` | týdenní ceny sledovaných akcií a ETF + denní ceny pozic od data nákupu |
| `data/market.json` | indexy, sektory USA, heatmapa největších firem, AI shrnutí týdne |
| `data/calendar.json` | výsledky firem (Yahoo) a další události ze zpráv (Claude, s odkazem na zdroj) |
| `data/checks.json` | kontrola „Proč kupuju“ u otevřených pozic (✅ / ⚠️ / ❌) |
| `data/reports.json` | týdenní osobní reporty a „Co si zaslouží pozornost“ |
| `data/analyses.json` | analýzy na vyžádání (workflow *Analyzuj akcii*) |
| `data/backtest.json`, `data/backtest_cases.json` | výsledky backtestu a jednotlivé případy |
| `data/usage.json` | spotřeba tokenů a cena každého běhu AI |
| `data/fx.json` | kurzy do EUR (aktuální + týdenní historie) |
| `data/tickers.json` | seznam všech akcií pro našeptávání ve formuláři |
| `data/universe_eu.csv` | evropské tickery ve formátu Yahoo – můžeš doplňovat |
| `data/meta_cache.json` | keš názvů, sektorů a počtu akcií (zrychluje běh) |
| `config.json` | počty, filtry, modely, ceny modelů, simulace, heatmapa |

## Nastavení krok za krokem

1. **Vytvoř repozitář** na GitHubu (např. `propadlici`). Pages u soukromých repozitářů
   vyžadují placený účet; u veřejného repozitáře počítej s tím, že `data/portfolio.json`
   uvidí každý.
2. **Nahraj soubory** z této složky (`git push`).
3. **Přidej API klíč:** Settings → Secrets and variables → Actions → *New repository secret*
   - `ANTHROPIC_API_KEY` – klíč z [console.anthropic.com](https://console.anthropic.com)
   - volitelně `FINNHUB_API_KEY` – zdarma z [finnhub.io](https://finnhub.io) (víc zpráv u akcií z USA)

   Klíč nikdy nedávej do kódu ani do frontendu – AI se volá jen ve skriptech v GitHub Actions.
4. **Povol zápis pro Actions:** Settings → Actions → General → *Workflow permissions* →
   **Read and write permissions** → Save.
5. **Zapni GitHub Pages:** Settings → Pages → *Source: Deploy from a branch* →
   Branch `main`, složka `/ (root)` → Save.
6. **Spusť workflow ručně:** Actions → *Týdenní aktualizace* → *Run workflow*.
7. **Backtest** (jednou, lokálně – trvá 20–60 minut):
   ```powershell
   python scripts/backtest.py
   ```
   Pak commitni `data/backtest.json` a `data/backtest_cases.json`. Z nich se počítají i podobné případy.

## Moje nákupy → `data/portfolio.json`

Nákupy zadáváš na stránce **Moje nákupy**. Ticker našeptává podle tickeru i názvu
(„nvidia“ → NVDA, „cez“ → CEZ.PR), u evropských akcií ukáže burzu a měnu. Když nevyplníš
cenu, doplní se zavírací cena v den nákupu (hned, pokud ji aplikace má, jinak při příští
aktualizaci). Pole **Proč kupuju** Claude každý pátek porovná s novými zprávami.

Nákupy se nejdřív uloží jen v prohlížeči. Aby je viděl skript (ceny, výnosy, kontrola
důvodu, report) i jiné zařízení:

1. Na stránce Moje nákupy klikni na **Uložit portfolio** – stáhne se `portfolio.json`.
2. Na GitHubu otevři repozitář → složka `data` → **Add file → Upload files**.
3. Přetáhni tam `portfolio.json` (přepíše starý) → **Commit changes**.
4. Volitelně: Actions → **Aktualizovat ceny** → *Run workflow* (ceny se stáhnou hned,
   nemusíš čekat na pátek; běží pár minut a bez AI).

Při načtení stránky se nákupy z prohlížeče spojí s `portfolio.json` podle id. Platí verze
z `portfolio.json`, pokud jsi ten záznam v prohlížeči mezitím nezměnil (pak platí novější).
Když máš v prohlížeči změny, které v souboru nejsou, stránka tě na to upozorní.

## Analýza akcie na vyžádání

Actions → **Analyzuj akcii** → *Run workflow* → zadej ticker (např. `NVDA`, `SAP.DE`). Jde to
i z mobilní aplikace GitHub. Za pár minut je výsledek na stránce Moje nákupy v sekci
**Moje analýzy**: tři scénáře, argumenty proti nákupu a odkazy na zdroje.

## Lokální test

```powershell
pip install -r requirements.txt
```
```powershell
$env:ANTHROPIC_API_KEY = "sk-ant-..."
```
```powershell
python scripts/update.py --backfill 8
```
```powershell
python -m http.server 8000
```
Pak otevři <http://localhost:8000>. (Přímé otevření `index.html` přes `file://` nefunguje,
prohlížeč nedovolí načíst JSON.)

Užitečné přepínače `update.py`:

- `--no-ai` – bez volání Claude API (jen ceny a výběry)
- `--prices-only` – jen ceny portfolia, kurzy a výnosy (bez výběru a bez AI)
- `--backfill N` – doplní posledních N týdnů, které ještě v datech nejsou
- `--force` – znovu vybere akcie i u existujících týdnů (přepíše je)

**Chyba `CERTIFICATE_VERIFY_FAILED` na Windows** (antivirus kontroluje HTTPS): vytvoř
soubor s certifikáty systému a nastav na něj proměnné `SSL_CERT_FILE`,
`REQUESTS_CA_BUNDLE` a `CURL_CA_BUNDLE`:
```powershell
python -c "import ssl,certifi;p=[open(certifi.where()).read()]+[ssl.DER_cert_to_PEM_cert(c) for s in ('ROOT','CA') for c,e,t in ssl.enum_certificates(s) if e=='x509_asn'];open('ca.pem','w').write(''.join(p))"
```
```powershell
$env:SSL_CERT_FILE="$PWD\ca.pem"; $env:REQUESTS_CA_BUNDLE="$PWD\ca.pem"; $env:CURL_CA_BUNDLE="$PWD\ca.pem"
```

## AI: pravidla a náklady

- Claude dostává jen data, která skript stáhne (ceny, titulky, souhrny, odkazy). Nesmí
  vymýšlet čísla ani události; odkazy, které nebyly v podkladech, skript zahodí.
- Žádné předpovědi ceny ani doporučení koupit/prodat – jen vysvětlení, scénáře a fakta.
- Odpovědi jsou vždy validovaný JSON. Při chybě jedno opakování, pak „AI analýza selhala“.
- `model_klasifikace` (claude-haiku-5-5): důvody pohybů, podobné případy, události, kontrola důvodu nákupu.
- `model_shrnuti` (claude-sonnet-5-5): týdenní osobní report a analýzy na vyžádání.
- Spotřeba tokenů a cena každého běhu se zapisuje do `data/usage.json`; patička stránky
  ukazuje součet za aktuální měsíc. Ceny modelů (USD za 1M tokenů) jsou v `config.json`
  v `ceny_usd_za_mtok` – když se změní ceník, uprav je tam.

## Úprava nastavení (`config.json`)

| Klíč | Význam |
|---|---|
| `pocet_propadu`, `pocet_rustu` | kolik akcií vybrat (výchozí 8 + 8) |
| `min_trzni_kapitalizace_usd` | filtr proti malým firmám (výchozí 2 mld. USD) |
| `min_prumerny_denni_objem_usd` | min. průměrný denní obrat (výchozí 1 mil. USD) |
| `model_klasifikace`, `model_shrnuti` | modely Claude (viz výše) |
| `ceny_usd_za_mtok` | cena vstupu a výstupu za 1M tokenů pro výpočet nákladů |
| `ai_tydny_zpet` | pro kolik posledních týdnů dělat AI analýzu |
| `davka_tickeru`, `pauza_mezi_davkami_s` | velikost dávky pro yfinance a pauza mezi dávkami |
| `simulace_castka_eur`, `simulace_poplatek_smena_pct` | výchozí hodnoty simulace |
| `benchmark_usa`, `benchmark_evropa` | s čím se srovnává (SPY, ^STOXX) |
| `indexy`, `sektory_usa` | co se ukazuje v přehledu trhu |
| `heatmapa` | firmy v heatmapě na Přehledu |
| `github_repo` | `uzivatel/repozitar` – pro odkaz na workflow Analyzuj akcii |

Evropské akcie doplníš do `data/universe_eu.csv` (formát Yahoo, např. `SAP.DE`, `CEZ.PR`).

## Barvy, typy a štítky

**Propady:** 🟢 zelená = padá celé odvětví/trh nebo firma splnila očekávání a stejně spadla ·
🟡 žlutá = smíšené zprávy nebo nejasná příčina · 🔴 červená = snížený výhled, účetní problémy,
vyšetřování, odchod CEO, ztráta zákazníka, nedostatek peněz, emise akcií.

**Růsty:** výsledky · zprávy firmy · odvětví/trh · převzetí · spekulace · nejasné.

**Verdikt** „Vyplatilo se koupit?“ / „Pokračoval růst?“: po 4 týdnech ANO, pokud akcie
porazila benchmark (SPY pro USA, STOXX 600 pro Evropu), jinak NE.

**Štítky u pozic:** ✅ důvod nákupu platí · ⚠️ něco se změnilo · ❌ důvod neplatí ·
📅 výsledky do 14 dní · 🔻 pokles přes 10 % za týden.

**Podobné případy:** pro každý propad skript najde 10 nejbližších uzavřených případů
z backtestu a dřívějších výběrů (stejný sektor, propad ±5 p. b., stejná barva, podobná
velikost firmy – vážená vzdálenost) a ukáže, kolikrát byly po 4 týdnech nahoře.

**Backtest:** pozor na *survivorship bias* – seznam firem je dnešní, zkrachovalé a převzaté
firmy chybí, takže výsledky propadů vycházejí lépe než ve skutečnosti.
