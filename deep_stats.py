# Aviation Daily - deep stats for Instagram + YouTube (free, standard library only)
#
#   python deep_stats.py posts 10      -> Instagram per-post: views, watch time, follows, profile visits
#   python deep_stats.py account 7     -> Instagram account: reach, engaged accounts, follows/unfollows
#   python deep_stats.py audience      -> Instagram followers: age, gender, countries, cities
#   python deep_stats.py stories       -> Instagram live stories stats (also saved, they vanish after 24h)
#   python deep_stats.py retention [LINK]  -> YouTube: where viewers stop watching (top 3 videos if no link)
#   python deep_stats.py youtube 28    -> YouTube: subscribers vs not, day-by-day, traffic per video
#   python deep_stats.py sources 28    -> YouTube: search words, suggesting videos, outside sites
#   python deep_stats.py whatworks     -> best time/day + content formula (Instagram + YouTube)
#   python deep_stats.py snapshot      -> save today's numbers to stats_history (run daily)
#   python deep_stats.py growth 7      -> compare saved days: follower / subscriber / view growth
import json, os, sys, re
from datetime import date, datetime, timedelta, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ig_poster as ig
import youtube_poster as yt

import clients


def _set_paths(base, info=None):
    """Stats history of the active client (see clients.py)."""
    global HIST, DAILY, STORIES_FILE, REACH_DIR
    HIST = os.path.join(base, "stats_history")
    DAILY = os.path.join(HIST, "daily")
    STORIES_FILE = os.path.join(HIST, "stories.json")
    REACH_DIR = os.path.join(HIST, "yt_reach")


clients.register(sys.modules[__name__])

# Instagram metrics we try for each kind of post. Unsupported ones are skipped automatically.
IG_METRICS = {
    "REELS": ["views", "reach", "likes", "comments", "shares", "saved", "total_interactions",
              "ig_reels_avg_watch_time", "ig_reels_video_view_total_time", "follows", "profile_visits"],
    "FEED": ["views", "reach", "likes", "comments", "shares", "saved", "total_interactions",
             "follows", "profile_visits", "profile_activity"],
    "STORY": ["views", "reach", "replies", "shares", "total_interactions", "follows",
              "profile_visits", "navigation"],
}
_unsupported = {}  # media kind -> set of metrics Instagram refused


def _tok():
    return ig.refresh_token(ig.load_config())["access_token"]


def _val(item):
    if "total_value" in item:
        tv = item["total_value"]
        if tv.get("breakdowns"):
            out = {}
            for b in tv["breakdowns"]:
                for r in b.get("results", []):
                    out[",".join(r.get("dimension_values", []))] = r.get("value")
            return out
        return tv.get("value")
    vals = item.get("values") or [{}]
    return vals[0].get("value")


def _media_insights(mid, kind, t):
    """Ask for all metrics at once; if Instagram refuses, ask one by one and remember what fails."""
    bad = _unsupported.setdefault(kind, set())
    metrics = [m for m in IG_METRICS.get(kind, IG_METRICS["FEED"]) if m not in bad]
    out = {}
    group = [m for m in metrics if m != "navigation"]
    single = [m for m in metrics if m == "navigation"]
    try:
        data = ig._get(mid + "/insights", {"metric": ",".join(group)}, t).get("data", [])
        out = {d["name"]: _val(d) for d in data}
    except RuntimeError as e:
        if "permission" in str(e).lower() and "metric" not in str(e).lower():
            raise
        single = metrics
    for m in single:
        params = {"metric": m}
        if m == "navigation":
            params["breakdown"] = "story_navigation_action_type"
        try:
            data = ig._get(mid + "/insights", params, t).get("data", [])
            for d in data:
                out[d["name"]] = _val(d)
        except RuntimeError:
            bad.add(m)
    return out


def _kind(m):
    p = m.get("media_product_type", "FEED")
    return p if p in IG_METRICS else "FEED"


def _sec(ms):
    try:
        return "%.1fs" % (float(ms) / 1000)
    except (TypeError, ValueError):
        return "-"


# ======================================================================= Instagram
def ig_posts(limit=10, quiet=False):
    t = _tok()
    media = ig._get("me/media", {"fields": "id,caption,media_type,media_product_type,permalink,timestamp,"
                                           "like_count,comments_count", "limit": limit}, t).get("data", [])
    rows = []
    for m in media:
        ins = _media_insights(m["id"], _kind(m), t)
        rows.append({"id": m["id"], "date": m["timestamp"][:10], "type": _kind(m), "link": m.get("permalink"),
                     "caption": (m.get("caption") or "").split("\n")[0][:60], **ins})
    if quiet:
        return rows
    print("INSTAGRAM - last %d posts\n" % len(rows))
    print("%-10s %-5s %6s %6s %7s %6s %5s %5s %5s %5s  %s" % (
        "DATE", "TYPE", "VIEWS", "REACH", "AVG.W", "INTER", "SHARE", "SAVE", "FOLLW", "PROF", "CAPTION"))
    for r in rows:
        print("%-10s %-5s %6s %6s %7s %6s %5s %5s %5s %5s  %s" % (
            r["date"], r["type"][:5], r.get("views", "-"), r.get("reach", "-"),
            _sec(r.get("ig_reels_avg_watch_time")), r.get("total_interactions", "-"), r.get("shares", "-"),
            r.get("saved", "-"), r.get("follows", "-"), r.get("profile_visits", "-"), r["caption"][:38]))
    print("\nAVG.W = average seconds each view watched (Reels only). FOLLW = people who followed from this post. "
          "PROF = profile visits from this post. '-' = Instagram doesn't give this number for that post type.")
    best = [r for r in rows if isinstance(r.get("follows"), int) and r["follows"] > 0]
    if best:
        b = max(best, key=lambda r: r["follows"])
        print("Best post for new followers: %s (+%s) %s" % (b["caption"][:50], b["follows"], b["link"]))
    return None


def ig_account(days=7, quiet=False):
    t = _tok()
    me = ig._get("me", {"fields": "username,followers_count,follows_count,media_count"}, t)
    days = max(1, min(int(days), 30))
    until = int(datetime.now(timezone.utc).timestamp())
    since = until - days * 86400
    out = {"username": me.get("username"), "followers": me.get("followers_count"),
           "following": me.get("follows_count"), "posts": me.get("media_count"), "days": days}
    for m in ["reach", "views", "accounts_engaged", "total_interactions", "likes", "comments", "shares",
              "saves", "replies", "profile_links_taps"]:
        try:
            d = ig._get("me/insights", {"metric": m, "period": "day", "metric_type": "total_value",
                                         "since": since, "until": until}, t).get("data", [])
            if d:
                out[m] = _val(d[0])
        except RuntimeError:
            pass
    try:
        d = ig._get("me/insights", {"metric": "follows_and_unfollows", "period": "day", "metric_type": "total_value",
                                     "breakdown": "follow_type", "since": since, "until": until}, t).get("data", [])
        if d:
            v = _val(d[0])
            out["follows_and_unfollows"] = v
    except RuntimeError:
        pass
    try:  # daily new followers (Instagram gives the last 30 days, needs 100+ followers)
        d = ig._get("me/insights", {"metric": "follower_count", "period": "day",
                                     "since": since, "until": until}, t).get("data", [])
        if d:
            out["new_followers_by_day"] = {v["end_time"][:10]: v["value"] for v in d[0].get("values", [])}
    except RuntimeError:
        pass
    if quiet:
        return out
    print("INSTAGRAM ACCOUNT @%s - last %d days\n" % (out["username"], days))
    print("  Followers now: %s | Following: %s | Posts: %s" % (out["followers"], out["following"], out["posts"]))
    labels = [("reach", "Accounts reached"), ("views", "Views"), ("accounts_engaged", "Accounts engaged"),
              ("total_interactions", "Interactions"), ("likes", "Likes"), ("comments", "Comments"),
              ("shares", "Shares"), ("saves", "Saves"), ("replies", "Story replies"),
              ("profile_links_taps", "Profile link/button taps")]
    for k, name in labels:
        if k in out:
            print("  %-26s %s" % (name + ":", out[k]))
    fu = out.get("follows_and_unfollows")
    if isinstance(fu, dict):
        print("  New follows: %s | Unfollows: %s" % (fu.get("FOLLOWER", 0), fu.get("NON_FOLLOWER", 0)))
    elif fu is not None:
        print("  Follows / unfollows:       %s" % fu)
    nf = out.get("new_followers_by_day")
    if nf:
        print("  New followers by day:      " + " | ".join("%s: %s" % (k[5:], v) for k, v in sorted(nf.items())))
    return None


def ig_audience(quiet=False):
    t = _tok()
    out = {}
    for metric, extra in [("follower_demographics", {}),
                          ("engaged_audience_demographics", {"timeframe": "this_month"})]:
        out[metric] = {}
        for bd in ["age", "gender", "country", "city"]:
            p = {"metric": metric, "period": "lifetime", "metric_type": "total_value", "breakdown": bd}
            p.update(extra)
            if metric == "follower_demographics":
                p["timeframe"] = "this_month"
            try:
                d = ig._get("me/insights", p, t).get("data", [])
                if d:
                    out[metric][bd] = _val(d[0])
            except RuntimeError as e:
                out[metric][bd] = "not available (%s)" % str(e)[:90]
    if quiet:
        return out
    names = {"follower_demographics": "YOUR FOLLOWERS",
             "engaged_audience_demographics": "PEOPLE WHO ENGAGED THIS MONTH"}
    for metric, parts in out.items():
        print(names[metric])
        for bd, v in parts.items():
            if isinstance(v, dict) and v:
                total = sum(x for x in v.values() if isinstance(x, (int, float))) or 1
                top = sorted(v.items(), key=lambda kv: -kv[1])[:8]
                print("  %-8s %s" % (bd + ":", " | ".join("%s %.0f%%" % (k, 100.0 * n / total) for k, n in top)))
            else:
                print("  %-8s %s" % (bd + ":", v or "no data"))
        print()
    print("(Instagram only shows audience data when the account has about 100+ followers.)")
    return None


def _load_stories():
    try:
        with open(STORIES_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def ig_stories(quiet=False):
    t = _tok()
    live = ig._get("me/stories", {"fields": "id,media_type,permalink,timestamp"}, t).get("data", [])
    saved = _load_stories()
    for s in live:
        ins = _media_insights(s["id"], "STORY", t)
        saved[s["id"]] = {"date": s["timestamp"][:16].replace("T", " "), "type": s.get("media_type"),
                          "link": s.get("permalink"), "updated": datetime.now().strftime("%Y-%m-%d %H:%M"), **ins}
    os.makedirs(HIST, exist_ok=True)
    with open(STORIES_FILE, "w", encoding="utf-8") as f:
        json.dump(saved, f, indent=1, ensure_ascii=False)
    if quiet:
        return {"live": len(live), "saved_total": len(saved)}
    print("INSTAGRAM STORIES - %d live now, %d saved in history\n" % (len(live), len(saved)))
    for sid, s in sorted(saved.items(), key=lambda kv: kv[1]["date"], reverse=True)[:15]:
        nav = s.get("navigation")
        navtxt = ""
        if isinstance(nav, dict):
            navtxt = " | " + ", ".join("%s %s" % (k.lower().replace("_", " "), v) for k, v in nav.items())
        print("%s %-5s | views %s | reach %s | replies %s | shares %s | follows %s | profile %s%s" % (
            s["date"], (s.get("type") or "")[:5], s.get("views", "-"), s.get("reach", "-"), s.get("replies", "-"),
            s.get("shares", "-"), s.get("follows", "-"), s.get("profile_visits", "-"), navtxt))
    print("\nTap forward = skipped to next story, tap back = re-watched, tap exit / swipe = left. "
          "Numbers are saved here because Instagram deletes story stats after 24 hours.")
    return None


# ======================================================================= YouTube
def _dur_seconds(iso):
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def _range(days):
    end = date.today()
    return (end - timedelta(days=int(days))).isoformat(), end.isoformat()


def yt_retention(video=None, days=90):
    s, e = _range(days)
    if video:
        ids = [yt.video_id(video)]
    else:
        top = yt._report(*_range(28), "views", dimensions="video", sort="-views", max_results=3)
        ids = [r["video"] for r in top]
        if not ids:
            print("No views in the last 28 days yet.")
            return
    info = {v["id"]: v for v in yt.api("GET", "/videos", {"part": "snippet,contentDetails",
                                                          "id": ",".join(ids)}).get("items", [])}
    for vid in ids:
        v = info.get(vid, {})
        title = v.get("snippet", {}).get("title", vid)
        length = _dur_seconds(v.get("contentDetails", {}).get("duration"))
        rows = yt._report(s, e, "audienceWatchRatio,relativeRetentionPerformance",
                          dimensions="elapsedVideoTimeRatio", filters="video==" + vid)
        print("RETENTION | %s (%ss)  https://youtube.com/shorts/%s" % (title[:70], length, vid))
        if not rows:
            print("  No retention data yet (YouTube needs some views and 1-2 days).\n")
            continue
        pts = [(float(r["elapsedVideoTimeRatio"]), float(r["audienceWatchRatio"]),
                float(r.get("relativeRetentionPerformance") or 0)) for r in rows]

        def at(p):
            return min(pts, key=lambda x: abs(x[0] - p))

        marks = []
        for p in (0.01, 0.1, 0.25, 0.5, 0.75, 0.95):
            x = at(p)
            sec = "%ds" % round(x[0] * length) if length else "%d%%" % round(x[0] * 100)
            marks.append("%s: %d%%" % (sec, round(x[1] * 100)))
        print("  Still watching at  " + " | ".join(marks))
        drops = [(pts[i][0], pts[i - 1][1] - pts[i][1]) for i in range(1, len(pts))]
        drops = sorted(drops, key=lambda d: -d[1])[:3]
        print("  Biggest drop-offs: " + ", ".join(
            "%s (-%d%%)" % (("%ds" % round(p * length)) if length else "%d%%" % round(p * 100), round(d * 100))
            for p, d in drops if d > 0))
        rel = sum(x[2] for x in pts) / len(pts)
        print("  Compared with similar videos on YouTube: %s (0.5 = average)" % (
            "%.2f %s" % (rel, "above average" if rel > 0.55 else "below average" if rel < 0.45 else "about average")))
        if pts[-1][1] > 1.0 or max(x[1] for x in pts) > 1.0:
            print("  Over 100% means people re-watch / loop parts of it (great for Shorts).")
        print()


def yt_deep(days=28):
    s, e = _range(days)
    print("YOUTUBE DEEP STATS | %s to %s\n" % (s, e))
    sub = yt._report(s, e, "views,averageViewPercentage,averageViewDuration", dimensions="subscribedStatus")
    if sub:
        print("SUBSCRIBERS vs NOT")
        for r in sub:
            print("  %-15s %6s views | %.0f%% watched | avg %s" % (
                "Subscribers" if r["subscribedStatus"] == "SUBSCRIBED" else "Not subscribed",
                r["views"], float(r["averageViewPercentage"]), yt._mmss(r["averageViewDuration"])))
        print()
    try:
        ct = yt._report(s, e, "views,averageViewPercentage", dimensions="creatorContentType")
        if ct:
            print("SHORTS vs LONG VIDEOS")
            for r in ct:
                print("  %-18s %6s views | %.0f%% watched" % (r["creatorContentType"].replace("_", " ").title(),
                                                             r["views"], float(r["averageViewPercentage"])))
            print()
    except Exception:
        pass
    day = yt._report(s, e, "views,estimatedMinutesWatched,subscribersGained,subscribersLost",
                     dimensions="day", sort="day")
    if day:
        print("DAY BY DAY")
        peak = max(int(r["views"]) for r in day) or 1
        for r in day:
            bar = "#" * max(0, round(30 * int(r["views"]) / peak))
            print("  %s %6s views  +%s/-%s subs  %s" % (r["day"][5:], r["views"], r["subscribersGained"],
                                                       r["subscribersLost"], bar))
        print()
    top = yt._report(s, e, "views", dimensions="video", sort="-views", max_results=5)
    if top:
        titles = {v["id"]: v["snippet"]["title"] for v in yt.api(
            "GET", "/videos", {"part": "snippet", "id": ",".join(r["video"] for r in top)}).get("items", [])}
        print("WHERE EACH TOP VIDEO GOT ITS VIEWS")
        for r in top:
            src = yt._report(s, e, "views", dimensions="insightTrafficSourceType", sort="-views",
                             filters="video==" + r["video"])
            tot = sum(int(x["views"]) for x in src) or 1
            parts = ", ".join("%s %d%%" % (yt.TRAFFIC_NAMES.get(x["insightTrafficSourceType"],
                                                                x["insightTrafficSourceType"].title()),
                                           round(100.0 * int(x["views"]) / tot)) for x in src[:4])
            print("  %s views | %s\n     %s" % (r["views"], titles.get(r["video"], r["video"])[:70], parts))


# ======================================================================= YouTube: how people find you
def yt_sources(days=28):
    """Search words people typed, other videos that sent viewers, and outside websites."""
    s, e = _range(days)
    print("HOW PEOPLE FIND YOUR YOUTUBE VIDEOS | %s to %s\n" % (s, e))

    def detail(kind, n=25):
        try:
            return yt._report(s, e, "views,estimatedMinutesWatched", dimensions="insightTrafficSourceDetail",
                              filters="insightTrafficSourceType==" + kind, sort="-views", max_results=n)
        except Exception as ex:
            print("  (%s not available: %s)" % (kind, str(ex)[:120]))
            return []

    srch = detail("YT_SEARCH")
    print("SEARCH WORDS THAT BROUGHT VIEWERS")
    if srch:
        for r in srch:
            print("  %5s views | %s" % (r["views"], r["insightTrafficSourceDetail"]))
    else:
        print("  none yet (YouTube only lists words with enough searches)")
    print()

    rel = detail("RELATED_VIDEO", 15)
    print("OTHER VIDEOS THAT SENT YOU VIEWERS (YouTube showed your video next to these)")
    if rel:
        ids = [r["insightTrafficSourceDetail"] for r in rel]
        info = {}
        try:
            for v in yt.api("GET", "/videos", {"part": "snippet", "id": ",".join(ids)}).get("items", []):
                info[v["id"]] = (v["snippet"]["channelTitle"], v["snippet"]["title"])
        except Exception:
            pass
        for r in rel:
            ch, ti = info.get(r["insightTrafficSourceDetail"], ("?", r["insightTrafficSourceDetail"]))
            print("  %5s views | %s - %s" % (r["views"], ch[:25], ti[:60]))
    else:
        print("  none yet (almost all your views come from the Shorts feed)")
    print()

    ext = detail("EXT_URL", 10)
    if ext:
        print("OUTSIDE WEBSITES / APPS")
        for r in ext:
            print("  %5s views | %s" % (r["views"], r["insightTrafficSourceDetail"]))
        print()
    try:
        sh = yt._report(s, e, "shares", dimensions="sharingService", sort="-shares", max_results=8)
        if sh:
            print("WHERE PEOPLE SHARED YOUR VIDEOS")
            print("  " + " | ".join("%s %s" % (r["sharingService"].replace("_", " ").title(), r["shares"]) for r in sh))
    except Exception:
        pass


# ======================================================================= what works: time + content formula
LOCAL_TZ = timezone(timedelta(hours=4))  # Oman
DAYS_ = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
TOPIC_RULES = [
    ("On purpose / secret / test", r"on purpose|secret|\btests?\b|they (make|burn|drag|fire)|why they"),
    ("Why / how / feels", r"\bwhy\b|\bhow\b|feels|can.t trust|that (little|moment)|what happens"),
    ("Money / airline news", r"billion|million|profit|loss|forecast|\$\d|revenue|record"),
    ("Accident / incident story", r"crash|accident|burning|emergency|hijack|incident|people\. 1|flashback"),
]


def _topic(text):
    t = (text or "").strip().split("\n")[0].split("#")[0].lower()  # only the hook line
    for name, rx in TOPIC_RULES:
        if re.search(rx, t):
            return name
    return "Other"


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return 0
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


def _table(title, rows, key, val, extra=None, min_n=1):
    groups = {}
    for r in rows:
        k = key(r)
        if k is None:
            continue
        groups.setdefault(k, []).append(r)
    out = []
    for k, rs in groups.items():
        vs = [val(r) for r in rs if val(r) is not None]
        if len(vs) >= min_n:
            out.append((k, len(vs), _median(vs), extra(rs) if extra else ""))
    if not out:
        return
    print(title)
    for k, n, med, ex in sorted(out, key=lambda x: -x[2]):
        print("  %-28s %2d posts | median views %7s %s" % (k, n, "{:,}".format(int(med)), ex))
    print()


def _hour_band(h):
    return "%02d-%02d" % (h - h % 3, h - h % 3 + 3)


def what_works():
    """Best day/time and content formula from your own posts (Oman time)."""
    print("WHAT WORKS FOR YOU (from your own posts; Oman time; median = typical post, ignores one-off hits)\n")
    # ---------------- Instagram
    try:
        t = _tok()
        media = ig._get("me/media", {"fields": "id,caption,media_product_type,timestamp,like_count,comments_count",
                                     "limit": 50}, t).get("data", [])
        rows = []
        for m in media:
            ins = _media_insights(m["id"], _kind(m), t)
            ts = datetime.strptime(m["timestamp"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone(LOCAL_TZ)
            cap = m.get("caption") or ""
            rows.append({"views": ins.get("views"), "watch": ins.get("ig_reels_avg_watch_time"),
                         "shares": ins.get("shares"), "type": _kind(m), "dt": ts,
                         "caplen": len(cap), "tags": cap.count("#"), "topic": _topic(cap)})
        rows = [r for r in rows if isinstance(r["views"], int)]
        print("=== INSTAGRAM (%d posts) ===\n" % len(rows))
        aw = lambda rs: "| avg watch %s" % _sec(sum(r["watch"] for r in rs if r["watch"]) / max(1, len([r for r in rs if r["watch"]])))
        _table("BY TOPIC", rows, lambda r: r["topic"], lambda r: r["views"], aw)
        _table("BY POST TIME (Oman)", rows, lambda r: _hour_band(r["dt"].hour), lambda r: r["views"])
        _table("BY DAY", rows, lambda r: DAYS_[r["dt"].weekday()], lambda r: r["views"])
        _table("BY CAPTION LENGTH", rows, lambda r: "short (<150 chars)" if r["caplen"] < 150 else
               "medium (150-400)" if r["caplen"] <= 400 else "long (400+)", lambda r: r["views"])
        _table("BY NUMBER OF HASHTAGS", rows, lambda r: "0-3" if r["tags"] <= 3 else "4-7" if r["tags"] <= 7 else "8+",
               lambda r: r["views"])
        w = [r for r in rows if r["watch"]]
        if len(w) >= 4:
            w.sort(key=lambda r: r["watch"])
            half = len(w) // 2
            print("WATCH TIME vs VIEWS: Reels watched under %s got median %s views; Reels watched longer got %s views.\n" % (
                _sec(w[half]["watch"]), "{:,}".format(int(_median([r["views"] for r in w[:half]]))),
                "{:,}".format(int(_median([r["views"] for r in w[half:]])))))
    except Exception as ex:
        print("Instagram part failed: %s\n" % ex)
    # ---------------- YouTube
    try:
        ch = yt._channel()
        uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
        ids = [i["contentDetails"]["videoId"] for i in yt.api("GET", "/playlistItems", {
            "part": "contentDetails", "playlistId": uploads, "maxResults": 50}).get("items", [])]
        vids = yt.api("GET", "/videos", {"part": "snippet,statistics,contentDetails", "id": ",".join(ids)}).get("items", [])
        ret = {}
        try:
            for r in yt._report((date.today() - timedelta(days=365)).isoformat(), date.today().isoformat(),
                                "views,averageViewPercentage", dimensions="video", sort="-views", max_results=50):
                ret[r["video"]] = float(r["averageViewPercentage"])
        except Exception:
            pass
        rows = []
        for v in vids:
            ts = datetime.strptime(v["snippet"]["publishedAt"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone(LOCAL_TZ)
            title = v["snippet"]["title"]
            rows.append({"views": int(v.get("statistics", {}).get("viewCount", 0)), "dt": ts,
                         "len": _dur_seconds(v["contentDetails"].get("duration")), "title": title,
                         "tlen": len(title.split("#")[0].strip()), "topic": _topic(title), "ret": ret.get(v["id"])})
        print("=== YOUTUBE (%d videos) ===\n" % len(rows))
        rt = lambda rs: ("| avg %%watched %.0f%%" % (sum(r["ret"] for r in rs if r["ret"]) / len([r for r in rs if r["ret"]]))
                         if [r for r in rs if r["ret"]] else "")
        _table("BY TOPIC", rows, lambda r: r["topic"], lambda r: r["views"], rt)
        _table("BY VIDEO LENGTH", rows, lambda r: "under 30s" if r["len"] < 30 else "30-45s" if r["len"] < 45 else
               "45-60s" if r["len"] <= 60 else "over 60s", lambda r: r["views"], rt)
        _table("BY UPLOAD TIME (Oman)", rows, lambda r: _hour_band(r["dt"].hour), lambda r: r["views"])
        _table("BY DAY", rows, lambda r: DAYS_[r["dt"].weekday()], lambda r: r["views"])
        _table("BY TITLE LENGTH (without hashtags)", rows, lambda r: "short (<40 chars)" if r["tlen"] < 40 else
               "medium (40-60)" if r["tlen"] <= 60 else "long (60+)", lambda r: r["views"])
    except Exception as ex:
        print("YouTube part failed: %s\n" % ex)
    print("Note: with few posts per group these are hints, not rules. They get more reliable as you post more.")


# ======================================================================= YouTube Reach (impressions + CTR) via Reporting API
REPORTING = "https://youtubereporting.googleapis.com/v1"
REACH_TYPE = "channel_reach_combined_a1"


def _rep_api(method, path, params=None, json_body=None):
    try:
        return yt.http(method, REPORTING + path, params=params, json_body=json_body,
                       headers={"Authorization": "Bearer " + yt.access_token()})
    except yt.YTError as e:
        t = str(e)
        if "has not been used" in t or "accessNotConfigured" in t or "disabled" in t.lower():
            raise yt.YTError("YouTube Reporting API is not turned on in 'My First Project'. Open "
                             "https://console.cloud.google.com/apis/library/youtubereporting.googleapis.com"
                             "?project=buoyant-road-512407-d3 and click Enable, wait 2 minutes, then try again.\n"
                             "(Google said: %s)" % t[:300])
        raise


def _reach_job(create=True):
    jobs = _rep_api("GET", "/jobs").get("jobs", [])
    for j in jobs:
        if j.get("reportTypeId") == REACH_TYPE:
            return j, False
    if not create:
        return None, False
    j = _rep_api("POST", "/jobs", json_body={"reportTypeId": REACH_TYPE, "name": "Aviation Daily reach"})
    return j, True


def _download_reports(job):
    os.makedirs(REACH_DIR, exist_ok=True)
    reports, token = [], None
    while True:
        params = {"pageSize": 100}
        if token:
            params["pageToken"] = token
        r = _rep_api("GET", "/jobs/%s/reports" % job["id"], params=params)
        reports += r.get("reports", [])
        token = r.get("nextPageToken")
        if not token:
            break
    new = 0
    for rp in reports:
        path = os.path.join(REACH_DIR, "%s_%s.csv" % (rp["startTime"][:10], rp["id"]))
        if os.path.exists(path):
            continue
        resp = yt.http("GET", rp["downloadUrl"], headers={"Authorization": "Bearer " + yt.access_token()}, raw=True)
        with resp:
            data = resp.read()
        if data[:2] == b"\x1f\x8b":
            import gzip
            data = gzip.decompress(data)
        with open(path, "wb") as f:
            f.write(data)
        new += 1
    return len(reports), new


def yt_reach(days=28):
    """Thumbnail impressions and click-through rate (CTR) per video and per traffic source."""
    import csv, io
    job, created = _reach_job()
    if created:
        print("Reach report switched ON just now (job created %s)." % job.get("createTime", "")[:16])
        print("YouTube makes the first daily reports within about 1-2 days. Ask again tomorrow or the day after.")
        return
    total, new = _download_reports(job)
    files = sorted(f for f in os.listdir(REACH_DIR) if f.endswith(".csv")) if os.path.isdir(REACH_DIR) else []
    if not files:
        print("Reach report is ON (since %s) but YouTube hasn't made any reports yet. Usually 1-2 days." %
              job.get("createTime", "")[:10])
        return
    since = (date.today() - timedelta(days=int(days))).strftime("%Y%m%d")
    per_vid, per_src, per_day = {}, {}, {}
    rows_seen = 0
    for fn in files:
        with open(os.path.join(REACH_DIR, fn), encoding="utf-8") as f:
            for r in csv.DictReader(io.StringIO(f.read())):
                if r.get("date", "") < since:
                    continue
                try:
                    imp = float(r.get("video_thumbnail_impressions") or 0)
                    ctr = float(r.get("video_thumbnail_impressions_ctr") or 0)
                except ValueError:
                    continue
                if ctr > 1:
                    ctr = ctr / 100.0
                clicks = imp * ctr
                rows_seen += 1
                for d, k in ((per_vid, r.get("video_id")), (per_src, r.get("traffic_source_type")),
                             (per_day, r.get("date"))):
                    a = d.setdefault(k, [0.0, 0.0])
                    a[0] += imp
                    a[1] += clicks
    if not rows_seen:
        print("Reports downloaded (%d) but no rows for the last %d days yet." % (total, days))
        return
    ti = sum(v[0] for v in per_vid.values())
    tc = sum(v[1] for v in per_vid.values())
    dates = sorted(per_day)
    print("YOUTUBE REACH | %s to %s (%d daily reports, %d new)\n" % (
        dates[0], dates[-1], len(files), new))
    print("  Thumbnail impressions: %s | Click-through rate: %.1f%%\n" % ("{:,}".format(int(ti)), 100 * tc / ti if ti else 0))
    src_names = {"0": "Direct", "1": "YouTube ads", "3": "Browse / home", "4": "Channel page", "5": "YouTube search",
                 "7": "Suggested videos", "8": "Other YouTube", "9": "Outside websites", "11": "Video cards",
                 "14": "Playlists", "17": "Notifications", "18": "Playlist page", "19": "Paid promotion",
                 "20": "Mentions", "23": "Endscreens", "24": "Shorts feed", "25": "Product pages",
                 "26": "Hashtag pages", "27": "Sound pages", "28": "Live redirect", "30": "Remix", "31": "Vertical live"}
    print("BY WHERE THE THUMBNAIL WAS SHOWN")
    for k, (imp, cl) in sorted(per_src.items(), key=lambda kv: -kv[1][0])[:8]:
        print("  %-20s %8s impressions | CTR %.1f%%" % (src_names.get(str(k), "source %s" % k),
                                                       "{:,}".format(int(imp)), 100 * cl / imp if imp else 0))
    print()
    top = sorted(per_vid.items(), key=lambda kv: -kv[1][0])[:10]
    titles = {}
    try:
        for v in yt.api("GET", "/videos", {"part": "snippet", "id": ",".join(k for k, _ in top if k)}).get("items", []):
            titles[v["id"]] = v["snippet"]["title"]
    except Exception:
        pass
    print("BY VIDEO (most impressions first)")
    for k, (imp, cl) in top:
        print("  %8s impressions | CTR %4.1f%% | %s" % ("{:,}".format(int(imp)), 100 * cl / imp if imp else 0,
                                                       titles.get(k, k)[:65]))
    print("\nCTR = how many people who saw the cover clicked it. Typical YouTube CTR is 2-10%. "
          "Shorts in the Shorts feed play automatically, so their impressions there are not counted as thumbnail clicks.")


# ======================================================================= history
def snapshot():
    """Save today's numbers so growth can be compared later. Safe to run many times a day."""
    os.makedirs(DAILY, exist_ok=True)
    snap = {"saved_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "instagram": {}, "youtube": {}}
    problems = []
    try:
        snap["instagram"]["account"] = ig_account(1, quiet=True)
        snap["instagram"]["posts"] = ig_posts(25, quiet=True)
    except Exception as e:
        problems.append("Instagram: %s" % e)
    try:
        snap["instagram"]["stories"] = ig_stories(quiet=True)
    except Exception as e:
        problems.append("Instagram stories: %s" % e)
    try:
        ch = yt._channel()
        st = ch.get("statistics", {})
        snap["youtube"]["channel"] = {"title": ch["snippet"]["title"], "subscribers": st.get("subscriberCount"),
                                      "views": st.get("viewCount"), "videos": st.get("videoCount")}
        uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
        ids = [i["contentDetails"]["videoId"] for i in yt.api(
            "GET", "/playlistItems", {"part": "contentDetails", "playlistId": uploads,
                                      "maxResults": 50}).get("items", [])]
        vids = []
        if ids:
            for v in yt.api("GET", "/videos", {"part": "snippet,statistics", "id": ",".join(ids)}).get("items", []):
                s = v.get("statistics", {})
                vids.append({"id": v["id"], "title": v["snippet"]["title"][:80],
                             "published": v["snippet"]["publishedAt"][:10],
                             "views": int(s.get("viewCount", 0)), "likes": int(s.get("likeCount", 0)),
                             "comments": int(s.get("commentCount", 0))})
        snap["youtube"]["videos"] = vids
    except Exception as e:
        problems.append("YouTube: %s" % e)
    try:  # keep YouTube reach reports on disk (Google deletes old ones)
        job, _ = _reach_job(create=False)
        if job:
            _download_reports(job)
    except Exception:
        pass
    path = os.path.join(DAILY, date.today().isoformat() + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(snap, f, indent=1, ensure_ascii=False)
    ia = snap["instagram"].get("account", {})
    yc = snap["youtube"].get("channel", {})
    print("Saved today's stats -> stats_history/daily/%s.json" % date.today().isoformat())
    print("  Instagram followers: %s | YouTube subscribers: %s | YouTube total views: %s" % (
        ia.get("followers", "?"), yc.get("subscribers", "?"), yc.get("views", "?")))
    for p in problems:
        print("  PROBLEM %s" % p)


def _load_day(d):
    try:
        with open(os.path.join(DAILY, d + ".json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def growth(days=7):
    if not os.path.isdir(DAILY):
        print("No saved days yet. Run a snapshot first (it should run automatically every night).")
        return
    files = sorted(f[:-5] for f in os.listdir(DAILY) if f.endswith(".json"))
    if not files:
        print("No saved days yet.")
        return
    newest = files[-1]
    target = (date.fromisoformat(newest) - timedelta(days=int(days))).isoformat()
    older = [f for f in files if f <= target] or files[:1]
    oldest = older[-1]
    a, b = _load_day(oldest), _load_day(newest)
    if oldest == newest:
        print("Only one saved day (%s) so far - growth needs at least 2 days of snapshots." % newest)
        return
    print("GROWTH %s -> %s\n" % (oldest, newest))

    def num(x):
        try:
            return int(x)
        except (TypeError, ValueError):
            return None

    def line(name, x, y):
        x, y = num(x), num(y)
        if x is None or y is None:
            print("  %-26s ?" % name)
        else:
            print("  %-26s %s -> %s (%+d)" % (name, x, y, y - x))

    ia, ib = a["instagram"].get("account", {}), b["instagram"].get("account", {})
    ya, yb = a["youtube"].get("channel", {}), b["youtube"].get("channel", {})
    line("Instagram followers", ia.get("followers"), ib.get("followers"))
    line("Instagram posts", ia.get("posts"), ib.get("posts"))
    line("YouTube subscribers", ya.get("subscribers"), yb.get("subscribers"))
    line("YouTube total views", ya.get("views"), yb.get("views"))
    line("YouTube videos", ya.get("videos"), yb.get("videos"))
    old = {p["id"]: p for p in a["instagram"].get("posts", [])}
    gains = []
    for p in b["instagram"].get("posts", []):
        o = old.get(p["id"], {})
        v1, v0 = num(p.get("views")), num(o.get("views")) or 0
        if v1 is not None:
            gains.append((v1 - v0, p))
    if gains:
        print("\nINSTAGRAM POSTS THAT GREW MOST")
        for g, p in sorted(gains, key=lambda x: -x[0])[:5]:
            print("  +%s views | %s | %s" % (g, p["date"], p["caption"][:55]))
    oldv = {v["id"]: v for v in a["youtube"].get("videos", [])}
    vg = [(v["views"] - oldv.get(v["id"], {}).get("views", 0), v) for v in b["youtube"].get("videos", [])]
    if vg:
        print("\nYOUTUBE VIDEOS THAT GREW MOST")
        for g, v in sorted(vg, key=lambda x: -x[0])[:5]:
            print("  +%s views | %s | %s" % (g, v["published"], v["title"][:55]))


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "snapshot"
    arg = sys.argv[2] if len(sys.argv) > 2 else None
    try:
        if cmd == "posts":
            ig_posts(int(arg or 10))
        elif cmd == "account":
            ig_account(int(arg or 7))
        elif cmd == "audience":
            ig_audience()
        elif cmd == "stories":
            ig_stories()
        elif cmd == "retention":
            yt_retention(arg)
        elif cmd == "youtube":
            yt_deep(int(arg or 28))
        elif cmd == "sources":
            yt_sources(int(arg or 28))
        elif cmd == "whatworks":
            what_works()
        elif cmd == "reach":
            yt_reach(int(arg or 28))
        elif cmd == "snapshot":
            snapshot()
        elif cmd == "growth":
            growth(int(arg or 7))
        else:
            print(__doc__ or "see top of deep_stats.py")
    except RuntimeError as e:
        print("\nPROBLEM: %s" % e)
        sys.exit(1)


if __name__ == "__main__":
    clients.banner()
    main()
