# Propadlíci

Osobní webová aplikace, která každý týden najde akcie s největším propadem a růstem
na trhu USA a Evropy, nechá AI (Claude) zjistit proč, sleduje, jestli se vyplatilo
kupovat „když byly dole“, simuluje pravidelné investování a eviduje tvoje nákupy.

> Důvody a kategorie jsou odhad AI ze zpráv, ne investiční doporučení.

## Jak to funguje

```
GitHub Actions (pátek 21:30 UTC)
  └─ scripts/update.py
       ├─ seznam akcií: NASDAQ Trader (USA) + data/universe_eu.csv (Evropa)
       ├─ ceny: yfinance (hromadně po dávkách, keš v .cache/)
       ├─ zprávy: yfinance (+ volitelně Finnhub) → Claude API → důvod + barva/typ
       └─ zapíše data/*.json a commitne je do repa
GitHub Pages
  └─ index.html + app.js + style.css čtou jen data/*.json
```

| Soubor | Obsah |
|---|---|
| `data/weeks.json` | týdny s propady a růsty, historie cen, výnosy po 1–12 týdnech, verdikty |
| `data/market.json` | indexy, sektory USA, AI shrnutí týdne |
| `data/calendar.json` | nadcházející výsledky firem |
| `data/fx.json` | kurzy do EUR (aktuální + týdenní historie) |
| `data/prices.json` | týdenní ceny sledovaných akcií a ETF (portfolio, simulace) |
| `data/watchlist.json` | tvoje pozice – exportuješ ze stránky Moje nákupy |
| `data/universe_eu.csv` | evropské tickery ve formátu Yahoo – můžeš doplňovat |
| `data/meta_cache.json` | keš názvů, sektorů a počtu akcií (zrychluje běh) |
| `config.json` | počty, filtry, model, simulace |

## Nastavení krok za krokem

1. **Vytvoř repozitář** na GitHubu (např. `propadlici`, může být soukromý – Pages ale
   u soukromých repozitářů vyžadují placený účet; jinak zvol veřejný).
2. **Nahraj soubory** z této složky:
   ```powershell
   git init
   git add .
   git commit -m "Propadlíci"
   git branch -M main
   git remote add origin https://github.com/<tvuj-ucet>/propadlici.git
   git push -u origin main
   ```
3. **Přidej API klíč:** Settings → Secrets and variables → Actions → *New repository secret*
   - `ANTHROPIC_API_KEY` – klíč z [console.anthropic.com](https://console.anthropic.com)
   - volitelně `FINNHUB_API_KEY` – zdarma z [finnhub.io](https://finnhub.io) (víc zpráv u akcií z USA)

   Klíč nikdy nedávej do kódu ani do frontendu.
4. **Povol zápis pro Actions:** Settings → Actions → General → *Workflow permissions* →
   **Read and write permissions** → Save.
5. **Zapni GitHub Pages:** Settings → Pages → *Source: Deploy from a branch* →
   Branch `main`, složka `/ (root)` → Save. Za minutu bude web na
   `https://<tvuj-ucet>.github.io/propadlici/`.
6. **Spusť workflow ručně:** Actions → *Týdenní aktualizace* → *Run workflow*.
   Při prvním spuštění můžeš do pole *backfill* zadat `8` (doplní 8 týdnů, pokud ještě
   nejsou). AI důvody se dělají jen pro poslední 2 týdny – starší zprávy už nejsou dostupné.
   Běh trvá zhruba 10–20 minut.
7. Dál už se vše děje samo každý pátek večer.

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

Užitečné přepínače skriptu:

- `--no-ai` – bez volání Claude API (jen ceny a výběry)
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

## Úprava nastavení (`config.json`)

| Klíč | Význam |
|---|---|
| `pocet_propadu`, `pocet_rustu` | kolik akcií vybrat (výchozí 8 + 8) |
| `min_trzni_kapitalizace_usd` | filtr proti malým firmám (výchozí 2 mld. USD) |
| `min_prumerny_denni_objem_usd` | min. průměrný denní obrat (výchozí 1 mil. USD) |
| `model` | `claude-haiku-5-5` (levný) nebo `claude-sonnet-5-5` (přesnější) |
| `ai_tydny_zpet` | pro kolik posledních týdnů dělat AI analýzu |
| `davka_tickeru`, `pauza_mezi_davkami_s` | velikost dávky pro yfinance a pauza mezi dávkami |
| `simulace_castka_eur`, `simulace_poplatek_smena_pct` | výchozí hodnoty simulace |
| `benchmark_usa`, `benchmark_evropa` | s čím se srovnává (SPY, ^STOXX) |
| `indexy`, `sektory_usa` | co se ukazuje v přehledu trhu |

Evropské akcie doplníš do `data/universe_eu.csv` (formát Yahoo, např. `SAP.DE`, `CEZ.PR`).

## Barvy a typy

**Propady:** 🟢 zelená = padá celé odvětví/trh nebo firma splnila očekávání a stejně spadla ·
🟡 žlutá = smíšené zprávy nebo nejasná příčina · 🔴 červená = snížený výhled, účetní problémy,
vyšetřování, odchod CEO, ztráta zákazníka, nedostatek peněz, emise akcií.

**Růsty:** výsledky · zprávy firmy · odvětví/trh · převzetí · spekulace · nejasné.

**Verdikt** „Vyplatilo se koupit?“ / „Pokračoval růst?“: po 4 týdnech ANO, pokud akcie
porazila benchmark (SPY pro USA, STOXX 600 pro Evropu), jinak NE.

## Moje nákupy

Ukládají se jen v prohlížeči (localStorage). Tlačítko **Exportovat** stáhne zálohu
`nakupy.json` a `watchlist.json`. `watchlist.json` nahraj do `data/` v repu – skript pak
stahuje ceny a termíny výsledků i u akcií, které nebyly mezi výběry. Zálohu načteš zpět
tlačítkem Importovat (třeba na jiném zařízení).
