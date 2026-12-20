# -*- coding: utf-8 -*-
"""
Competitor Watch (YouTube part)
-------------------------------
Keeps a list of competitor YouTube channels per client, saves their numbers every night,
and reports: subscriber growth, how often they post, their median views, and their
OUTLIER videos (videos that beat the channel's own median by 3x or more) = proven ideas.
Also compares them with our own channel (from deep_stats snapshots).

Standard library only. Uses the YouTube Data API key (app_settings.json), ~3 units per channel.

  python competitor_watch.py add "Oddly Told"        (name, @handle, channel URL/ID or a video URL)
  python competitor_watch.py remove "Oddly Told"
  python competitor_watch.py list
  python competitor_watch.py snapshot                 (nightly)
  python competitor_watch.py report [days]            (default 7)
"""
import json, os, re, statistics, sys
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients
import trend_finder as tf
try:
    import yt_quota  # noqa: F401  (logs every YouTube API call - 2 Nov 2026)
except Exception:
    pass

OUTLIER_X = 3.0


def _set_paths(base, info=None):
    global BASE, DIR, LIST_FILE, HIST, OWN_DAILY, TRENDS_JSON
    BASE = base
    DIR = os.path.join(base, "competitors")
    LIST_FILE = os.path.join(DIR, "competitors.json")
    HIST = os.path.join(DIR, "history")
    OWN_DAILY = os.path.join(base, "stats_history", "daily")
    TRENDS_JSON = os.path.join(base, "trends", "latest_trends.json")


clients.register(sys.modules[__name__])


def _key():
    k = tf.load_config().get("youtube_api_key")
    if not k:
        raise RuntimeError("No YouTube API key yet. Run 13_set_youtube_key.bat first.")
    return k


def api(endpoint, params):
    return tf.api_get(endpoint, dict(params, key=_key()))


# ------------------------------------------------------------------ list
def load_list():
    try:
        with open(LIST_FILE, encoding="utf-8") as f:
            return json.load(f).get("channels", [])
    except (OSError, ValueError):
        return []


def save_list(chs):
    os.makedirs(DIR, exist_ok=True)
    with open(LIST_FILE, "w", encoding="utf-8") as f:
        json.dump({"channels": chs}, f, indent=1, ensure_ascii=False)


def _norm(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def resolve(query):
    """-> (channel_id, title). Cheapest way first."""
    q = query.strip()
    m = re.search(r"(UC[\w-]{22})", q)
    if m:
        cid = m.group(1)
    else:
        cid = None
        m = re.search(r"(?:youtube\.com/(?:shorts/|watch\?v=|live/)|youtu\.be/)([\w-]{11})", q)
        if m:  # a video link -> its channel (1 unit)
            items = api("videos", {"part": "snippet", "id": m.group(1)}).get("items", [])
            cid = items and items[0]["snippet"]["channelId"]
        if not cid:
            m = re.search(r"@([\w.\-]+)", q)
            if m:  # @handle (1 unit)
                items = api("channels", {"part": "snippet", "forHandle": "@" + m.group(1)}).get("items", [])
                cid = items and items[0]["id"]
        if not cid:  # a channel seen in the last trend search (free)
            try:
                with open(TRENDS_JSON, encoding="utf-8") as f:
                    for v in json.load(f).get("videos", []):
                        if _norm(v.get("channel")) == _norm(q) and v.get("channel_id"):
                            cid = v["channel_id"]; break
            except (OSError, ValueError):
                pass
        if not cid:  # YouTube search (100 units)
            items = api("search", {"part": "snippet", "type": "channel", "q": q, "maxResults": 5}).get("items", [])
            if not items:
                raise RuntimeError("No YouTube channel found for '%s'." % q)
            pick = next((i for i in items if _norm(i["snippet"]["channelTitle"]) == _norm(q)), items[0])
            cid = pick["snippet"]["channelId"]
    items = api("channels", {"part": "snippet,statistics", "id": cid}).get("items", [])
    if not items:
        raise RuntimeError("Channel %s not found." % cid)
    return cid, items[0]["snippet"]["title"].strip(), items[0]["statistics"]


def add(query):
    cid, title, st = resolve(query)
    chs = load_list()
    if any(c["id"] == cid for c in chs):
        return "%s is already on the list." % title
    chs.append({"id": cid, "title": title, "added": date.today().isoformat()})
    save_list(chs)
    return "Added %s (%s subscribers, %s videos). Watching %d channels." % (
        title, tf.fmt(int(st.get("subscriberCount", 0))), st.get("videoCount", "?"), len(chs))


def remove(name):
    chs = load_list()
    keep = [c for c in chs if _norm(c["title"]) != _norm(name) and c["id"] != name.strip()]
    if len(keep) == len(chs):
        return "Not on the list: %s" % name
    save_list(keep)
    return "Removed. Watching %d channels." % len(keep)


def list_text():
    chs = load_list()
    if not chs:
        return "No competitors yet. Add some with: add \"channel name\""
    return "Watching %d channels:\n" % len(chs) + "\n".join(
        "- %s  https://youtube.com/channel/%s  (since %s)" % (c["title"], c["id"], c["added"]) for c in chs)


# ------------------------------------------------------------------ snapshot
def _chunks(xs, n=50):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def snapshot(quiet=False):
    chs = load_list()
    if not chs:
        msg = "No competitors on the list - nothing saved."
        if not quiet:
            print(msg)
        return msg
    snap = {"saved_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "channels": {}}
    info = {}
    for part in _chunks([c["id"] for c in chs]):
        for it in api("channels", {"part": "snippet,statistics,contentDetails", "id": ",".join(part)}).get("items", []):
            info[it["id"]] = it
    for c in chs:
        it = info.get(c["id"])
        if not it:
            continue
        st = it.get("statistics", {})
        uploads = it["contentDetails"]["relatedPlaylists"]["uploads"]
        try:
            ids = [i["contentDetails"]["videoId"] for i in api(
                "playlistItems", {"part": "contentDetails", "playlistId": uploads, "maxResults": 30}).get("items", [])]
        except RuntimeError:
            ids = []
        vids = []
        if ids:
            for v in api("videos", {"part": "snippet,statistics,contentDetails", "id": ",".join(ids)}).get("items", []):
                s = v.get("statistics", {})
                vids.append({"id": v["id"], "title": v["snippet"]["title"][:100],
                             "published": v["snippet"]["publishedAt"][:16].replace("T", " "),
                             "duration": tf.parse_duration(v["contentDetails"].get("duration")),
                             "views": int(s.get("viewCount", 0)), "likes": int(s.get("likeCount", 0)),
                             "comments": int(s.get("commentCount", 0))})
        snap["channels"][c["id"]] = {"title": it["snippet"]["title"].strip(),
                                     "subscribers": int(st.get("subscriberCount", 0)),
                                     "views": int(st.get("viewCount", 0)),
                                     "videos": int(st.get("videoCount", 0)), "recent": vids}
    os.makedirs(HIST, exist_ok=True)
    path = os.path.join(HIST, date.today().isoformat() + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(snap, f, indent=1, ensure_ascii=False)
    msg = "Competitor snapshot saved: %d channels (%s)" % (len(snap["channels"]), path)
    if not quiet:
        print(msg)
    return msg


# ------------------------------------------------------------------ report
def _snaps(folder):
    if not os.path.isdir(folder):
        return []
    return sorted(f for f in os.listdir(folder) if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json", f))


def _load(folder, name):
    with open(os.path.join(folder, name), encoding="utf-8") as f:
        return json.load(f)


def _older(files, days):
    """The snapshot closest to `days` ago (but not today's)."""
    target = (date.today() - timedelta(days=days)).isoformat()
    older = [f for f in files[:-1] if f[:10] <= target] or files[:-1]
    return older[-1] if older else None


def _age_days(published):
    try:
        d = datetime.strptime(published[:16], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    except ValueError:
        d = datetime.strptime(published[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return max((datetime.now(timezone.utc) - d).total_seconds() / 86400, 0.1)


def _median(xs):
    return statistics.median(xs) if xs else 0


def analyse(days=7):
    files = _snaps(HIST)
    if not files:
        raise RuntimeError("No competitor snapshot yet. Run: snapshot")
    now = _load(HIST, files[-1])
    prev_name = _older(files, days)
    prev = _load(HIST, prev_name) if prev_name else None
    rows, outliers = [], []
    for cid, ch in now["channels"].items():
        vids = ch.get("recent", [])
        med = _median([v["views"] for v in vids])
        newv = [v for v in vids if _age_days(v["published"]) <= days]
        p = (prev or {}).get("channels", {}).get(cid)
        old_views = {v["id"]: v["views"] for v in (p or {}).get("recent", [])}
        rows.append({"id": cid, "title": ch["title"], "subs": ch["subscribers"],
                     "subs_change": ch["subscribers"] - p["subscribers"] if p else None,
                     "new_videos": len(newv), "median_views": int(med),
                     "shorts_share": round(100 * sum(1 for v in vids if v["duration"] <= 180) / len(vids)) if vids else 0,
                     "avg_len": int(_median([v["duration"] for v in vids]))})
        for v in vids:
            age = _age_days(v["published"])
            if age > max(days, 14) or not med:
                continue
            x = v["views"] / med
            if x >= OUTLIER_X:
                gained = v["views"] - old_views[v["id"]] if v["id"] in old_views else None
                outliers.append(dict(v, channel=ch["title"], x=round(x, 1), per_day=int(v["views"] / age),
                                     gained=gained, url="https://youtube.com/shorts/%s" % v["id"]
                                     if v["duration"] <= 180 else "https://youtu.be/%s" % v["id"]))
    rows.sort(key=lambda r: -r["median_views"])
    outliers.sort(key=lambda v: -v["x"])
    us = None
    own = _snaps(OWN_DAILY)
    if own:
        o = _load(OWN_DAILY, own[-1]).get("youtube", {})
        oc, ov = o.get("channel", {}), o.get("videos", [])
        if oc:
            us = {"title": oc.get("title", "us"), "subs": int(oc.get("subscribers") or 0),
                  "new_videos": sum(1 for v in ov if _age_days(v["published"]) <= days),
                  "median_views": int(_median([v["views"] for v in ov]))}
    return {"saved_at": now["saved_at"], "compared_with": prev_name and prev_name[:10],
            "days": days, "channels": rows, "outliers": outliers, "us": us}


def report(days=7, top=10):
    r = analyse(days)
    out = ["COMPETITOR WATCH - YouTube | data %s | last %d days%s" % (
        r["saved_at"], days, (" | growth vs %s" % r["compared_with"]) if r["compared_with"] else
        " | growth: needs 2+ nightly snapshots")]
    out.append("\nChannel | subscribers (change) | new videos | median views | shorts % | median length")
    for c in r["channels"]:
        ch = "" if c["subs_change"] is None else " (%+d)" % c["subs_change"]
        out.append("- %s | %s%s | %d | %s | %d%% | %ss" % (c["title"], tf.fmt(c["subs"]), ch, c["new_videos"],
                                                          tf.fmt(c["median_views"]), c["shorts_share"], c["avg_len"]))
    if r["us"]:
        u = r["us"]
        out.append("- >> US: %s | %s | %d | %s" % (u["title"], tf.fmt(u["subs"]), u["new_videos"], tf.fmt(u["median_views"])))
    out.append("\nOUTLIERS (videos that beat their channel's median %sx+, last %d days) = proven ideas:"
               % (OUTLIER_X, max(days, 14)))
    if not r["outliers"]:
        out.append("  none right now")
    for i, v in enumerate(r["outliers"][:top], 1):
        g = "" if v["gained"] is None else " | +%s since last check" % tf.fmt(v["gained"])
        out.append("%d. %sx | %s views | %s/day%s | %ss | %s | %s\n   %s" % (
            i, v["x"], tf.fmt(v["views"]), tf.fmt(v["per_day"]), g, v["duration"], v["channel"], v["title"], v["url"]))
    text = "\n".join(out)
    os.makedirs(DIR, exist_ok=True)
    with open(os.path.join(DIR, "latest_report.json"), "w", encoding="utf-8") as f:
        json.dump(r, f, indent=1, ensure_ascii=False)
    return text


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    arg = " ".join(sys.argv[2:])
    try:
        if cmd == "add":
            print(add(arg))
        elif cmd == "remove":
            print(remove(arg))
        elif cmd == "list":
            print(list_text())
        elif cmd == "snapshot":
            snapshot()
        elif cmd == "report":
            print(report(int(arg or 7)))
        else:
            print(__doc__)
    except RuntimeError as e:
        print("\nPROBLEM: %s" % e)
        sys.exit(1)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    clients.banner()
    main()
