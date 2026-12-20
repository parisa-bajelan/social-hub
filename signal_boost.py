# -*- coding: utf-8 -*-
"""
Signal Boost (2 Nov 2026) - lets the smart trend finder (trend_brain.enrich) use ALL the app's trend data:
  1. Trend Live speed   - is the video speeding up RIGHT NOW (hourly measurements)?      up x1.35 / slowing x0.8
  2. breakout words      - words suddenly in many channels' titles (Trend Radar)           x1.2
  3. rising searches     - phrases climbing in YouTube search suggestions (Keyword rising)  x1.2
  4. Instagram           - same topic is a Reel getting 2x+ its page's usual likes          x1.25
Total boost is capped at x2. Every boosted idea gets a readable 'signals' list (why it is hot).
Also adds the client's fastest Trend Live Shorts to the candidate pool (source = 'live').
No extra YouTube quota - it only reads data the app already collected.
"""
import os, re, sqlite3, sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients

FMT = "%Y-%m-%dT%H:%M:%SZ"
CAP = 2.0


def _words(t):
    import trend_extras as tx
    return tx._words(t)


def _niche(client=None):
    return (clients.info(client).get("niche") or "all").lower()


def gather(client=None):
    """Collect every signal once (cheap: local databases only)."""
    s = {"live": {}, "terms": [], "searches": [], "ig": [], "live_candidates": []}
    niche = _niche(client)
    try:
        import trend_live as tl
        d = tl._data(niche, 3, client)
        for v in d.get("videos", []):
            s["live"][v["id"]] = v
        s["live_candidates"] = [v for v in d.get("videos", []) if v["trend"] in ("up", "new")][:10]
        s["terms"] = [t["term"] for t in d.get("terms", []) if t.get("new") or (t.get("growth") or 0) >= 1.5]
        # live speed for ANY video the radar knows (find_trends results may be in other tabs)
        s["live_all"] = _live_index()
    except Exception as e:
        s["error_live"] = str(e)[:120]
        s["live_all"] = {}
    try:
        import keyword_trends as kt
        r = kt.rising(client or clients.current(), days=7, top=30)
        s["searches"] = [x["phrase"] for x in (r.get("rising") or []) + (r.get("new") or [])][:40]
    except Exception as e:
        s["error_search"] = str(e)[:120]
    try:
        import ig_trend_live as g
        s["ig"] = [v for v in g.data(client=client)["videos"] if (v.get("outlier") or 0) >= 2][:30]
        for v in s["ig"]:
            v["_w"] = _words(v["title"])
    except Exception as e:
        s["error_ig"] = str(e)[:120]
    return s


def _live_index():
    """video_id -> (trend, now_vph) from the last two radar measurements of every video."""
    import trend_breakout as tb
    cfg = tb.load_config()
    con = sqlite3.connect(os.path.join(HERE, cfg.get("db_file", "trend_breakout.sqlite3")))
    since = (datetime.now(timezone.utc) - timedelta(days=3)).strftime(FMT)
    snaps = {}
    for vid, ts, views in con.execute("SELECT video_id, ts, views FROM snapshots WHERE ts>=? ORDER BY ts", (since,)):
        snaps.setdefault(vid, []).append((ts, views))
    pub = dict(con.execute("SELECT id, published_at FROM videos"))
    out = {}
    for vid, sn in snaps.items():
        if len(sn) < 2 or vid not in pub:
            continue
        t = lambda x: datetime.strptime(x, FMT).replace(tzinfo=timezone.utc)
        (t1, v1), (t2, v2) = sn[-2], sn[-1]
        dt = max((t(t2) - t(t1)).total_seconds() / 3600, 0.25)
        cur = max(v2 - v1, 0) / dt
        prev = v1 / max((t(t1) - t(pub[vid])).total_seconds() / 3600, 0.5)
        r = cur / prev if prev else 0
        out[vid] = ("up" if r >= 1.25 else "down" if r <= 0.6 else "steady", round(cur))
    return out


def boost(r, s):
    """Multiply r['smart_score'] by the signals that agree; add r['signals'] and r['boost']."""
    title = (r.get("title") or "").lower()
    w = _words(title)
    mult, sig = 1.0, []
    live = s.get("live_all", {}).get(r.get("video_id"))
    if live:
        trend, vph = live
        if trend == "up":
            mult *= 1.35; sig.append("🚀 speeding up now (%s views/h)" % format(vph, ","))
        elif trend == "down":
            mult *= 0.8; sig.append("↘ slowing down")
    hit = [t for t in s.get("terms", []) if re.search(r"\b%s\b" % re.escape(t.lower()), title)]
    if hit:
        mult *= 1.2; sig.append("🔤 breakout word: %s" % ", ".join(hit[:2]))
    sh = [p for p in s.get("searches", []) if len(_words(p) & w) >= min(2, len(_words(p)) or 9)]
    if sh:
        mult *= 1.2; sig.append("🔎 rising search: \"%s\"" % sh[0])
    for v in s.get("ig", []):
        if len(v["_w"] & w) >= 2:
            mult *= 1.25; sig.append("📸 Instagram: %s got x%s their usual likes" % (v["channel"], v["outlier"]))
            break
    mult = min(mult, CAP)
    if sig:
        r["signals"] = sig
        r["boost"] = round(mult, 2)
        r["smart_score"] = round((r.get("smart_score") or 0) * mult, 1)
    return r


def live_candidates(s):
    """Trend Live's fastest Shorts in the client's niche, shaped like trend_finder results."""
    out = []
    now = datetime.now(timezone.utc)
    for v in s.get("live_candidates", []):
        age_d = max((v.get("age_h") or 24) / 24, 0.1)
        out.append({"video_id": v["id"], "title": v["title"], "channel": v.get("channel", ""), "channel_id": "",
                    "topic": "trend live", "url": v["url"], "thumbnail": "https://i.ytimg.com/vi/%s/hqdefault.jpg" % v["id"],
                    "published": (now - timedelta(hours=v.get("age_h") or 24)).strftime("%Y-%m-%d"),
                    "age_days": round(age_d, 1), "duration_sec": 0, "views": v["views"],
                    "views_per_day": int(v["views"] / age_d), "likes": 0, "comments": 0, "engagement_pct": 0,
                    "channel_subscribers": v.get("subs") or None, "outlier_x": v.get("outlier"),
                    "outlier_raw": v.get("outlier"), "new_channel": False, "tags": [], "description": "",
                    "source": "live"})
    return out
