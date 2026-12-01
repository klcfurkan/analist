"""Kennis per type event: wat het meet, hoe het meestal doorwerkt op goud en
welke afwijking van de verwachting telt als 'betekenisvol'.

polarity: +1 = een hoger cijfer dan verwacht is meestal goed voor de dollar
          (havikachtig) en dus meestal negatief voor goud.
          -1 = omgekeerd (bijv. werkloosheid: hoger = slechter voor de dollar).
           0 = geen cijfer om te vergelijken (speeches, statements).
threshold: vuistregel voor een betekenisvolle afwijking, in de eenheid van
           Forex Factory. Deze waarden zijn NIET gekalibreerd op historische
           data; dat gebeurt pas in de backtestfase.
weight:    hoe zwaar het event meetelt als er meerdere tegelijk uitkomen.
bls:       (serie, berekening) als het werkelijke cijfer automatisch bij de BLS
           op te halen is. pct_mm = maandmutatie, pct_yy = jaarmutatie,
           diff = verschil met vorige maand, level = niveau.
"""
import re

INFL = "inflatie"
LABOR = "arbeidsmarkt"
GROWTH = "groei"
FED = "Fed"
SENT = "sentiment"

CATALOG = [
    # key, regex, groep, polarity, threshold, weight, rank, bls, uitleg
    ("core_cpi_mm", r"^Core CPI m/m", INFL, 1, 0.1, 1.0, 100, ("CUSR0000SA0L1E", "pct_mm"),
     "Kerninflatie (zonder voedsel en energie) per maand. Belangrijkste inflatiecijfer voor de Fed. "
     "Hoger dan verwacht → minder kans op renteverlagingen → sterkere dollar en hogere rente → meestal druk op goud."),
    ("cpi_mm", r"^CPI m/m", INFL, 1, 0.1, 0.8, 95, ("CUSR0000SA0", "pct_mm"),
     "Totale consumentenprijsinflatie per maand. Hoger dan verwacht werkt meestal negatief voor goud via rente en dollar."),
    ("core_cpi_yy", r"^Core CPI y/y", INFL, 1, 0.1, 0.5, 80, ("CUUR0000SA0L1E", "pct_yy"),
     "Kerninflatie op jaarbasis."),
    ("cpi_yy", r"^CPI y/y", INFL, 1, 0.1, 0.5, 80, ("CUUR0000SA0", "pct_yy"),
     "Totale inflatie op jaarbasis."),
    ("nfp", r"^Non-Farm Employment Change", LABOR, 1, 50, 1.0, 100, ("CES0000000001", "diff"),
     "Banengroei buiten de landbouw (Non-Farm Payrolls). Sterker dan verwacht → sterkere dollar, minder kans op "
     "renteverlagingen → meestal negatief voor goud. Revisies van vorige maanden kunnen de reactie veranderen."),
    ("unemployment", r"^Unemployment Rate", LABOR, -1, 0.1, 0.7, 90, ("LNS14000000", "level"),
     "Werkloosheidspercentage. Hoger dan verwacht → zwakkere economie, meer kans op renteverlagingen → meestal positief voor goud."),
    ("ahe_mm", r"^Average Hourly Earnings m/m", LABOR, 1, 0.1, 0.6, 85, ("CES0500000003", "pct_mm"),
     "Loongroei per uur. Hoger dan verwacht wijst op inflatiedruk → meestal negatief voor goud."),
    ("core_ppi_mm", r"^Core PPI m/m", INFL, 1, 0.2, 0.6, 75, ("WPSFD49104", "pct_mm"),
     "Producentenprijzen zonder voedsel en energie. Voorloper van consumenteninflatie."),
    ("ppi_mm", r"^PPI m/m", INFL, 1, 0.2, 0.5, 70, ("WPSFD4", "pct_mm"),
     "Producentenprijzen (final demand)."),
    ("core_pce_mm", r"^Core PCE Price Index m/m", INFL, 1, 0.1, 1.0, 95, None,
     "Kern-PCE: de inflatiemaatstaf waar de Fed haar doel op baseert. Vaak deels voorspelbaar uit CPI/PPI."),
    ("pce_mm", r"^PCE Price Index m/m", INFL, 1, 0.1, 0.6, 75, None,
     "Totale PCE-inflatie per maand."),
    ("gdp", r"GDP q/q", GROWTH, 1, 0.3, 0.6, 75, None,
     "Economische groei per kwartaal (geannualiseerd). Sterker dan verwacht → sterkere dollar → meestal negatief voor goud."),
    ("gdp_price", r"GDP Price Index", INFL, 1, 0.2, 0.4, 55, None,
     "Prijsindex binnen de GDP-cijfers."),
    ("core_retail", r"^Core Retail Sales m/m", GROWTH, 1, 0.3, 0.6, 75, None,
     "Detailhandelsverkopen zonder auto's. Sterke consumptie → sterkere dollar → meestal negatief voor goud."),
    ("retail", r"^Retail Sales m/m", GROWTH, 1, 0.3, 0.6, 75, None,
     "Detailhandelsverkopen per maand."),
    ("ism_mfg", r"^ISM Manufacturing PMI", GROWTH, 1, 1.0, 0.5, 70, None,
     "Inkoopmanagersindex industrie (boven 50 = groei)."),
    ("ism_srv", r"^ISM Services PMI", GROWTH, 1, 1.0, 0.5, 70, None,
     "Inkoopmanagersindex diensten, de grootste sector van de VS."),
    ("ism_prices", r"^ISM .*Prices", INFL, 1, 2.0, 0.4, 60, None,
     "Prijscomponent van de ISM-index: signaal voor inflatiedruk."),
    ("jolts", r"^JOLTS Job Openings", LABOR, 1, 0.2, 0.5, 65, None,
     "Aantal openstaande vacatures (in miljoenen). Krappere arbeidsmarkt → meestal negatief voor goud."),
    ("adp", r"^ADP Non-Farm Employment Change", LABOR, 1, 40, 0.5, 65, None,
     "Banengroei volgens ADP (private sector). Minder betrouwbare voorspeller van NFP, maar beweegt de markt."),
    ("claims", r"^Unemployment Claims", LABOR, -1, 15, 0.5, 60, None,
     "Wekelijkse nieuwe WW-aanvragen (in duizenden). Hoger dan verwacht → zwakkere arbeidsmarkt → meestal positief voor goud."),
    ("eci", r"^Employment Cost Index", INFL, 1, 0.1, 0.6, 70, None,
     "Loonkostenindex per kwartaal: breed beeld van looninflatie."),
    ("uom_infl", r"UoM Inflation Expectations", INFL, 1, 0.2, 0.4, 55, None,
     "Inflatieverwachting van consumenten (Universiteit van Michigan)."),
    ("uom_sent", r"UoM Consumer Sentiment", SENT, 1, 2.0, 0.3, 50, None,
     "Consumentenvertrouwen (Universiteit van Michigan)."),
    ("cb_conf", r"CB Consumer Confidence", SENT, 1, 3.0, 0.3, 50, None,
     "Consumentenvertrouwen (Conference Board)."),
    ("durable", r"Durable Goods Orders m/m", GROWTH, 1, 0.5, 0.3, 45, None,
     "Orders voor duurzame goederen. Erg volatiel cijfer."),
    ("flash_pmi", r"^Flash .*PMI", GROWTH, 1, 1.0, 0.3, 45, None,
     "Voorlopige inkoopmanagersindex (S&P Global)."),
    ("regional", r"(Empire State|Philly Fed)", GROWTH, 1, 5.0, 0.3, 40, None,
     "Regionale industrie-index."),
    ("fed_rate", r"^Federal Funds Rate", FED, 1, 0.25, 1.0, 100, None,
     "Rentebesluit van de Fed. Een verrassing ten opzichte van de verwachting is zeldzaam maar zeer invloedrijk; "
     "meestal draait de reactie om de toon van het statement en de persconferentie."),
    ("fomc_statement", r"^FOMC Statement", FED, 0, None, 1.0, 99, None,
     "Beleidsverklaring van de Fed. Havikachtige toon (minder renteverlagingen) is meestal negatief voor goud, "
     "duifachtige toon positief."),
    ("fomc_press", r"^FOMC Press Conference", FED, 0, None, 0.8, 98, None,
     "Persconferentie van de Fed-voorzitter na het rentebesluit. Kan de eerste reactie op het statement omdraaien."),
    ("fomc_minutes", r"^FOMC Meeting Minutes", FED, 0, None, 0.5, 70, None,
     "Notulen van de vorige Fed-vergadering."),
    ("fomc_projections", r"^FOMC Economic Projections", FED, 0, None, 0.8, 97, None,
     "Rente- en economische projecties van de Fed ('dot plot')."),
    ("fed_chair", r"^Fed Chair .*(Speaks|Testifies)", FED, 0, None, 0.7, 85, None,
     "Toespraak of verhoor van de Fed-voorzitter. Geen cijfer: de reactie hangt af van de toon."),
    ("fed_speaker", r"(FOMC Member|Fed Governor|Fed Vice Chair).*(Speaks|Testifies)", FED, 0, None, 0.3, 40, None,
     "Toespraak van een Fed-bestuurder."),
    # ---- algemene namen, vooral voor cijfers uit andere landen (na de specifieke US-namen)
    ("cb_rate", r"(Refinancing Rate|Bank Rate|Cash Rate|Overnight Rate|Policy Rate|Deposit Facility Rate|"
                r"Libor Rate|Interest Rate Decision)", FED, 1, 0.25, 1.0, 95, None,
     "Rentebesluit van een centrale bank. Hoger dan verwacht maakt de munt meestal sterker."),
    ("f_claimant", r"Claimant Count", LABOR, -1, 10, 0.6, 70, None,
     "Aantal nieuwe uitkeringsaanvragen (VK). Hoger dan verwacht is meestal slecht voor de munt."),
    ("f_employment", r"Employment Change", LABOR, 1, 20, 0.8, 80, None,
     "Banengroei. Sterker dan verwacht maakt de munt meestal sterker."),
    ("f_earnings", r"(Average Earnings|Wage Price|Average Cash Earnings)", INFL, 1, 0.2, 0.6, 70, None,
     "Loongroei: wijst op inflatiedruk."),
    ("f_cpi", r"CPI", INFL, 1, 0.1, 0.9, 90, None,
     "Inflatie. Hoger dan verwacht maakt renteverhogingen waarschijnlijker en de munt meestal sterker."),
    ("f_gdp", r"GDP", GROWTH, 1, 0.2, 0.7, 75, None,
     "Economische groei."),
    ("f_retail", r"Retail Sales", GROWTH, 1, 0.5, 0.5, 60, None,
     "Detailhandelsverkopen."),
    ("f_pmi", r"PMI", GROWTH, 1, 1.0, 0.4, 50, None,
     "Inkoopmanagersindex (boven 50 = groei)."),
]

_COMPILED = [(re.compile(rx, re.I), dict(key=k, group=g, polarity=p, threshold=t, weight=w, rank=r,
                                          bls=b, explain=e))
             for (k, rx, g, p, t, w, r, b, e) in CATALOG]

OTHER = dict(key="other", group="overig", polarity=0, threshold=None, weight=0.3, rank=30, bls=None,
             explain="Geen vaste regel voor dit event. Het systeem kijkt alleen naar de prijsreactie.")


# korte omschrijving in gewone taal, voor de samenvatting bovenaan een rapport
PLAIN = {
    "core_cpi_mm": "de kerninflatie (prijsstijging zonder voedsel en energie)",
    "cpi_mm": "de inflatie (prijsstijging per maand)",
    "core_cpi_yy": "de kerninflatie op jaarbasis",
    "cpi_yy": "de inflatie op jaarbasis",
    "nfp": "het aantal nieuwe banen in de VS",
    "unemployment": "de werkloosheid",
    "ahe_mm": "de loonstijging",
    "core_ppi_mm": "de producentenprijzen",
    "ppi_mm": "de producentenprijzen",
    "core_pce_mm": "de inflatiemaatstaf van de Fed (kern-PCE)",
    "pce_mm": "de PCE-inflatie",
    "gdp": "de economische groei",
    "gdp_price": "de prijsontwikkeling in de economie",
    "core_retail": "de winkelverkopen",
    "retail": "de winkelverkopen",
    "ism_mfg": "de stemming in de industrie",
    "ism_srv": "de stemming in de dienstensector",
    "ism_prices": "de prijsdruk volgens inkoopmanagers",
    "jolts": "het aantal vacatures",
    "adp": "de banengroei volgens ADP",
    "claims": "het aantal nieuwe WW-aanvragen",
    "eci": "de loonkosten",
    "uom_infl": "de inflatieverwachting van consumenten",
    "uom_sent": "het consumentenvertrouwen",
    "cb_conf": "het consumentenvertrouwen",
    "durable": "de orders voor duurzame goederen",
    "flash_pmi": "de voorlopige stemming bij inkoopmanagers",
    "regional": "een regionale industrie-index",
    "fed_rate": "het rentebesluit van de Fed",
    "fomc_statement": "de verklaring van de Fed",
    "fomc_press": "de persconferentie van de Fed",
    "fomc_minutes": "de notulen van de Fed",
    "fomc_projections": "de renteverwachtingen van de Fed",
    "fed_chair": "een toespraak van de Fed-voorzitter",
    "fed_speaker": "een toespraak van een Fed-bestuurder",
    "cb_rate": "het rentebesluit van de centrale bank",
    "f_claimant": "het aantal nieuwe uitkeringsaanvragen",
    "f_employment": "de banengroei",
    "f_earnings": "de loonstijging",
    "f_cpi": "de inflatie",
    "f_gdp": "de economische groei",
    "f_retail": "de winkelverkopen",
    "f_pmi": "de stemming bij inkoopmanagers",
}

# Een afwijking telt pas als ze minstens dit deel van de vuistregel is (zie analysis.RED_MIN_SURPRISE).
RED_FACTOR = 0.25


def bounds(title, forecast, forecast_v, unit, factor):
    """Grenzen rond de verwachting, afgerond (naar buiten toe) op de publicatienauwkeurigheid.

    Geeft None zonder cijfer of vuistregel, anders een dict met lo_v/hi_v en
    leesbare teksten lo, hi en between ('precies X' of 'tussen X en Y').
    """
    import math
    info = classify(title)
    if not (info["polarity"] and forecast_v is not None and info["threshold"]):
        return None
    f, th = forecast_v, info["threshold"] * factor
    raw = (forecast or "").replace(",", "")
    dec = len(raw.split(".")[1].rstrip("%KMBT")) if "." in raw else 0
    step = 10 ** -dec
    hi_v = round(max(math.ceil(round((f + th) / step, 6)) * step, f + step), dec)
    lo_v = round(min(math.floor(round((f - th) / step, 6)) * step, f - step), dec)
    fmt = lambda v: f"{v:.{dec}f}".replace(".", ",") + unit
    inner_lo, inner_hi = round(lo_v + step, dec), round(hi_v - step, dec)
    between = f"precies {fmt(inner_lo)}" if inner_lo == inner_hi else f"tussen {fmt(inner_lo)} en {fmt(inner_hi)}"
    return {"lo_v": lo_v, "hi_v": hi_v, "lo": fmt(lo_v), "hi": fmt(hi_v), "between": between}


def classify(title):
    for rx, info in _COMPILED:
        if rx.search(title):
            out = dict(info)
            break
    else:
        out = dict(OTHER)
    out["plain"] = PLAIN.get(out["key"], title)
    return out


_NUM = re.compile(r"^\s*([<>]?)(-?\d+(?:\.\d+)?)\s*([%KMBT]?)\s*$", re.I)


def parse_value(s):
    """'0.3%' -> (0.3, '%'), '92K' -> (92.0, 'K'), '7.49M' -> (7.49, 'M'), '' -> (None, '')."""
    if not s:
        return None, ""
    m = _NUM.match(s.replace(",", ""))
    if not m:
        return None, ""
    return float(m.group(2)), m.group(3).upper()


def fmt_value(v, unit):
    if v is None:
        return "n.b."
    dec = 0 if unit == "K" else (2 if unit == "M" else 1)
    if unit == "" and abs(v) >= 10:
        dec = 1
    s = f"{v:.{dec}f}".replace(".", ",")
    return s + unit
