"""
Trend Live (Social Hub, 2 Nov 2026) - "what is going up RIGHT NOW" on YouTube Shorts.

Builds on Trend Radar (trend_breakout.py) and its database:
  * pulse  - every hour re-measures only the hottest ~50-100 Shorts from the last radar scan
             (1-2 of the 10,000 free daily YouTube units), so we can see speed RIGHT NOW,
             not just the average since upload.
  * data   - JSON for the Trend Live page: rising videos with their view curves, words that are
             spreading across channels, per niche (aviation, stickman, ...).
  * page   - /trends/<client>/<key> inside the Social Hub web server (charts).

Commands:
    python trend_live.py pulse      # used by the hourly task (INSTALL_TREND_PULSE_SCHEDULE.bat)
    python trend_live.py status     # quick text summary, free
Standard library only (+ trend_breakout.py).
"""
import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import trend_breakout as tb

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE_FILE = os.path.join(HERE, "trend_live_page.html")
FMT = "%Y-%m-%dT%H:%M:%SZ"


def _t(s):
    return datetime.strptime(s, FMT).replace(tzinfo=timezone.utc)


def _now():
    return datetime.now(timezone.utc)


def _connect():
    cfg = tb.load_config()
    con = tb.db_connect(os.path.join(HERE, cfg.get("db_file", "trend_breakout.sqlite3")))
    con.execute("CREATE TABLE IF NOT EXISTS pulses(ts TEXT PRIMARY KEY, videos INTEGER, quota INTEGER)")
    con.commit()
    return cfg, con


def _group(niche):
    return "charts" if (niche or "").startswith("chart:") else (niche or "other")


# ---------------------------------------------------------------- speed maths
def _speed(snaps, published, now):
    """snaps: [(ts, views)] oldest->newest. Returns (views, avg_vph, now_vph, trend, hours_measured)."""
    ts_last, v_last = snaps[-1]
    age = max((_t(ts_last) - _t(published)).total_seconds() / 3600, 0.25)
    avg = v_last / age
    if len(snaps) >= 2:
        ts_prev, v_prev = snaps[-2]
        dt = max((_t(ts_last) - _t(ts_prev)).total_seconds() / 3600, 0.25)
        cur = max(v_last - v_prev, 0) / dt
        prev_age = max((_t(ts_prev) - _t(published)).total_seconds() / 3600, 0.25)
        prev_avg = v_prev / prev_age
        ratio = cur / prev_avg if prev_avg > 0 else 0
        trend = "up" if ratio >= 1.25 else ("down" if ratio <= 0.6 else "steady")
        return v_last, avg, cur, trend, round(dt, 1)
    return v_last, avg, avg, "new", 0


# ---------------------------------------------------------------- page data
def data(niche="all", days=3, client=None):
    d = _data(niche, days, client)
    try:
        import trend_extras as tx
        mine = tx.my_titles(client)
        for v in d.get("videos", []):
            v["made"] = tx.made_check(v["title"], mine)
        d.setdefault("meta", {})["quota"] = tx.quota_today()
    except Exception as e:
        d.setdefault("meta", {})["extras_error"] = str(e)[:120]
    return d


def _data(niche="all", days=3, client=None):
    if niche == "instagram":
        import ig_trend_live
        d = ig_trend_live.data(client=client)
        d["niches"] = _yt_tabs()
        return d
    cfg, con = _connect()
    now = _now()
    since = (now - timedelta(days=days)).strftime(FMT)
    scans = [r[0] for r in con.execute("SELECT ts FROM scans WHERE ts>=? ORDER BY ts", (since,))]
    all_scans = con.execute("SELECT COUNT(*), MAX(ts) FROM scans").fetchone()
    pulses = con.execute("SELECT COUNT(*), MAX(ts) FROM pulses").fetchone()
    newest = con.execute("SELECT MAX(ts) FROM snapshots").fetchone()[0]
    meta = {"scans_total": all_scans[0], "last_scan": all_scans[1], "pulses_total": pulses[0],
            "last_pulse": pulses[1], "last_data": newest, "now": now.strftime(FMT),
            "learning": all_scans[0] < 3}
    if not newest:
        return {"meta": meta, "niches": [], "videos": [], "terms": [], "niche": niche}

    recent_cut = (_t(newest) - timedelta(hours=7)).strftime(FMT)
    rows = con.execute("""
        SELECT s.video_id, s.ts, s.views, v.title, v.channel_title, v.channel_id, v.published_at, v.niche,
               COALESCE(c.subs, 0)
        FROM snapshots s JOIN videos v ON v.id = s.video_id
        LEFT JOIN channels c ON c.id = v.channel_id
        WHERE s.ts >= ? ORDER BY s.ts""", (since,)).fetchall()
    per = {}
    for vid, ts, views, title, ch, chid, pub, n, subs in rows:
        if vid not in per and not tb.keep_video(cfg, n, title):
            continue
        d = per.setdefault(vid, {"title": title, "channel": ch, "channel_id": chid, "published": pub,
                                 "group": _group(n), "subs": subs, "snaps": []})
        d["snaps"].append((ts, views))

    counts = defaultdict(int)
    vids = []
    for vid, d in per.items():
        if d["snaps"][-1][0] < recent_cut:
            continue                                   # not measured lately -> not "now"
        counts[d["group"]] += 1
        if niche != "all" and d["group"] != niche:
            continue
        views, avg, cur, trend, dt = _speed(d["snaps"], d["published"], now)
        age_h = (now - _t(d["published"])).total_seconds() / 3600
        vids.append({"id": vid, "title": d["title"], "channel": d["channel"], "niche": d["group"],
                     "views": views, "avg_vph": round(avg), "now_vph": round(cur), "trend": trend,
                     "measured_h": dt, "age_h": round(age_h, 1), "subs": d["subs"],
                     "outlier": round(views / max(d["subs"], 1000), 1),
                     "url": "https://youtube.com/shorts/" + vid,
                     "series": [{"ts": t, "views": v} for t, v in d["snaps"]]})
    rank = {"up": 1.6, "new": 1.0, "steady": 1.0, "down": 0.55}
    vids.sort(key=lambda v: v["now_vph"] * rank[v["trend"]] * (1 + min(math.log10(v["outlier"] + 1), 2) / 4),
              reverse=True)
    vids = vids[:30]

    # words spreading across channels (only radar scans - pulses don't search new videos)
    terms = []
    if scans:
        per_scan = []
        for ts in scans:
            q = """SELECT v.title, v.channel_id, v.niche FROM snapshots s JOIN videos v ON v.id=s.video_id
                   WHERE s.ts=?"""
            tch = defaultdict(set)
            for title, chid, n in con.execute(q, (ts,)):
                if niche != "all" and _group(n) != niche:
                    continue
                if not tb.keep_video(cfg, n, title):
                    continue
                for term in tb.tokenize(title):
                    tch[term].add(chid)
            per_scan.append({k: len(v) for k, v in tch.items()})
        last = per_scan[-1]
        prev = per_scan[:-1]
        min_ch = 3 if niche == "all" else 2
        for term, nch in last.items():
            if nch < min_ch:
                continue
            base = sum(p.get(term, 0) for p in prev) / len(prev) if prev else 0
            growth = (nch + 1) / (base + 1)
            terms.append({"term": term, "channels": nch, "baseline": round(base, 1),
                          "growth": round(growth, 1), "new": bool(prev) and base < 1,
                          "series": [p.get(term, 0) for p in per_scan],
                          "score": growth * math.sqrt(nch)})
        terms.sort(key=lambda x: (x["score"], x["channels"]), reverse=True)
        # drop single words already covered by a stronger 2-word phrase
        phrases = [t for t in terms[:80] if " " in t["term"]]
        kept = []
        for t in terms:
            if " " not in t["term"] and any(t["term"] in p["term"].split() and
                                            p["channels"] >= 0.8 * t["channels"] for p in phrases):
                continue                               # 'count' is covered by 'count master'
            kept.append(t)
            if len(kept) >= 15:
                break
        for t in kept:
            t.pop("score", None)
        terms = kept

    order = ["aviation"] + [n for n in cfg.get("core_niches", []) if n != "aviation"]
    niches = [{"key": k, "count": counts[k]} for k in order if counts.get(k)]
    niches += [{"key": k, "count": c} for k, c in sorted(counts.items(), key=lambda x: -x[1])
               if k not in order]
    niches.insert(1 if niches else 0, {"key": "instagram", "count": _ig_count()})
    return {"meta": meta, "niches": niches, "videos": vids, "terms": terms, "niche": niche,
            "scan_times": scans}


def _ig_count():
    try:
        import ig_trend_live
        return len(ig_trend_live.data(client=_TABS.get("client"))["videos"])  # noqa
    except Exception:
        return 0


_TABS = {"t": 0, "v": None}


def _yt_tabs():
    """Tabs for the Instagram view (cached 10 min so switching tabs stays fast)."""
    import time as _tm
    if _TABS["v"] is None or _tm.time() - _TABS["t"] > 600:
        _TABS["v"] = _data("all")["niches"]
        _TABS["t"] = _tm.time()
    return _TABS["v"]


# ---------------------------------------------------------------- hourly pulse
def pulse(max_videos=100):
    cfg, con = _connect()
    key = cfg.get("youtube_api_key", "")
    if not key:
        raise RuntimeError("No YouTube key found. Run 13_set_youtube_key.bat first.")
    last_scan = con.execute("SELECT MAX(ts) FROM scans").fetchone()[0]
    if not last_scan:
        raise RuntimeError("No Trend Radar scan yet - run 40_trend_radar.bat once first.")
    now = _now()
    rows = con.execute("""SELECT v.id, v.published_at, v.niche, s.views, v.title FROM snapshots s
                          JOIN videos v ON v.id=s.video_id WHERE s.ts=?""", (last_scan,)).fetchall()
    scored = []
    for vid, pub, n, views, title in rows:
        if not tb.keep_video(cfg, n, title):
            continue
        age = max((now - _t(pub)).total_seconds() / 3600, 0.5)
        if age > 96:
            continue                                   # older than 4 days: not a "now" story
        scored.append((views / age, vid, _group(n)))
    scored.sort(reverse=True)
    pick, per_niche = [], defaultdict(int)
    for vph, vid, g in scored[:30]:                    # the 30 fastest overall
        pick.append(vid)
        per_niche[g] += 1
    for vph, vid, g in scored:                         # + the 6 fastest of every niche
        if vid not in pick and per_niche[g] < 6:
            pick.append(vid)
            per_niche[g] += 1
    pick = pick[:max_videos]
    if not pick:
        return {"ts": None, "videos": 0, "quota": 0, "rising": []}
    yt = tb.YouTube(key)
    items = yt.videos(pick)
    ts = now.strftime(FMT)
    tb.save_items(con, items, {}, ts)
    con.execute("INSERT OR REPLACE INTO pulses VALUES(?,?,?)", (ts, len(items), yt.quota))
    con.commit()
    d = data("all", days=3)
    rising = [v for v in d["videos"] if v["trend"] == "up"][:5]
    try:
        _alert_rising(cfg, con)
    except Exception as e:                             # an alert problem must never stop the pulse
        print("! Telegram alert failed:", type(e).__name__)
    try:                                               # Instagram watch list, every 3 hours
        import ig_trend_live
        for c, r in ig_trend_live.pulse_all().items():
            if not r.get("skipped"):
                print("Instagram [%s]: %s" % (c, r.get("accounts", r.get("error"))))
    except Exception as e:
        print("! Instagram pulse failed:", str(e)[:150])
    return {"ts": ts, "videos": len(items), "quota": yt.quota,
            "rising": [{"title": v["title"], "now_vph": v["now_vph"], "url": v["url"]} for v in rising]}


# ---------------------------------------------------------------- Telegram alert
def _alert_rising(cfg, con):
    """After a pulse: tell Telegram about Shorts in my niches that are speeding up (once per video)."""
    import urllib.parse, urllib.request
    tg = cfg.get("telegram", {})
    token, chat = tg.get("bot_token"), tg.get("chat_id")
    if not token or not chat:
        return
    con.execute("CREATE TABLE IF NOT EXISTS live_alerts(video_id TEXT PRIMARY KEY, ts TEXT)")
    niches = list(dict.fromkeys(list(cfg.get("live_alert_niches", ["aviation"])) +
                                [n for n in tb.client_niches().values() if n]))
    min_vph = cfg.get("live_alert_min_vph", 5000)
    fresh = []
    for n in niches:
        for v in data(n, days=3)["videos"]:
            if v["trend"] != "up" or v["now_vph"] < min_vph:
                continue
            if con.execute("SELECT 1 FROM live_alerts WHERE video_id=?", (v["id"],)).fetchone():
                continue
            fresh.append(v)
            if len([x for x in fresh if x["niche"] == n]) >= 3:
                break
    if not fresh:
        return
    lines = ["🚀 Trend Live - speeding up right now"]
    for v in fresh[:6]:
        lines.append("\n[%s] %s\n%s/h now (avg %s/h) · %s views\n%s" % (
            v["niche"], v["title"][:90], format(v["now_vph"], ","), format(v["avg_vph"], ","),
            format(v["views"], ","), v["url"]))
    body = urllib.parse.urlencode({"chat_id": chat, "text": "\n".join(lines),
                                   "disable_web_page_preview": "true"}).encode()
    urllib.request.urlopen("https://api.telegram.org/bot%s/sendMessage" % token, body, timeout=20)
    ts = _now().strftime(FMT)
    for v in fresh[:6]:
        con.execute("INSERT OR REPLACE INTO live_alerts VALUES(?,?)", (v["id"], ts))
    con.commit()
    print("Telegram alert sent (%d rising Shorts)" % len(fresh[:6]))


# ---------------------------------------------------------------- trend -> Content Studio idea
def make_idea(client, v):
    import radar
    import clients
    title = str(v.get("title") or "").strip()[:200]
    url = str(v.get("url") or "")
    if not title:
        raise RuntimeError("No title")
    ig = "instagram.com" in url
    angle = ("Trending now on %s: %s %s (%s). Make our own %s version - same topic, our facts and style, "
             "do not copy." % (v.get("channel", ""), v.get("speed", ""), "likes/h" if ig else "views/h",
                               url, "Reel" if ig else "Short"))
    idea = radar.add_idea({"title": title, "niche": clients.info(client).get("niche", ""),
                           "sources": [{"title": title, "url": url,
                                        "domain": "instagram.com" if ig else "youtube.com"}]},
                          "reel" if ig else "short", client=client, angle=angle)
    return {"id": idea["id"], "title": idea["title"]}


# ---------------------------------------------------------------- web routes
def handle(h, method, seg, q, ok):
    """/trends/<client>/<key> page, /api/<client>/<key>/trends/data, POST .../trends/pulse"""
    if method == "GET" and len(seg) == 3 and seg[0] == "trends":
        if not ok(seg[1], seg[2]):
            h.send(404, "Not found")
            return True
        try:
            with open(PAGE_FILE, encoding="utf-8") as f:
                h.send(200, f.read())
        except OSError:
            h.send(500, "trend_live_page.html is missing")
        return True
    if len(seg) == 5 and seg[0] == "api" and seg[3] == "trends":
        if not ok(seg[1], seg[2]):
            h.send(404, "Not found")
            return True
        try:
            if method == "GET" and seg[4] == "data":
                niche = (q.get("niche") or ["all"])[0][:60]
                days = max(1, min(int((q.get("days") or ["3"])[0]), 14))
                _TABS["client"] = seg[1]
                if niche == "auto":                    # first open: the client's own topic tab
                    import clients
                    niche = (clients.info(seg[1]).get("niche") or "all").lower()
                    d = data(niche, days, seg[1])
                    if not d.get("videos") and niche != "all":
                        niche, d = "all", data("all", days, seg[1])
                    h.js(200, d)
                    return True
                h.js(200, data(niche, days, seg[1]))
                return True
            if method == "POST" and seg[4] == "pulse":
                h.js(200, pulse())
                return True
            if method == "POST" and seg[4] == "idea":
                h.js(200, make_idea(seg[1], h.body_json()))
                return True
        except Exception as e:
            h.js(500, {"error": "%s: %s" % (type(e).__name__, str(e)[:200])})
            return True
        h.send(404, "Not found")
        return True
    return False


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "pulse":
        r = pulse()
        print("Pulse %s: re-measured %d videos (~%d quota units)" % (r["ts"], r["videos"], r["quota"]))
        for v in r["rising"]:
            print("  UP  %8s/h  %s  %s" % (format(v["now_vph"], ","), v["title"][:70], v["url"]))
        return
    d = data("all")
    m = d["meta"]
    print("Radar scans: %s (last %s) | pulses: %s (last %s)" % (
        m["scans_total"], m["last_scan"], m["pulses_total"], m["last_pulse"]))
    for v in d["videos"][:10]:
        print("  %-6s %8s/h  [%s] %s" % (v["trend"], format(v["now_vph"], ","), v["niche"], v["title"][:60]))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    main()
