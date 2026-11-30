"""Positiegrootte en kosten in euro's, op basis van de accountinstellingen.

Alleen rekenwerk: het systeem heeft geen toegang tot het account en plaatst
geen orders. XAU/USD: 1 lot = `contract_oz` ounce, dus $1 koersbeweging is
`lots * contract_oz` dollar.
"""
import math

DEFAULT = {"balance": 100, "risk_pct": 1, "leverage": 500, "contract_oz": 100, "min_lot": 0.01,
           "lot_step": 0.01, "spread_normal_usd": 0.30, "spread_news_usd": 1.50, "currency": "EUR",
           "stop_out_pct": 50}


def account(cfg):
    a = dict(DEFAULT)
    a.update({k: v for k, v in (cfg.get("account") or {}).items() if not k.startswith("_")})
    return a


def _to_acc(usd, eurusd, acc):
    """Dollarbedrag omrekenen naar de accountvaluta."""
    if acc["currency"] == "USD" or not eurusd:
        return usd
    return usd / eurusd


def size(acc, entry, stop, target, price, eurusd, news=False):
    """Lotsize en bedragen voor één trade.

    Het risico per lot is de afstand tot de stop plus de spread (die betaal je
    bij instap). Lots worden naar beneden afgerond, nooit naar boven.
    """
    if entry is None or stop is None or not price:
        return None
    spread = acc["spread_news_usd"] if news else acc["spread_normal_usd"]
    oz = acc["contract_oz"]
    risk_dist = abs(entry - stop) + spread
    risk_budget = budget(acc)
    per_lot_loss = _to_acc(risk_dist * oz, eurusd, acc)
    raw = risk_budget / per_lot_loss if per_lot_loss else 0
    step = acc["lot_step"]
    lots = math.floor(raw / step + 1e-9) * step
    lots = round(lots, 2)
    too_small = lots < acc["min_lot"]
    if too_small:
        lots = acc["min_lot"]
        # binnen het maximum (risk_max_eur) is de kleinste positie wel acceptabel
        max_b = acc.get("risk_max_eur")
        if max_b and _to_acc(risk_dist * oz * lots, eurusd, acc) <= float(max_b):
            too_small = False

    def money(l):
        loss = _to_acc(risk_dist * oz * l, eurusd, acc)
        gain = _to_acc(max(0.0, abs(target - entry) - spread) * oz * l, eurusd, acc) if target else None
        margin = _to_acc(l * oz * price / acc["leverage"], eurusd, acc)
        return loss, gain, margin

    loss, gain, margin = money(lots)
    loss01, _, margin01 = money(0.1)
    return {
        "lots": lots, "risk_budget": risk_budget, "loss": loss, "gain": gain,
        "spread_cost": _to_acc(spread * oz * lots, eurusd, acc), "spread_usd": spread,
        "margin": margin, "margin_pct": margin / acc["balance"] * 100 if acc["balance"] else None,
        "per_dollar": _to_acc(oz * lots, eurusd, acc), "too_small": too_small,
        "loss_01": loss01, "margin_01": margin01, "currency": acc["currency"],
    }


def budget(acc):
    """Risico per trade: vast bedrag (risk_eur) of percentage van het saldo (risk_pct)."""
    if acc.get("risk_eur"):
        return float(acc["risk_eur"])
    return acc["balance"] * acc["risk_pct"] / 100


def streak(acc, n=4):
    """Saldo na n verliezen op rij met het ingestelde risico."""
    if acc.get("risk_eur"):
        return max(0.0, acc["balance"] - n * float(acc["risk_eur"]))
    return acc["balance"] * (1 - acc["risk_pct"] / 100) ** n


def money(x, cur="EUR"):
    if x is None:
        return "n.b."
    sym = "€" if cur == "EUR" else "$"
    return f"{sym}{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def lots_str(lots):
    return f"{lots:.2f}".replace(".", ",") + " lot"


def describe(sz, acc):
    """Eén regel met de bedragen voor in de plantekst."""
    if not sz:
        return ""
    cur = acc["currency"]
    s = (f"{lots_str(sz['lots'])}: risico {money(sz['loss'], cur)}"
         + (f", mogelijke winst {money(sz['gain'], cur)}" if sz["gain"] is not None else "")
         + f", spread ±{money(sz['spread_cost'], cur)}, marge {money(sz['margin'], cur)}.")
    if sz["too_small"]:
        limit = acc.get("risk_max_eur") or sz["risk_budget"]
        s += (f" Let op: zelfs de kleinste positie ({lots_str(acc['min_lot'])}) riskeert hier "
              f"{money(sz['loss'], cur)}, meer dan je maximum van {money(limit, cur)}.")
    return s


def warnings(acc):
    out = []
    b, cur = budget(acc), acc["currency"]
    pct = b / acc["balance"] * 100 if acc["balance"] else 100
    if pct > 5:
        n = int(acc["balance"] // b) if b else 0
        out.append(f"Je risico is {money(b, cur)} per trade: {pct:.0f}% van je saldo van {money(acc['balance'], cur)}. "
                   + (f"Na {n} {'verlies' if n == 1 else 'verliezen'} op rij is er nog "
                      f"{money(acc['balance'] - n * b, cur)} over." if n else
                      "Eén verlies kan je hele saldo kosten."))
    return out
