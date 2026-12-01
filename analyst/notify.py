"""Meldingen naar je iPhone via ntfy (https://ntfy.sh).

Het kanaal (topic) staat als geheim NTFY_TOPIC in GitHub. Zonder topic wordt
er niets verstuurd en alleen gelogd.
"""
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .util import FetchError, http_json

DAGEN = ["ma", "di", "wo", "do", "vr", "za", "zo"]


def quiet(now, cfg):
    """True als er nu geen meldingen gestuurd mogen worden (stille uren).

    Elke regel geldt voor de nacht ná de genoemde dagen: start vóór 12:00 betekent
    na middernacht (dus de volgende kalenderdag), het einde valt altijd op de volgende dag.
    """
    rules = (cfg.get("notifications") or {}).get("quiet_hours") or []
    tz = ZoneInfo(cfg.get("timezone", "Europe/Amsterdam"))
    loc = now.astimezone(tz)
    for rule in rules:
        sh, sm = (int(x) for x in rule["start"].split(":"))
        eh, em = (int(x) for x in rule["end"].split(":"))
        for back in (0, 1):
            d = (loc - timedelta(days=back)).date()
            if DAGEN[d.weekday()] not in rule["nights"]:
                continue
            start_day = d if sh >= 12 else d + timedelta(days=1)
            start = datetime(start_day.year, start_day.month, start_day.day, sh, sm, tzinfo=tz)
            end_day = d + timedelta(days=1)
            end = datetime(end_day.year, end_day.month, end_day.day, eh, em, tzinfo=tz)
            if start <= loc < end:
                return True
    return False


def send(title, message, click=None, priority=3, tags=None):
    topic = os.environ.get("NTFY_TOPIC")
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    if not topic:
        print(f"[melding niet verstuurd: geen NTFY_TOPIC] {title} — {message}")
        return False
    payload = {"topic": topic, "title": title, "message": message, "priority": priority}
    if click:
        payload["click"] = click
        payload["actions"] = [{"action": "view", "label": "Open rapport", "url": click}]
    if tags:
        payload["tags"] = tags
    try:
        http_json(server + "/", payload=payload, timeout=15, retries=2)
        return True
    except FetchError as e:
        print(f"WAARSCHUWING: melding mislukt ({e})")
        return False
