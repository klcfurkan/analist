"""Meldingen naar je iPhone via ntfy (https://ntfy.sh).

Het kanaal (topic) staat als geheim NTFY_TOPIC in GitHub. Zonder topic wordt
er niets verstuurd en alleen gelogd.
"""
import os

from .util import FetchError, http_json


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
