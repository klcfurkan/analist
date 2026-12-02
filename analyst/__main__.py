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
        mkt = Market.from_cfg(cfg)
        ctx = analysis.build_context(mkt, now, cfg)
        summ = analysis.market_summary(ctx)
        summ["paxg_offset"] = mkt.paxg_offset()   # het dashboard toont PAXG + deze correctie
        st.write("market.json", summ)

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

    if kind == "hourly":
        from . import instruments as ins
        eu = market.eurusd("1h", 2)
        h = ins.hourly(market, m["symbol"], cfg, eu[-1]["c"] if eu else None)
        nxt = next((c for c in cls if c.get("currency") and ins.PAIRS.get(c["currency"], [None])[0] == m["symbol"]
                    and parse_iso(c["time"]) > now), None)
        note = (f"Volgende nieuws: {nxt['title']} om {fmt_local(parse_iso(nxt['time']), cfg['timezone'], False)}."
                if nxt else None)
        if h:
            analysis.set_close([h], nxt["time"] if nxt else None, cfg)
        report = analysis.hourly_report(m, now, h, cfg, note)
        if nxt:
            report["cluster"] = nxt["id"]
    elif kind == "lean":
        from . import instruments as ins
        if cluster is None:
            print(f"Cluster {m['cluster']} niet meer in de kalender; overgeslagen.")
            return None
        cur = cluster.get("currency", "USD")
        syms = [ins.PAIRS[cur][0]] if cur != "USD" else \
            ["XAUUSD"] + (["BTCUSD"] if cfg.get("tactics", {}).get("btc") else [])
        eu = market.eurusd("1h", 2)
        eurusd = eu[-1]["c"] if eu else None
        report = analysis.lean_report(m, now, cluster, [ins.hourly(market, s, cfg, eurusd) for s in syms], cfg)
    elif kind == "daily":
        ctx = analysis.build_context(market, now, cfg)
        today = local(now, cfg["timezone"]).date()
        todays = [c for c in cls if local(parse_iso(c["time"]), cfg["timezone"]).date() == today]
        ctxev = [e for e in cal.get("context", []) if local(parse_iso(e["time"]), cfg["timezone"]).date() == today]
        report = analysis.daily_report(m, now, ctx, todays, ctxev, news, cfg)
    elif cluster is None:
        print(f"Cluster {m['cluster']} niet meer in de kalender; overgeslagen.")
        return None
    elif kind in ("warning", "ready") and cluster.get("currency", "USD") != "USD":
        from . import instruments as ins
        ctx = ins.context(market, ins.PAIRS[cluster["currency"]][0], now)
        eu = market.eurusd("1h", 2)
        ctx["eurusd"] = eu[-1]["c"] if eu else None
        sym = ins.PAIRS[cluster["currency"]][0]
        lean_on = cfg.get("tactics", {}).get("lean_advice", False)
        ctx["lean"] = [ins.hourly(market, sym, cfg, ctx["eurusd"])] if kind == "ready" and lean_on else []
        report = analysis.warning_report(m, now, ctx, cluster, news, cfg, kind=kind)
    elif kind in ("warning", "ready"):
        ctx = analysis.build_context(market, now, cfg)
        if cfg.get("tactics", {}).get("btc") and cluster["impact"] == "High":
            from . import instruments as ins
            ctx["btc"] = ins.context(market, "BTCUSD", now)
        if kind == "ready" and cluster["impact"] == "High" and cfg.get("tactics", {}).get("lean_advice", False):
            from . import instruments as ins
            eu = market.eurusd("1h", 2)
            eurusd = eu[-1]["c"] if eu else None
            ctx["lean"] = [ins.hourly(market, "XAUUSD", cfg, eurusd)]
            if ctx.get("btc"):
                ctx["lean"].append(ins.hourly(market, "BTCUSD", cfg, eurusd))
            ctx["lean"] = [x for x in ctx["lean"] if x]
        report = analysis.warning_report(m, now, ctx, cluster, news, cfg, kind=kind)
    elif kind in ("post", "confirm") and cluster.get("currency", "USD") != "USD":
        from . import instruments as ins
        sym = ins.PAIRS[cluster["currency"]][0]
        ctx = ins.context(market, sym, now)
        rx = analysis.reaction(market, parse_iso(cluster["time"]), now, sym)
        report = analysis.post_report(m, now, ctx, cluster, {}, [], rx, kind, cfg)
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

    return report


def notify_report(report, cfg, published=True, force=False):
    """Melding pas sturen als het rapport online staat; anders wijst de link naar niets."""
    if not report:
        return
    kind = report["kind"]
    n = cfg.get("notifications", {})
    wants = n.get(kind, True) and (report.get("impact") != "Medium" or n.get("medium_events", True))
    if wants and not force and notify.quiet(now_utc(), cfg):
        print(f"Stille uren: geen melding voor {report['id']} (wel op het dashboard).")
        wants = False
    if not wants:
        return
    title, msg = analysis.notification(report, cfg)
    url = cfg["dashboard_url"].rstrip("/") + f"/#rapport/{report['id']}"
    if not published:   # liever een melding zonder werkende link dan geen melding vlak voor het nieuws
        url = cfg["dashboard_url"]
        msg += "\n(Rapport nog niet online: opslaan mislukte.)"
    prio = 4 if (report.get("impact") == "High" or report["conclusion"]["action"] != "NO TRADE") else 3
    notify.send(title, msg, click=url, priority=prio)


HOLDS = (1, 2, 5, 15, 30)


def news_entry_test(cluster, market, cfg):
    """Meet wat 'instappen op het nieuws' had opgeleverd bij 1, 2, 5, 15 en 30 minuten vasthouden.

    Richting = de kant die het cijfer aangeeft (alleen bij een duidelijke afwijking).
    Instap = eerste koers na publicatie; kosten = spread bij nieuws. Bedragen per 0,01 lot.
    """
    from . import risk as rk
    t = parse_iso(cluster["time"])
    acts, _ = actuals_for(cluster["events"], t)
    s, _, _ = analysis.surprise(cluster, acts)
    if s is None or abs(s) < 0.5:
        return None
    side = 1 if s > 0 else -1
    m1 = market.gold("1m", 45, start=t - timedelta(minutes=2))
    t_ms = t.timestamp() * 1000
    after = [c for c in m1 if c["t"] >= t_ms]
    if len(after) < 3:
        return None
    acc = rk.account(cfg)
    entry, spread = after[0]["o"], acc["spread_news_usd"]
    eurusd = (market.eurusd("1h", 2) or [{}])[-1].get("c")
    res = {}
    for h in HOLDS:
        if len(after) >= h:
            net = side * (after[h - 1]["c"] - entry) - spread
            res[str(h)] = {"usd": round(net, 2), "eur_001": round(net / (eurusd or 1.0), 2)}
    return {"cluster": cluster["id"], "title": cluster["title"], "time": cluster["time"],
            "side": "BUY" if side > 0 else "SELL", "surprise": round(s, 2), "entry": entry, "by_min": res}


def evaluate(m, cluster, st, market, now):
    """Stille evaluatie: hoe bewoog goud na een BUY/SELL-signaal, en wat deed de nieuws-instap?"""
    idx = st.read("index.json", {"reports": []}) or {"reports": []}
    price = market.spot()
    changed = False
    if cluster is not None:
        try:
            test = news_entry_test(cluster, market, load_cfg())
        except Exception as e:  # meting mag de rest niet tegenhouden
            print(f"Meting nieuws-instap mislukt: {e}")
            test = None
        if test:
            tests = st.read("tests.json", {"news_entry": []}) or {"news_entry": []}
            tests["news_entry"] = [x for x in tests["news_entry"] if x["cluster"] != test["cluster"]] + [test]
            st.write("tests.json", tests)
    try:
        from . import track
        cal = st.read("calendar.json", {}) or {}
        ctimes = {c["id"]: c["time"] for c in calendar.clusters(cal.get("relevant", []))}
        n = track.update(st, market, load_cfg(), now, ctimes)
        print(f"Track record: {n} advies/adviezen nagerekend.")
    except Exception as e:  # nooit de rest blokkeren
        print(f"Track record mislukt: {e.__class__.__name__}: {e}")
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
            ok = st.publish(f"Analyse {m['id']}")
            notify_report(report, cfg, published=ok, force=m.get("ignore_quiet", False))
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
        ok = st.publish(f"Handmatige analyse {m['id']}")
        notify_report(report, cfg, published=ok)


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

    def markets():
        from . import instruments as ins
        m = Market.from_cfg(load_cfg())
        out = []
        for sym in ("BTCUSD", "EURUSD", "USDCAD"):
            c = ins.context(m, sym)
            if not c["price"] or not c["atr_m15"]:
                raise RuntimeError(f"{sym}: geen koers ({'; '.join(m.errors) or 'onbekend'})")
            out.append(f"{sym} {ins.fmt_price(sym, c['price'])} (kwartier {ins.fmt_dist(sym, c['atr_m15'])})")
        return ", ".join(out)

    check("Meldingen (ntfy)", ntfy)
    check("BTC en valutaparen", markets)
    check("BLS-key", bls)
    check("Kalender (Forex Factory)", cal)
    check("Marktdata en rente", mkt)
    check("Twelve Data (optioneel)", lambda: "key ingesteld" if os.environ.get("TWELVEDATA_API_KEY")
          else "niet ingesteld: PAXG wordt gebruikt")
    print("\nSYSTEEMTEST")
    for ok, name, msg, dur in results:
        print(f"{'OK  ' if ok else 'FOUT'} {name}: {msg} ({dur:.1f}s)")


def cmd_backtest(start, end, currencies="USD", impacts="High,Medium", instrument="XAU"):
    """Terugtest over een periode (YYYYMMDD YYYYMMDD), optioneel andere valuta's en impacts."""
    from . import backtest
    cfg, st = load_cfg(), store()
    cfg["calendar"]["currencies"] = [c.strip() for c in currencies.split(",") if c.strip()]
    cfg["calendar"]["impacts"] = [c.strip() for c in impacts.split(",") if c.strip()]
    res = backtest.run(cfg, Market.from_cfg(cfg), start, end, instrument=instrument)
    res["currencies"], res["impacts"], res["instrument"] = (cfg["calendar"]["currencies"],
                                                            cfg["calendar"]["impacts"], instrument)
    tag = ("" if currencies == "USD" else "_" + currencies.replace(",", "-")) + \
          ("" if instrument == "XAU" else "_" + instrument)
    if not tag:
        st.write("backtest.json", res)
    print(f"Bewaard als backtest_{start}_{end}{tag}.json")
    st.write(f"backtest_{start}_{end}{tag}.json", res)
    print(json.dumps(res["summary"], ensure_ascii=False, indent=1))
    for r in res["rows"]:   # ook in het log, als reserve
        print("RIJ " + json.dumps(r, ensure_ascii=False))
    st.publish(f"Terugtest {start}-{end}")


def cmd_lean(symbols):
    """Toont de gedwongen keuze (trend uur + dag) voor de opgegeven markten. Niet getest."""
    from . import instruments as ins
    cfg = load_cfg()
    market = Market.from_cfg(cfg)
    for sym in symbols:
        ln = ins.lean(market, sym)
        print("VOORKEUR " + json.dumps(ln, ensure_ascii=False))
        eu = market.eurusd("1h", 2)
        h = ins.hourly(market, sym, cfg, eu[-1]["c"] if eu else None)
        if h:
            m = {"id": f"hourly:{sym}:test", "symbol": sym}
            title, msg = analysis.notification(analysis.hourly_report(m, now_utc(), h, cfg), cfg)
            print("UURMELDING " + title + " | " + msg.replace("\n", " | "))
    for e in market.errors:
        print("FOUT", e)


def cmd_track():
    """Rekent openstaande adviezen na en publiceert tracker.json."""
    from . import track
    cfg, st = load_cfg(), store()
    market = Market.from_cfg(cfg)
    cal = st.read("calendar.json", {}) or {}
    ctimes = {c["id"]: c["time"] for c in calendar.clusters(cal.get("relevant", []))}
    total = 0
    for _ in range(4):                       # max 4 rondes van 6 (Twelve Data-limiet)
        n = track.update(st, market, cfg, now_utc(), ctimes)
        total += n
        if n < track.MAX_PER_RUN:
            break
        time.sleep(62)
    tr = st.read("tracker.json", {}) or {}
    for k, v in (tr.get("items") or {}).items():
        print("UITKOMST", k, json.dumps(v, ensure_ascii=False))
    print("SAMENVATTING", json.dumps(tr.get("summary"), ensure_ascii=False))
    for e in market.errors:
        print("FOUT", e)
    st.publish(f"Track record ({total} nieuw)")


def cmd_advtest(start, end):
    """Terugtest van de adviesregel vóór het nieuws; resultaat in advtest.json."""
    from . import advtest
    cfg, st = load_cfg(), store()
    res = advtest.run(cfg, os.environ.get("TWELVEDATA_API_KEY"), start, end)
    print("SAMENVATTING " + json.dumps(res["summary"], ensure_ascii=False, default=str))
    for r in res["rows"]:
        print("RIJ " + json.dumps(r, ensure_ascii=False, default=str))
    st.write("advtest.json", json.loads(json.dumps(res, default=str)))
    st.publish(f"Adviestest {start}-{end}")


def cmd_strattest(start, end):
    """Verzamelt 1-minuutdata rond rode momenten en test varianten van instappen ná het cijfer."""
    from . import strattest
    cfg, st = load_cfg(), store()
    data = strattest.collect(cfg, os.environ.get("TWELVEDATA_API_KEY"), start, end)
    st.write("strat_data.json", data)
    res = sorted(strattest.analyse(data, cfg), key=lambda r: -r["avg_train"])
    st.write("strattest.json", {"generated": data["generated"], "period": data["period"], "results": res})
    for r in res[:40]:
        print("TOP " + json.dumps(r))
    st.publish(f"Strategietest {start}-{end}")


def main(argv):
    if argv and argv[0] == "strattest":
        cmd_strattest(*(argv[1:3] if len(argv) >= 3 else ("20260505", "20261128")))
        return 0
    if argv and argv[0] == "advtest":
        cmd_advtest(*(argv[1:3] if len(argv) >= 3 else ("20260505", "20261128")))
        return 0
    if argv and argv[0] == "track":
        cmd_track()
        return 0
    if argv and argv[0] == "lean":
        cmd_lean(argv[1:] or ["XAUUSD", "BTCUSD"])
        return 0
    if argv and argv[0] == "backtest":
        cmd_backtest(*(argv[1:6] if len(argv) >= 3 else ("20260831", "20261128")))
        return 0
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
