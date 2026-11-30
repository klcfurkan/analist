# XAU Analist

Een analist-assistent voor goud (XAU/USD). Volgt de rode en oranje USD-events van
Forex Factory en relevant goud- en Fed-nieuws, waarschuwt je vooraf, vergelijkt na
publicatie het werkelijke cijfer met de verwachting en geeft een conclusie:
**BUY, SELL of NO TRADE**, met onderbouwing, onzekerheden en de voorwaarden
waaronder de conclusie verandert.

> Het systeem analyseert en informeert alleen. Er is geen koppeling met een
> handelsaccount; het kan nooit zelf trades plaatsen. Jij beslist.

## Wat het doet

| Moment | Rood event | Oranje event |
|---|---|---|
| **08:00** dagelijkse analyse (werkdagen) | ✓ | ✓ |
| **Waarschuwing vooraf** (standaard 30 min, instelbaar 15/30/60) met verwachting, vorige waarde en scenario's | ✓ | ✓ |
| **T+5 min**: werkelijk cijfer vs verwachting + eerste reactie van goud | ✓ | ✓ |
| **T+30 min** (FOMC: T+45): houdt de beweging stand? | ✓ | – |

Elke analyse verschijnt op het dashboard en als melding op je iPhone (ntfy).

### Hoe een conclusie tot stand komt

- **Vóór publicatie altijd NO TRADE**: de richting hangt af van het cijfer. Wel scenario's met voorwaarden.
- **Na publicatie BUY/SELL** alleen als: het cijfer duidelijk afwijkt van de verwachting, goud de verwachte
  kant op beweegt, de beweging groot genoeg is maar niet doorgeschoten (≤ 3,5× ATR M15), de spike niet voor
  meer dan de helft is teruggedraaid en er geen belangrijk niveau vlak voor de prijs ligt.
- Bij events zonder cijfer (Fed-speeches, FOMC) kijkt het systeem alleen naar een sterke, standhoudende
  prijsbeweging op het bevestigingsmoment, met kans "laag".
- **Geen quotum.** Je richtlijn van 2–3 trades per week is geen doel voor het systeem: geen goede kans = NO TRADE.
- De drempels zijn vuistregels (bijv. 0,1 procentpunt bij CPI, 50K bij NFP) en **nog niet getest op
  historische data**. Het dashboard houdt bij hoe goud bewoog na elk signaal.

## Opzet

Dezelfde opzet als de goudprijswebsite, zonder server of betaalde diensten:

```
GitHub Actions (Python, alleen standaardbibliotheek)
  plan.yml    elk kwartier (ketting, zoals de goudsite): kalender, nieuws, planning
  window.yml  gestart door de planner; voert analyses op de minuut uit
        │  schrijft JSON naar de branch `data`
        ▼
GitHub Pages (docs/)  dashboard voor je iPhone     ntfy  meldingen
```

| Data | Bron | Opmerking |
|---|---|---|
| Events, verwachting, vorige waarde | Forex Factory-weekfeed | Max. 1× per uur opgehaald; bij een fout blijft de laatste goede versie in gebruik |
| Werkelijke cijfers | BLS-API | CPI, PPI, NFP, werkloosheid, lonen. Andere events: alleen de prijsreactie |
| Live goudprijs | gold-api.com | |
| Candles (trend, ATR, niveaus) | Binance PAXG/USDT, geschaald naar spot | Of Twelve Data XAU/USD met een eigen key |
| Dollar | EUR/USD (Binance of Twelve Data) | |
| Rente | FRED (2- en 10-jaars, reëel) | Dagcijfers, één dag vertraging |
| Nieuws | Fed, ECB, BBC, NOS (RSS) | Overgenomen uit de goudprijswebsite |

**Beperkingen:** geen exacte koers of spread van je broker; de FF-feed is onofficieel; analyses en
dashboard zijn openbaar te lezen (er staan geen persoonlijke gegevens in); rapporten kunnen tot ±5 min
na de melding op het dashboard verschijnen.

## Installatie (kan volledig vanaf je iPhone)

1. **Repository openbaar maken**: Settings → General → Danger Zone → Change visibility → Public.
2. **Branch samenvoegen** in `main` (via de pull request).
3. **Dashboard aanzetten**: Settings → Pages → Source: *Deploy from a branch* → `main` / `/docs` → Save.
   Na een minuut staat het op `https://klcfurkan.github.io/analist/`.
4. **Meldingen**:
   - Installeer de app **ntfy** uit de App Store en abonneer je op je eigen kanaalnaam (lang en willekeurig).
   - Settings → Secrets and variables → Actions → New repository secret: `NTFY_TOPIC` = die kanaalnaam.
5. **BLS-key (gratis, aanbevolen)**: vraag een key aan op `data.bls.gov/registrationEngine/` en voeg hem
   toe als secret `BLS_API_KEY`. Zonder key deel je een daglimiet met andere gebruikers en kunnen
   werkelijke cijfers ontbreken.
6. **Optioneel**: `TWELVEDATA_API_KEY` (gratis key) voor echte XAU/USD-candles in plaats van PAXG.
7. **Starten**: Actions → *Planner* → Run workflow. Daarna draait hij elk kwartier vanzelf.
8. **Op je beginscherm**: open het dashboard in Safari → deel-knop → *Zet op beginscherm*.

## Instellingen

- `account`: je Vantage-account (type, valuta, saldo, risico per trade, leverage, spread, sluittijd). Alleen
  gebruikt om lotsize, risico, mogelijke winst, spreadkosten en marge in euro's uit te rekenen.
- `tactics`: welke trades het systeem uitwerkt: instappen op het nieuws (`news_entry`, met
  `news_entry_hold_minutes`), na bevestiging (`after_confirmation`) en dagtrades (`day_trade`).

In [`config.json`](config.json), aan te passen via GitHub op je iPhone:

- `warning_minutes`: waarschuwing vooraf per impact (`High` = rood, `Medium` = oranje), 15/30/60.
- `notifications`: welke meldingen je krijgt (dagelijkse analyse, waarschuwing, T+5, bevestiging, oranje events).
- `daily_report.time`: tijdstip van de dagelijkse analyse.
- `calendar.context`: niet-USD-events die als context getoond worden.

## Lokaal draaien en testen

```bash
python3 -m unittest discover -s tests -t .   # tests
python3 -m analyst run daily                 # dagelijkse analyse in ./data
python3 -m analyst plan                      # planner
```

Dashboard lokaal: serveer `docs/` met een `data`-map ernaast en open `index.html?data=data/`.

## Later (niet in deze versie)

- Historische data en backtests: zijn de beslisregels echt bruikbaar na spread en slippage?
- Werkelijke cijfers voor PCE, GDP, ISM en Retail Sales.
- Web Push vanuit het dashboard (zonder extra app).
