"""Opdrachtregel.

  python -m analyst plan     Kalender, nieuws en marktbeeld bijwerken en de
                             planning maken (draait elk kwartier).
  python -m analyst window   Blijft actief en voert analyses precies op tijd uit
                             zolang er momenten binnen de horizon liggen.
  python -m analyst run ID   Eén moment direct uitvoeren (test), bijv. 'daily'.
  python -m analyst selftest Geheimen en bronnen controleren (stuurt een testmelding).

Data-map: env ANALIST_DATA (standaard ./data). Publiceren naar de data-branch
alleen met ANALIST_PUBLISH=1 (in GitHub Actions).
"""
import json
import os
import sys
import time
from datetime import timedelta
from pathlib import Path

from . import analysis, calendar, notify
from .actuals import actuals_for
from .market import Market
from .news import fetch_news
from .store import Store
from .util import FetchError, fmt_local, iso, local, now_utc, parse_iso

ROOT = Path(__file__).resolve().parent.parent
HORIZON_MIN = 90          # zo ver vooruit kijkt de planner naar komende momenten
WINDOW_MAX_MIN = 330      # maximale looptijd van één venster (GitHub-limiet is 6 uur)


def load_cfg():
    return json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def store():
    return Store(os.environ.get("ANALIST_DATA", ROOT / "data"))


# ---------------------------------------------------------------- planner

def refresh_calendar(st, cfg, now):
    cal = st.read("calendar.json", {}) or {}
    last_ok = cal.get("fetched")
    last_try = cal.get("tried")
    every = timedelta(minutes=cfg["calendar"].get("refresh_minutes", 60))
    if last_ok and now - parse_iso(last_ok) < every:
        return cal, False
    if last_try and now - parse_iso(last_try) < timedelta(minutes=15):
        return cal, False  # na een fout niet meteen opnieuw proberen
    cal["tried"] = iso(now)
    try:
        events = calendar.normalize(calendar.fetch_ff())
        relevant, context = calendar.select(events, cfg)
        cal.update({"fetched": iso(now), "error": None, "source": "Forex Factory (weekfeed)",
                    "relevant": relevant, "context": context})
    except (FetchError, ValueError) as e:
        cal["error"] = str(e)
        print("Kalender:", e)
    st.write("calendar.json", cal)
    return cal, True


def cmd_plan():
    cfg, st, now = load_cfg(), store(), now_utc()
    st.pull()
    cal, _ = refresh_calendar(st, cfg, now)
    news = fetch_news()
    st.write("news.json", news)

    mk = st.read("market.json", {}) or {}
    if not mk.get("updated") or now - parse_iso(mk["updated"]) >= timedelta(minutes=29):
        ctx = analysis.build_context(Market.from_cfg(cfg), now, cfg)
        st.write("market.json", analysis.market_summary(ctx))

    schedule, cls = calendar.build_schedule(cal, cfg, now)
    st.write("schedule.json", {"updated": iso(now), "moments": schedule})
    done = st.read("done.json", {}) or {}
    soon = calendar.upcoming(schedule, done, now, HORIZON_MIN) + calendar.due(schedule, done, now)
    st.write("status.json", {"planner": iso(now), "calendar_error": cal.get("error"),
                             "calendar_fetched": cal.get("fetched"), "news_errors": news["errors"],
                             "next_moments": [m["id"] for m in soon[:5]]})
    st.publish("Planner: kalender, nieuws en planning")
    need = bool(soon)
    print(f"{len(schedule)} momenten gepland, {len(soon)} binnen {HORIZON_MIN} min.")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"window_needed={'true' if need else 'false'}\n")


# ---------------------------------------------------------------- analyses

def run_moment(m, cfg, st, now):
    cal = st.read("calendar.json", {}) or {}
    news = st.read("news.json", {}) or {}
    _, cls = calendar.build_schedule(cal, cfg, now)
    cluster = next((c for c in cls if c["id"] == m["cluster"]), None)
    market = Market.from_cfg(cfg)
    kind = m["kind"]

    if kind == "daily":
        ctx = analysis.build_context(market, now, cfg)
        today = local(now, cfg["timezone"]).date()
        todays = [c for c in cls if local(parse_iso(c["time"]), cfg["timezone"]).date() == today]
        ctxev = [e for e in cal.get("context", []) if local(parse_iso(e["time"]), cfg["timezone"]).date() == today]
        report = analysis.daily_report(m, now, ctx, todays, ctxev, news, cfg)
    elif cluster is None:
        print(f"Cluster {m['cluster']} niet meer in de kalender; overgeslagen.")
        return None
    elif kind in ("warning", "ready"):
        ctx = analysis.build_context(market, now, cfg)
        report = analysis.warning_report(m, now, ctx, cluster, news, cfg, kind=kind)
    elif kind in ("post", "confirm"):
        t = parse_iso(cluster["time"])
        acts, errs = {}, []
        for attempt in range(4):  # cijfers komen soms een paar minuten later binnen
            acts, errs = actuals_for(cluster["events"], t)
            wanted = sum(1 for e in cluster["events"] if analysis.ev.classify(e["title"])["bls"])
            if len(acts) >= wanted or attempt == 3:
                break
            time.sleep(45)
            now = now_utc()
        ctx = analysis.build_context(market, now, cfg)
        rx = analysis.reaction(market, t, now)
        prev = st.read(f"reports/{cluster['id']}_post.json") if kind == "confirm" else None
        report = analysis.post_report(m, now, ctx, cluster, acts, errs, rx, kind, cfg, prev)
    elif kind == "eval":
        return evaluate(m, cluster, st, market, now)
    else:
        return None

    st.write(f"reports/{report['id']}.json", report)
    idx = st.read("index.json", {"reports": []}) or {"reports": []}
    idx["reports"] = [x for x in idx["reports"] if x["id"] != report["id"]]
    idx["reports"].insert(0, {"id": report["id"], "kind": report["kind"], "created": report["created"],
                              "title": report["title"], "impact": report.get("impact"),
                              "event_time": report.get("event_time"), "cluster": report.get("cluster"),
                              "action": report["conclusion"]["action"],
                              "direction": report["conclusion"]["direction"],
                              "probability": report["conclusion"]["probability"],
                              "headline": report["conclusion"]["headline"],
                              "label": report["conclusion"].get("label"),
                              "direction_plain": report["conclusion"].get("direction_plain"),
                              "summary": (report.get("summary") or [])[:1],
                              "signal": report.get("signal")})
    idx["reports"] = idx["reports"][:300]
    idx["updated"] = iso(now)
    st.write("index.json", idx)

    n = cfg.get("notifications", {})
    wants = n.get(kind, True) and (report.get("impact") != "Medium" or n.get("medium_events", True))
    if wants:
        title, msg = analysis.notification(report, cfg)
        url = cfg["dashboard_url"].rstrip("/") + f"/#rapport/{report['id']}"
        prio = 4 if (report.get("impact") == "High" or report["conclusion"]["action"] != "NO TRADE") else 3
        notify.send(title, msg, click=url, priority=prio)
    return report


def evaluate(m, cluster, st, market, now):
    """Stille evaluatie: hoe bewoog goud na een BUY/SELL-signaal?"""
    idx = st.read("index.json", {"reports": []}) or {"reports": []}
    price = market.spot()
    changed = False
    for r in idx["reports"]:
        sig = r.get("signal")
        if r.get("cluster") != m["cluster"] or not sig or "outcome" in sig or not price:
            continue
        d = 1 if sig["action"] == "BUY" else -1
        sig["outcome"] = {"at": iso(now), "price": price, "move": (price - sig["price"]) * d,
                          "correct": (price - sig["price"]) * d > 0}
        changed = True
    if changed:
        st.write("index.json", idx)
    return None


def mark_done(st, m, now, report):
    done = st.read("done.json", {}) or {}
    done[m["id"]] = {"at": iso(now), "report": report["id"] if report else None}
    # oude regels opruimen (ouder dan 21 dagen)
    cutoff = now - timedelta(days=21)
    done = {k: v for k, v in done.items() if parse_iso(v["at"]) >= cutoff}
    st.write("done.json", done)


def cmd_window():
    cfg, st = load_cfg(), store()
    start = now_utc()
    st.write("window.json", {"started": iso(start)})
    while True:
        now = now_utc()
        if now - start > timedelta(minutes=WINDOW_MAX_MIN):
            print("Maximale looptijd bereikt; de planner start zo nodig een nieuw venster.")
            break
        st.pull()
        cal = st.read("calendar.json", {}) or {}
        schedule, _ = calendar.build_schedule(cal, cfg, now)
        done = st.read("done.json", {}) or {}
        for m in calendar.due(schedule, done, now):
            print(f"{fmt_local(now, cfg['timezone'])}: {m['id']}")
            try:
                report = run_moment(m, cfg, st, now_utc())
            except Exception as e:  # één mislukte analyse mag het venster niet stoppen
                print(f"FOUT bij {m['id']}: {e.__class__.__name__}: {e}")
                report = None
            mark_done(st, m, now_utc(), report)
            st.publish(f"Analyse {m['id']}")
            done = st.read("done.json", {}) or {}
        nxt = calendar.upcoming(schedule, done, now_utc(), HORIZON_MIN)
        if not nxt and not calendar.due(schedule, done, now_utc()):
            print("Geen momenten meer binnen de horizon; venster sluit.")
            break
        wait = (parse_iso(nxt[0]["at"]) - now_utc()).total_seconds() if nxt else 30
        time.sleep(max(5, min(60, wait)))


def cmd_run(which):
    cfg, st, now = load_cfg(), store(), now_utc()
    cal, _ = refresh_calendar(st, cfg, now)
    if not st.read("news.json"):
        st.write("news.json", fetch_news())
    schedule, cls = calendar.build_schedule(cal, cfg, now)
    if which == "daily":
        m = {"id": f"daily:{local(now, cfg['timezone']).date().isoformat()}", "kind": "daily",
             "cluster": None, "at": iso(now)}
    else:
        m = next((x for x in schedule if x["id"] == which), None)
        if not m:
            print("Onbekend moment. Beschikbaar:", ", ".join(x["id"] for x in schedule))
            return
    report = run_moment(m, cfg, st, now)
    if report:
        print(json.dumps(report["conclusion"], ensure_ascii=False, indent=1))
        st.publish(f"Handmatige analyse {m['id']}")


def cmd_selftest():
    """Controleert geheimen en bronnen zonder ze te tonen."""
    from .actuals import fetch_bls
    results = []

    def check(name, fn):
        t0 = time.time()
        try:
            msg = fn()
            results.append((True, name, msg, time.time() - t0))
        except Exception as e:
            results.append((False, name, f"{e.__class__.__name__}: {e}"[:160], time.time() - t0))

    def ntfy():
        if not os.environ.get("NTFY_TOPIC"):
            raise RuntimeError("geheim NTFY_TOPIC ontbreekt")
        cfg = load_cfg()
        if not notify.send("✅ Testmelding XAU Analist", "Meldingen werken. Tik om het dashboard te openen.",
                           click=cfg["dashboard_url"], priority=3):
            raise RuntimeError("versturen mislukt")
        return "testmelding verstuurd"

    def bls():
        if not os.environ.get("BLS_API_KEY"):
            raise RuntimeError("geheim BLS_API_KEY ontbreekt (werkt dan met gedeelde daglimiet)")
        d = fetch_bls(["LNS14000000"], now_utc().year)
        last = max(d["LNS14000000"])
        return f"key werkt (laatste werkloosheidscijfer {last[0]}-{last[1]:02d})"

    def cal():
        return f"{len(calendar.fetch_ff())} events in de weekfeed"

    def mkt():
        m = Market.from_cfg(load_cfg())
        p, h1, r = m.spot(), m.gold("1h", 50), m.rates()
        if m.errors:
            raise RuntimeError("; ".join(m.errors))
        return f"goud {p}, {len(h1)} candles, rente: {', '.join(r)}"

    check("Meldingen (ntfy)", ntfy)
    check("BLS-key", bls)
    check("Kalender (Forex Factory)", cal)
    check("Marktdata en rente", mkt)
    check("Twelve Data (optioneel)", lambda: "key ingesteld" if os.environ.get("TWELVEDATA_API_KEY")
          else "niet ingesteld: PAXG wordt gebruikt")
    print("\nSYSTEEMTEST")
    for ok, name, msg, dur in results:
        print(f"{'OK  ' if ok else 'FOUT'} {name}: {msg} ({dur:.1f}s)")


def main(argv):
    if not argv or argv[0] not in ("plan", "window", "run", "selftest"):
        print(__doc__)
        return 1
    if argv[0] == "plan":
        cmd_plan()
    elif argv[0] == "selftest":
        cmd_selftest()
    elif argv[0] == "window":
        cmd_window()
    else:
        cmd_run(argv[1] if len(argv) > 1 else "daily")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
