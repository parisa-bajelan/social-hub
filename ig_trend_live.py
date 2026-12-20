# -*- coding: utf-8 -*-
"""
Instagram part of Trend Live (2 Nov 2026) - rising Reels from a watch list of aviation pages.
Uses Business Discovery through the Facebook connection (no App Review needed).
Meta does NOT give view counts of other people's Reels, so speed = likes per hour (+ comments).

  python ig_trend_live.py pulse          # measure every watched page (1 call each); Trend Live runs it every 3 h
  python ig_trend_live.py validate       # check the watch list, drop pages that are personal/not found
  python ig_trend_live.py add <user> | remove <user> | list
Watch list: clients/<client>/competitors/ig_trend_watch.json (starts from your Competitor Watch list).
"""
import json, math, os, re, sqlite3, statistics, sys, time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients
import ig_poster as ig

GRAPH = "https://graph.facebook.com/v26.0"
FMT = "%Y-%m-%dT%H:%M:%SZ"
FIELDS = ("business_discovery.username(%s){username,followers_count,"
          "media.limit(15){id,caption,like_count,comments_count,media_type,media_product_type,timestamp,permalink}}")
SUGGESTED = ["aviationmafia", "etopsaviation", "leppaviation", "hangar.180", "avaitionaircrafts", "kiteaviation",
             "titanaviation", "aviation_voice", "aviationworld737", "acepilotaviation", "kqstol",
             "flightradar24", "airbus", "boeing"]
PULSE_EVERY_H = 3


def _set_paths(base, info=None):
    global FB_FILE, WATCH, COMP, DB
    FB_FILE, COMP, WATCH, DB = _paths_for(base)


def _paths_for(base):
    return (os.path.join(base, "facebook_token.json"),
            os.path.join(base, "competitors", "ig_competitors.json"),
            os.path.join(base, "competitors", "ig_trend_watch.json"),
            os.path.join(base, "competitors", "ig_trend.sqlite3"))


def _p(client):
    """(fb_file, competitors_file, watch_file, db_file) for a client (None = active client)."""
    return _paths_for(clients.folder(client))


clients.register(sys.modules[__name__])


def _now():
    return datetime.now(timezone.utc)


def _t(s):
    return datetime.strptime(s, FMT).replace(tzinfo=timezone.utc)


def _ig_ts(s):            # '2026-11-01T10:20:30+0000'
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def _db(client=None):
    db = _p(client)[3]
    os.makedirs(os.path.dirname(db), exist_ok=True)
    con = sqlite3.connect(db)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS posts(id TEXT PRIMARY KEY, account TEXT, caption TEXT, kind TEXT,
        posted TEXT, permalink TEXT);
    CREATE TABLE IF NOT EXISTS snaps(post_id TEXT, ts TEXT, likes INTEGER, comments INTEGER);
    CREATE TABLE IF NOT EXISTS accounts(username TEXT PRIMARY KEY, followers INTEGER, median_likes REAL, ts TEXT);
    CREATE TABLE IF NOT EXISTS pulses(ts TEXT PRIMARY KEY, accounts INTEGER, failed TEXT);
    CREATE TABLE IF NOT EXISTS alerts(post_id TEXT PRIMARY KEY, ts TEXT);
    CREATE INDEX IF NOT EXISTS ix_s ON snaps(post_id, ts);
    """)
    return con


def _fb(client=None):
    f = _p(client)[0]
    if not os.path.exists(f):
        raise RuntimeError("Facebook connection missing. Run 32_connect_facebook.bat first.")
    return json.load(open(f, encoding="utf-8"))


def _clean(u):
    u = u.strip().rstrip("/")
    if "instagram.com/" in u:
        u = u.split("instagram.com/")[1].split("/")[0].split("?")[0]
    return u.lstrip("@").lower()


# ---------------------------------------------------------------- watch list
def watch_list(client=None):
    """Pages watched for this client = its Instagram competitors (always included, so pages added with
    Competitor Watch appear automatically) + extra pages. Aviation suggestions only for aviation clients."""
    _, comp, watch, _ = _p(client)
    try:
        start = json.load(open(comp, encoding="utf-8"))
    except (OSError, ValueError):
        start = []
    try:
        saved = json.load(open(watch, encoding="utf-8"))
    except (OSError, ValueError):
        niche = (clients.info(client).get("niche") or "").lower()
        saved = list(SUGGESTED) if niche == "aviation" else []
        _save(list(dict.fromkeys(start + saved)), client)
    return list(dict.fromkeys(start + saved))


def _save(lst, client=None):
    watch = _p(client)[2]
    os.makedirs(os.path.dirname(watch), exist_ok=True)
    json.dump(lst, open(watch, "w", encoding="utf-8"), indent=2, ensure_ascii=False)


def _fetch(t, user):
    r = ig.http("GET", "%s/%s" % (GRAPH, t["ig_business_id"]),
                {"fields": FIELDS % user, "access_token": t["user_token"]})
    return r.get("business_discovery", {})


# ---------------------------------------------------------------- pulse
def pulse_all(force=False, verbose=False):
    """Every client that has a Facebook connection and pages to watch."""
    out = {}
    for c in clients.names():
        if not os.path.exists(_p(c)[0]) or not watch_list(c):
            continue
        try:
            out[c] = pulse(force, verbose, client=c)
        except Exception as e:
            out[c] = {"error": str(e)[:150]}
    return out


def pulse(force=False, verbose=False, client=None):
    con = _db(client)
    last = con.execute("SELECT MAX(ts) FROM pulses").fetchone()[0]
    if not force and last and _now() - _t(last) < timedelta(hours=PULSE_EVERY_H - 0.25):
        return {"skipped": True, "last": last}
    t = _fb(client)
    ts = _now().strftime(FMT)
    ok, failed = 0, []
    for user in watch_list(client):
        try:
            bd = _fetch(t, user)
        except Exception as e:
            failed.append(user)
            if verbose:
                print("  @%s: %s" % (user, str(e)[:120]))
            continue
        media = bd.get("media", {}).get("data", [])
        likes = [m.get("like_count") or 0 for m in media]
        con.execute("INSERT OR REPLACE INTO accounts VALUES(?,?,?,?)",
                    (user, bd.get("followers_count") or 0, statistics.median(likes) if likes else 0, ts))
        for m in media:
            con.execute("INSERT OR IGNORE INTO posts VALUES(?,?,?,?,?,?)",
                        (m["id"], user, (m.get("caption") or "")[:500], m.get("media_product_type") or m.get("media_type"),
                         _ig_ts(m["timestamp"]).strftime(FMT), m.get("permalink")))
            con.execute("INSERT INTO snaps VALUES(?,?,?,?)",
                        (m["id"], ts, m.get("like_count") or 0, m.get("comments_count") or 0))
        ok += 1
        if verbose:
            print("  @%s: %d posts" % (user, len(media)))
        time.sleep(0.3)
    con.execute("INSERT OR REPLACE INTO pulses VALUES(?,?,?)", (ts, ok, ",".join(failed)))
    con.commit()
    try:
        _alert(con, client)
    except Exception as e:
        print("! Telegram alert failed:", type(e).__name__)
    return {"ts": ts, "accounts": ok, "failed": failed}


# ---------------------------------------------------------------- page data
def data(days=4, client=None):
    con = _db(client)
    now = _now()
    since = (now - timedelta(days=days)).strftime(FMT)
    p = con.execute("SELECT COUNT(*), MAX(ts) FROM pulses").fetchone()
    meta = {"pulses_total": p[0], "last_data": p[1], "watching": len(watch_list(client)), "now": now.strftime(FMT),
            "learning": p[0] < 2, "metric": "likes"}
    med = {u: m for u, m in con.execute("SELECT username, median_likes FROM accounts")}
    rows = con.execute("""SELECT p.id, p.account, p.caption, p.kind, p.posted, p.permalink, s.ts, s.likes, s.comments
                          FROM posts p JOIN snaps s ON s.post_id=p.id
                          WHERE p.posted >= ? ORDER BY s.ts""", (since,)).fetchall()
    per = {}
    for pid, acc, cap, kind, posted, link, ts, lk, cm in rows:
        d = per.setdefault(pid, {"acc": acc, "cap": cap, "kind": kind, "posted": posted, "link": link, "s": []})
        d["s"].append((ts, lk, cm))
    vids, tags = [], defaultdict(set)
    for pid, d in per.items():
        ts_last, lk, cm = d["s"][-1]
        age = max((_t(ts_last) - _t(d["posted"])).total_seconds() / 3600, 0.5)
        avg = lk / age
        trend, cur = "new", avg
        if len(d["s"]) >= 2:
            ts_prev, lk_prev, _ = d["s"][-2]
            dt = max((_t(ts_last) - _t(ts_prev)).total_seconds() / 3600, 0.25)
            cur = max(lk - lk_prev, 0) / dt
            prev_age = max((_t(ts_prev) - _t(d["posted"])).total_seconds() / 3600, 0.5)
            prev_avg = lk_prev / prev_age
            r = cur / prev_avg if prev_avg else 0
            trend = "up" if r >= 1.25 else ("down" if r <= 0.6 else "steady")
        m = med.get(d["acc"]) or 1
        title = re.sub(r"\s+", " ", d["cap"] or "").strip() or "(no caption)"
        vids.append({"id": pid, "title": title[:160], "channel": "@" + d["acc"], "niche": "instagram",
                     "kind": d["kind"], "views": lk, "comments": cm, "avg_vph": round(avg), "now_vph": round(cur),
                     "trend": trend, "age_h": round((now - _t(d["posted"])).total_seconds() / 3600, 1),
                     "outlier": round(lk / m, 1), "url": d["link"],
                     "series": [{"ts": a, "views": b} for a, b, _ in d["s"]]})
        for h in set(re.findall(r"#(\w+)", (d["cap"] or "").lower())):
            tags[h].add(d["acc"])
    rank = {"up": 1.6, "new": 1.0, "steady": 1.0, "down": 0.55}
    vids.sort(key=lambda v: v["now_vph"] * rank[v["trend"]] * (1 + min(math.log10(v["outlier"] + 1), 1.5)),
              reverse=True)
    common = {"aviation", "avgeek", "avgeeks", "airplane", "plane", "instagood", "reels", "explore", "viral",
              "fyp", "explorepage", "trending", "instagram"}
    terms = [{"term": "#" + h, "channels": len(a), "baseline": 0, "growth": 1, "new": False, "series": []}
             for h, a in tags.items() if len(a) >= 2 and h not in common]
    terms.sort(key=lambda x: -x["channels"])
    return {"meta": meta, "videos": vids[:30], "terms": terms[:15], "niche": "instagram"}


# ---------------------------------------------------------------- telegram
def _alert(con, client=None):
    import urllib.parse, urllib.request
    cfg = json.load(open(os.path.join(HERE, "trend_breakout_config.json"), encoding="utf-8"))
    tg = cfg.get("telegram", {})
    if not tg.get("bot_token") or not tg.get("chat_id"):
        return
    fresh = []
    for v in data(client=client)["videos"]:
        if v["trend"] == "up" and v["outlier"] >= 2 and v["now_vph"] >= 50 and \
                not con.execute("SELECT 1 FROM alerts WHERE post_id=?", (v["id"],)).fetchone():
            fresh.append(v)
    if not fresh:
        return
    lines = ["📸 Instagram - Reels taking off (%s)" % clients.label(client)]
    for v in fresh[:5]:
        lines.append("\n%s · x%s their usual likes\n%s likes/h now · %s likes · %s comments\n%s\n%s" % (
            v["channel"], v["outlier"], format(v["now_vph"], ","), format(v["views"], ","), v["comments"],
            v["title"][:90], v["url"]))
    body = urllib.parse.urlencode({"chat_id": tg["chat_id"], "text": "\n".join(lines),
                                   "disable_web_page_preview": "true"}).encode()
    urllib.request.urlopen("https://api.telegram.org/bot%s/sendMessage" % tg["bot_token"], body, timeout=20)
    ts = _now().strftime(FMT)
    for v in fresh[:5]:
        con.execute("INSERT OR REPLACE INTO alerts VALUES(?,?)", (v["id"], ts))
    con.commit()


# ---------------------------------------------------------------- commands
def validate(client=None):
    t = _fb(client)
    keep = []
    for u in watch_list(client):
        try:
            bd = _fetch(t, u)
            keep.append(u)
            print("  OK   @%-24s %10s followers" % (u, format(bd.get("followers_count") or 0, ",")))
        except Exception as e:
            print("  DROP @%-24s %s" % (u, str(e)[:90]))
        time.sleep(0.3)
    _save(keep, client)
    print("\nWatching %d pages." % len(keep))


def main():
    a = sys.argv[1:]
    cmd = a[0] if a else "list"
    if cmd == "pulse":
        for c, r in pulse_all(force=True, verbose=True).items():
            print("Instagram pulse [%s]: %s pages measured, failed: %s" % (
                c, r.get("accounts"), r.get("error") or ", ".join(r.get("failed") or []) or "none"))
    elif cmd == "validate":
        validate()
    elif cmd == "add":
        lst = watch_list(); u = _clean(a[1])
        if u not in lst:
            lst.append(u); _save(lst)
        print("Watching: " + ", ".join("@" + x for x in lst))
    elif cmd == "remove":
        lst = [x for x in watch_list() if x != _clean(a[1])]; _save(lst)
        print("Watching: " + ", ".join("@" + x for x in lst))
    else:
        print("Watching %d pages: %s" % (len(watch_list()), ", ".join("@" + x for x in watch_list())))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    try:
        main()
    except (RuntimeError, IndexError) as e:
        print("PROBLEM:", e)
