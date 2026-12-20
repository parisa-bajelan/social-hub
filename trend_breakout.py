"""
Trend Radar (Social Hub) - finds topics/formats that are suddenly exploding on YouTube Shorts
across MANY channels (e.g. 'stickman'), by comparing every scan with the last 7 days.

Commands:
    python trend_breakout.py scan     # fetch, save snapshot, detect breakouts, alert (~1,000 quota units)
    python trend_breakout.py report   # re-print the latest result (free)
    python trend_breakout.py demo     # fake data, no API key needed

Uses the YouTube key already saved in app_settings.json (13_set_youtube_key.bat).
Settings: trend_breakout_config.json (created on first run). Standard library only.
"""
import json
import math
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
try:
    import yt_quota  # noqa: F401  (logs every YouTube API call - 2 Nov 2026)
except Exception:
    pass

# ---------------------------------------------------------------- filters (2 Nov 2026)
NON_LATIN = re.compile(r"[Ѐ-ӿ֐-ۿݐ-ࣿऀ-෿฀-໿"
                       r"က-႟぀-ヿ㐀-鿿가-힯]")
# common words of romanised Hindi/Urdu, Indonesian, Spanish, Portuguese, Romanian, Turkish... titles
NON_EN_WORDS = set("""
ke ka ki se hai hain kya kaise kyu kyun bana dia diya aur nahi mein yeh woh bhai wala wali
yang dan ini itu tidak dengan untuk dari como para por que una los las del esta este pero
nao uma voce muito isso acest sau pentru bir cok icin bu ile ve
""".split())
AVIATION_WORDS = set("""
plane planes airplane airplanes aeroplane aircraft airliner airliners jet jets jumbo pilot pilots
airport airports airline airlines flight flights runway runways cockpit cabin takeoff landing
landings boeing airbus embraer cessna a320 a321 a330 a350 a380 b737 b747 b777 b787 737 747 757
767 777 787 concorde atc turbulence passenger passengers wing wings engine engines seatbelt
aviation avgeek avgeeks flying fly lavatory galley hangar tarmac gate boarding emirates qatar
lufthansa ryanair delta united spirit
fighter fighters bomber bombers warplane warplanes ww1 ww2 wwii military airforce helicopter chinook propeller spitfire mustang superfortress globemaster c17 c130 f16 f22 f35 a10 sr71 b2 b52 mig sukhoi aviationhistory
""".split())


def is_english(title, audio_lang=""):
    """Drop titles in other scripts/languages. YouTube's relevanceLanguage is only a hint."""
    if audio_lang and not audio_lang.lower().startswith(("en", "zxx", "und")):
        return False
    if NON_LATIN.search(title or ""):
        return False
    if re.search(r"\b(hindi|telugu|tamil|urdu|bangla|bhojpuri|punjabi|marathi|malayalam|kannada)\b",
                 (title or "").lower()):
        return False
    words = re.findall(r"[a-z]+", re.sub(r"#\w+", " ", (title or "").lower()))
    if not words:
        return False
    return sum(w in NON_EN_WORDS for w in words) < 2


def keep_video(cfg, niche, title, audio_lang=""):
    """English-only + per-niche topic rules from trend_breakout_config.json ('niche_rules')."""
    if cfg.get("english_only", True) and not is_english(title, audio_lang):
        return False
    rule = (cfg.get("niche_rules") or {}).get(niche or "")
    if not rule:
        return True
    low = (title or "").lower()
    words = set(re.findall(r"[a-z0-9]+", low)) | set(re.findall(r"[a-z0-9]+", low.replace("-", "")))  # A-10 -> a10
    if any(x in low for x in rule.get("exclude_any", [])):
        return False
    need = set(rule.get("require_any", []))
    return not need or bool(words & need)


HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "trend_breakout_config.json")
APP_SETTINGS = os.path.join(HERE, "app_settings.json")
DEFAULT_CONFIG = {
    "region": "US", "language": "en", "window_hours": 48,
    "core_niches": ["animation", "stickman", "aviation", "psychology facts", "history explained", "science facts"],
    "rotating_niches": ["money facts", "animals", "space", "geography", "true story", "ai tools", "life hacks",
                        "food facts", "travel", "body facts", "ocean", "cars", "football", "mystery",
                        "business story", "funny cartoon", "satisfying", "storytime"],
    "rotating_per_scan": 2, "chart_regions": ["US", "GB"],
    "baseline_days": 7, "min_channels": 4, "breakout_growth": 3.0, "alert_cooldown_days": 3,
    "telegram": {"bot_token": "", "chat_id": ""},
    "output_dir": "trend_radar", "db_file": "trend_breakout.sqlite3",
    "english_only": True,
    "niche_rules": {
        "aviation": {
            "queries": ["aviation facts", "how planes work", "pilot explains", "airplane facts",
                        "airport secrets", "airline news", "why airplanes", "plane passengers"],
            "queries_per_scan": 3,
            "require_any": sorted(AVIATION_WORDS),
            "exclude_any": ["war thunder", "warthunder", "#edit", " edit", "aura", "drone", "dji", " rc ", "rc plane", "roblox", "gta", "minecraft", "ptfs", "flight simulator", "msfs", "dogfight"]}},
}
API = "https://www.googleapis.com/youtube/v3/"

# Words that carry no "trend" meaning in titles
STOPWORDS = set("""
a an the and or but if of to in on at for from by with without about into over under is are was were be been
being am do does did done have has had i you he she it we they me him her us them my your his its our their this
that these those what which who whom why how when where than then so too very just can could should would will
shall may might must not no yes all any some more most less one two three new vs via here there out up down off
again ever never always only also even still like get got make made see watch video videos short shorts youtube
viral trending fyp foryou subscribe part day time thing things people guy girl way really actually wait
""".split())


# ---------------------------------------------------------------- config / db
def load_config():
    """Settings file is created with defaults on first run; the API key comes from app_settings.json."""
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=2)
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = dict(DEFAULT_CONFIG, **json.load(f))
    _merge_clients(cfg)
    if not cfg.get("youtube_api_key") and os.path.exists(APP_SETTINGS):
        try:
            with open(APP_SETTINGS, encoding="utf-8") as f:
                cfg["youtube_api_key"] = json.load(f).get("youtube_api_key", "")
        except Exception:
            pass
    return cfg


def client_niches():
    """{client: niche} from every client's profile (client.json 'niche')."""
    try:
        import clients
        return {c: (clients.info(c).get("niche") or "").strip().lower() for c in clients.names()}
    except Exception:
        return {}


def _merge_clients(cfg):
    """Every client's niche becomes a core radar topic automatically (2 Nov 2026): its trend_topics are the
    searches and its topic_words the topic filter. Rules written by hand in the config always win."""
    try:
        import clients
    except Exception:
        return
    cfg["core_niches"] = list(cfg.get("core_niches") or [])
    cfg["niche_rules"] = dict(cfg.get("niche_rules") or {})
    for c in clients.names():
        try:
            info = clients.info(c)
        except Exception:
            continue
        niche = (info.get("niche") or "").strip().lower()
        if not niche:
            continue
        if niche not in cfg["core_niches"]:
            cfg["core_niches"].append(niche)
        if niche not in cfg["niche_rules"]:
            qs = [q for q in (info.get("trend_topics") or []) if q][:12]
            words = sorted({w.lower() for w in (info.get("topic_words") or []) if w and " " not in w})
            per = 2 if len(clients.names()) <= 3 else 1        # many clients -> 1 search each, quota stays safe
            cfg["niche_rules"][niche] = {"queries": qs or [niche], "queries_per_scan": per,
                                         "require_any": words, "exclude_any": [], "from_client": c}


def db_connect(path):
    con = sqlite3.connect(path)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS videos(
        id TEXT PRIMARY KEY, title TEXT, channel_id TEXT, channel_title TEXT,
        published_at TEXT, niche TEXT, first_seen TEXT);
    CREATE TABLE IF NOT EXISTS snapshots(
        video_id TEXT, ts TEXT, views INTEGER, likes INTEGER, comments INTEGER);
    CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY, subs INTEGER, updated TEXT);
    CREATE TABLE IF NOT EXISTS term_history(scan_ts TEXT, term TEXT, videos INTEGER,
        channels INTEGER, views INTEGER);
    CREATE TABLE IF NOT EXISTS scans(ts TEXT PRIMARY KEY, quota_used INTEGER);
    CREATE TABLE IF NOT EXISTS alerts_sent(term TEXT PRIMARY KEY, ts TEXT);
    CREATE INDEX IF NOT EXISTS ix_snap ON snapshots(video_id, ts);
    CREATE INDEX IF NOT EXISTS ix_term ON term_history(term, scan_ts);
    """)
    return con


# ---------------------------------------------------------------- YouTube API
class YouTube:
    def __init__(self, key):
        self.key = key
        self.quota = 0

    def _get(self, endpoint, params, cost):
        params = dict(params, key=self.key)
        url = API + endpoint + "?" + urllib.parse.urlencode(params)
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                self.quota += cost
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if "quotaExceeded" in body:
                raise RuntimeError("Today's free YouTube quota is used up. Try again tomorrow.")
            raise RuntimeError(f"YouTube API error {e.code}")      # no URL: it contains the key
        except urllib.error.URLError as e:
            raise RuntimeError(f"No internet connection to YouTube: {e.reason}")

    def search_shorts(self, query, hours, region, lang, max_results=50):
        after = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        p = {"part": "snippet", "q": query + " #shorts", "type": "video", "videoDuration": "short",
             "order": "viewCount", "publishedAfter": after, "maxResults": max_results}
        if region:
            p["regionCode"] = region
        if lang:
            p["relevanceLanguage"] = lang
        data = self._get("search", p, 100)
        return [it["id"]["videoId"] for it in data.get("items", []) if it["id"].get("videoId")]

    def most_popular(self, region, category_id=None):
        p = {"part": "snippet,statistics,contentDetails", "chart": "mostPopular",
             "regionCode": region, "maxResults": 50}
        if category_id:
            p["videoCategoryId"] = category_id
        try:
            return self._get("videos", p, 1).get("items", [])
        except Exception:
            return []

    def videos(self, ids):
        out = []
        for i in range(0, len(ids), 50):
            chunk = ids[i:i + 50]
            data = self._get("videos", {"part": "snippet,statistics,contentDetails",
                                        "id": ",".join(chunk)}, 1)
            out.extend(data.get("items", []))
        return out

    def channels(self, ids):
        out = {}
        for i in range(0, len(ids), 50):
            data = self._get("channels", {"part": "statistics", "id": ",".join(ids[i:i + 50])}, 1)
            for it in data.get("items", []):
                st = it.get("statistics", {})
                out[it["id"]] = 0 if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0))
        return out


def iso_duration_seconds(d):
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return 0
    h, mi, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + s


# ---------------------------------------------------------------- scanning
def niches_for_this_scan(cfg, con):
    """[(niche label, search query)]. Core niches every scan, rotating niches a few at a time,
    and niches with their own query list (niche_rules.<niche>.queries) rotate those queries."""
    core = cfg.get("core_niches", [])
    rotating = cfg.get("rotating_niches", [])
    per_scan = cfg.get("rotating_per_scan", 4)
    n_scans = con.execute("SELECT COUNT(*) FROM scans").fetchone()[0]
    if rotating:
        start = (n_scans * per_scan) % len(rotating)
        picked = [rotating[(start + i) % len(rotating)] for i in range(min(per_scan, len(rotating)))]
    else:
        picked = []
    out = []
    rules = cfg.get("niche_rules") or {}
    for n in core + picked:
        qs = (rules.get(n) or {}).get("queries") or []
        if not qs:
            out.append((n, n))
            continue
        k = max(1, min(rules[n].get("queries_per_scan", 2), len(qs)))
        start = (n_scans * k) % len(qs)
        out.extend((n, qs[(start + i) % len(qs)]) for i in range(k))
    return out


def scan(cfg, con, yt):
    now = datetime.now(timezone.utc)
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    hours = cfg.get("window_hours", 48)
    region, lang = cfg.get("region", "US"), cfg.get("language", "en")

    found = {}  # video_id -> niche label
    plan = niches_for_this_scan(cfg, con)
    # client topics first, then the fixed topics, then the rotating ones (they are cut first)
    mine = set(client_niches().values())
    core = set(cfg.get("core_niches", []))
    plan.sort(key=lambda p: 0 if p[0] in mine else (1 if p[0] in core else 2))
    try:                                                   # daily search budget (2 Nov 2026)
        import yt_quota
        left = yt_quota.searches_left(reserve=cfg.get("search_reserve", 30))
    except Exception:
        left = len(plan)
    if left < len(plan):
        print(f"  search budget: {max(left, 0)} searches left today (keeping {cfg.get('search_reserve', 30)} "
              f"for your own idea searches) - scanning {max(left, 0)} of {len(plan)} topics")
        plan = plan[:max(left, 0)]
    for niche, query in plan:
        try:
            for vid in yt.search_shorts(query, hours, region, lang):
                found.setdefault(vid, niche)
            print(f"  searched: {query}  [{niche}]")
        except Exception as e:
            print(f"  ! search failed for '{query}': {e}")

    items = yt.videos(list(found)) if found else []
    # cheap broad discovery (1 unit each): trending charts in several regions
    for reg in cfg.get("chart_regions", []):
        for it in yt.most_popular(reg):
            if iso_duration_seconds(it.get("contentDetails", {}).get("duration")) <= 180:
                found.setdefault(it["id"], "chart:" + reg)
                items.append(it)

    before = len(items)
    items = [it for it in items if keep_video(cfg, found.get(it["id"], ""), it["snippet"].get("title", ""),
                                              it["snippet"].get("defaultAudioLanguage", ""))]
    print(f"  kept {len(items)} of {before} (English only + topic rules)")
    save_items(con, items, found, ts)
    ch_ids = list({it["snippet"]["channelId"] for it in items})
    known = {r[0] for r in con.execute(
        "SELECT id FROM channels WHERE updated > ?", ((now - timedelta(days=7)).isoformat(),))}
    need = [c for c in ch_ids if c not in known]
    for cid, subs in yt.channels(need).items():
        con.execute("INSERT OR REPLACE INTO channels VALUES(?,?,?)", (cid, subs, now.isoformat()))
    con.execute("INSERT OR REPLACE INTO scans VALUES(?,?)", (ts, yt.quota))
    con.commit()
    print(f"Scan done: {len(set(it['id'] for it in items))} videos, quota used ~{yt.quota} units")
    return ts


def save_items(con, items, niche_map, ts):
    seen = set()
    for it in items:
        if it["id"] in seen:
            continue
        seen.add(it["id"])
        sn, st = it["snippet"], it.get("statistics", {})
        con.execute("INSERT OR IGNORE INTO videos VALUES(?,?,?,?,?,?,?)",
                    (it["id"], sn["title"], sn["channelId"], sn.get("channelTitle", ""),
                     sn["publishedAt"], niche_map.get(it["id"], ""), ts))
        con.execute("INSERT INTO snapshots VALUES(?,?,?,?,?)",
                    (it["id"], ts, int(st.get("viewCount", 0)), int(st.get("likeCount", 0)),
                     int(st.get("commentCount", 0))))


# ---------------------------------------------------------------- analysis
def tokenize(title):
    title = title.lower()
    title = re.sub(r"#\w+", " ", title)          # drop hashtags like #shorts
    words = [w for w in re.findall(r"[a-z][a-z0-9']+", title) if w not in STOPWORDS and len(w) > 2]
    terms = set(words)
    terms |= {f"{a} {b}" for a, b in zip(words, words[1:])}
    return terms


def hours_since(iso, now):
    t = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return max((now - t).total_seconds() / 3600, 1.0)


def analyze(cfg, con, scan_ts, now=None):
    now = now or datetime.strptime(scan_ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    rows = con.execute("""
        SELECT v.id, v.title, v.channel_id, v.channel_title, v.published_at, v.niche,
               s.views, s.likes, s.comments, COALESCE(c.subs, 0)
        FROM snapshots s JOIN videos v ON v.id = s.video_id
        LEFT JOIN channels c ON c.id = v.channel_id
        WHERE s.ts = ?""", (scan_ts,)).fetchall()

    videos = []
    for vid, title, cid, ctitle, pub, niche, views, likes, comments, subs in rows:
        if not keep_video(cfg, niche, title):
            continue
        age = hours_since(pub, now)
        vph = views / age
        prev = con.execute("SELECT ts, views FROM snapshots WHERE video_id=? AND ts<? ORDER BY ts DESC LIMIT 1",
                           (vid, scan_ts)).fetchone()
        accel = None
        if prev:
            dt = max((now - datetime.strptime(prev[0], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc)).total_seconds() / 3600, 0.5)
            accel = (views - prev[1]) / dt                     # views/hour since last scan
        outlier = views / max(subs, 1000)
        engagement = (likes + 3 * comments) / max(views, 1)
        heat = math.log10(vph + 1) * 2 + math.log10(outlier + 1) * 1.5 + min(engagement * 20, 2)
        if accel is not None and vph > 0:
            heat += min(accel / vph, 3)                        # still speeding up?
        videos.append(dict(id=vid, title=title, channel=ctitle, channel_id=cid, niche=niche,
                           views=views, subs=subs, age_h=round(age, 1), vph=round(vph),
                           accel=None if accel is None else round(accel), outlier=round(outlier, 1),
                           heat=round(heat, 2), url=f"https://youtube.com/shorts/{vid}"))
    videos.sort(key=lambda v: v["heat"], reverse=True)

    # ---- term breakout detection on the hot half of videos
    hot = videos[: max(len(videos) // 2, 1)]
    terms = defaultdict(lambda: {"videos": 0, "channels": set(), "views": 0, "examples": [], "ids": set()})
    for v in hot:
        for t in tokenize(v["title"]):
            d = terms[t]
            d["videos"] += 1
            d["channels"].add(v["channel_id"])
            d["views"] += v["views"]
            d["ids"].add(v["id"])
            if len(d["examples"]) < 3:
                d["examples"].append(v)

    for t, d in terms.items():
        con.execute("INSERT INTO term_history VALUES(?,?,?,?,?)",
                    (scan_ts, t, d["videos"], len(d["channels"]), d["views"]))
    con.commit()

    lookback = (now - timedelta(days=cfg.get("baseline_days", 7))).strftime("%Y-%m-%dT%H:%M:%SZ")
    n_prev_scans = con.execute("SELECT COUNT(DISTINCT scan_ts) FROM term_history WHERE scan_ts<? AND scan_ts>=?",
                               (scan_ts, lookback)).fetchone()[0]
    min_ch = cfg.get("min_channels", 4)
    trends = []
    for t, d in terms.items():
        nch = len(d["channels"])
        if nch < min_ch:
            continue
        prev = con.execute("SELECT COALESCE(SUM(channels),0) FROM term_history WHERE term=? AND scan_ts<? AND scan_ts>=?",
                           (t, scan_ts, lookback)).fetchone()[0]
        baseline = prev / n_prev_scans if n_prev_scans else 0
        growth = (nch + 1) / (baseline + 1)
        score = growth * math.log10(d["views"] + 10) * math.sqrt(nch)
        trends.append(dict(term=t, channels=nch, videos=d["videos"], views=d["views"],
                           baseline=round(baseline, 1), growth=round(growth, 1), score=round(score, 1),
                           is_new=n_prev_scans > 0 and baseline < 1, _ids=d["ids"], related=[],
                           examples=[{"title": e["title"], "url": e["url"], "views": e["views"]}
                                     for e in d["examples"]]))
    trends.sort(key=lambda x: x["score"], reverse=True)
    trends = dedupe_terms(trends)

    breakout_growth = cfg.get("breakout_growth", 3.0)
    for tr in trends:
        tr["breakout"] = n_prev_scans > 0 and tr["growth"] >= breakout_growth

    result = dict(scan_ts=scan_ts, baseline_scans=n_prev_scans,
                  breakouts=[t for t in trends if t["breakout"]][:15],
                  top_terms=trends[:30], hot_videos=videos[:40],
                  small_channel_hits=[v for v in videos if v["subs"] and v["subs"] < 20000
                                      and v["views"] > 200000][:20])
    return result


def dedupe_terms(trends):
    """Merge terms that come from (mostly) the same videos, e.g. 'stickman',
    'stickman explains', 'procrastinate' -> one trend with related keywords."""
    out = []
    for t in trends:
        home = None
        for k in out:
            inter = len(t["_ids"] & k["_ids"])
            if inter / max(len(t["_ids"]), 1) >= 0.6:
                home = k
                break
        if home is None:
            out.append(t)
        elif len(home["related"]) < 6:
            home["related"].append(t["term"])
    for t in out:
        t.pop("_ids", None)
    return out


# ---------------------------------------------------------------- output / alerts
def write_outputs(result, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "trends_latest.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, "trends_latest.html"), "w", encoding="utf-8") as f:
        f.write(render_html(result))


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def render_html(r):
    def trend_row(t):
        ex = "".join(f'<li><a href="{e["url"]}" target="_blank">{esc(e["title"])}</a> '
                     f'<span>{e["views"]:,} views</span></li>' for e in t["examples"])
        badge = '<b class="new">NEW</b>' if t["is_new"] else ""
        return (f'<div class="card"><h3>🔥 {esc(t["term"])} {badge}</h3>'
                f'<p>{("also: " + esc(", ".join(t["related"])) + "<br>") if t["related"] else ""}x{t["growth"]} vs last week · {t["channels"]} channels · {t["views"]:,} views</p>'
                f'<ul>{ex}</ul></div>')

    def vid_row(v):
        acc = f' · now {v["accel"]:,}/h' if v["accel"] is not None else ""
        return (f'<tr><td><a href="{v["url"]}" target="_blank">{esc(v["title"])}</a><br>'
                f'<small>{esc(v["channel"])} · {esc(v["niche"])}</small></td>'
                f'<td>{v["views"]:,}</td><td>{v["vph"]:,}/h{acc}</td><td>x{v["outlier"]}</td>'
                f'<td>{v["age_h"]}h</td></tr>')

    breakouts = "".join(trend_row(t) for t in r["breakouts"]) or \
        "<p>No breakouts yet. Radar needs a few scans to learn what's normal.</p>"
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Social Hub · Trend Radar</title>
<style>
:root{{--bg:#0f1115;--fg:#e8e8ea;--mut:#9aa0aa;--card:#181b22;--acc:#ff6b3d}}
body{{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif;margin:0;padding:16px;max-width:1000px;margin:auto}}
a{{color:#7fb3ff}} .card{{background:var(--card);border-radius:10px;padding:12px 16px;margin:10px 0;border-left:4px solid var(--acc)}}
h3{{margin:0 0 4px}} p,small,span{{color:var(--mut)}} .new{{background:var(--acc);color:#000;padding:1px 6px;border-radius:4px;font-size:12px}}
table{{width:100%;border-collapse:collapse}} td,th{{padding:6px;border-bottom:1px solid #262a33;text-align:left;vertical-align:top}}
.wrap{{overflow-x:auto}}
</style></head><body>
<h1>📡 Trend Radar</h1><p>Scan: {r["scan_ts"]} · compared with {r["baseline_scans"]} earlier scans</p>
<h2>Breakouts</h2>{breakouts}
<h2>Hottest Shorts right now</h2><div class="wrap"><table>
<tr><th>Video</th><th>Views</th><th>Speed</th><th>Outlier</th><th>Age</th></tr>
{"".join(vid_row(v) for v in r["hot_videos"][:25])}</table></div>
<h2>Small channels with huge views</h2><div class="wrap"><table>
<tr><th>Video</th><th>Views</th><th>Speed</th><th>Outlier</th><th>Age</th></tr>
{"".join(vid_row(v) for v in r["small_channel_hits"])}</table></div>
</body></html>"""


def send_telegram(cfg, con, result):
    tg = cfg.get("telegram", {})
    token, chat = tg.get("bot_token"), tg.get("chat_id")
    if not token or not chat:
        return
    cooldown = datetime.now(timezone.utc) - timedelta(days=cfg.get("alert_cooldown_days", 3))
    fresh = []
    for t in result["breakouts"]:
        row = con.execute("SELECT ts FROM alerts_sent WHERE term=?", (t["term"],)).fetchone()
        if row and row[0] > cooldown.isoformat():
            continue
        fresh.append(t)
    if not fresh:
        return
    lines = ["📡 Trend Radar — new breakouts"]
    for t in fresh[:5]:
        ex = t["examples"][0]
        lines.append(f"\n🔥 {t['term']}  (x{t['growth']}, {t['channels']} channels)\nalso: {', '.join(t['related'][:4])}\n{ex['title']}\n{ex['url']}")
    body = urllib.parse.urlencode({"chat_id": chat, "text": "\n".join(lines),
                                   "disable_web_page_preview": "true"}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", body, timeout=20)
        now = datetime.now(timezone.utc).isoformat()
        for t in fresh[:5]:
            con.execute("INSERT OR REPLACE INTO alerts_sent VALUES(?,?)", (t["term"], now))
        con.commit()
        print(f"Telegram alert sent ({len(fresh[:5])} trends)")
    except Exception as e:
        print(f"! Telegram failed: {e}")


def print_summary(result):
    print(f"\n=== Trend Radar  {result['scan_ts']}  (baseline: {result['baseline_scans']} scans) ===")
    if not result["breakouts"]:
        print("No breakouts yet (radar needs a few scans to learn what's normal).")
    for t in result["breakouts"][:10]:
        tag = " NEW" if t["is_new"] else ""
        print(f"🔥 {t['term']:<28} x{t['growth']:<5} {t['channels']} channels  {t['views']:,} views{tag}")
        if t["related"]:
            print(f"     also: {', '.join(t['related'])}")
    print("\nTop hot Shorts:")
    for v in result["hot_videos"][:8]:
        print(f"  {v['vph']:>9,}/h  x{v['outlier']:<6} {v['title'][:70]}")


# ---------------------------------------------------------------- public helper for Social Hub
def get_hot_trends(out_dir=None):
    """Social Hub can call this to show the 'Hot Trends' tab without spending API quota."""
    out_dir = out_dir or os.path.join(HERE, DEFAULT_CONFIG["output_dir"])
    p = os.path.join(out_dir, "trends_latest.json")
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- main
def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "scan"
    if cmd == "demo":
        import trend_breakout_demo
        trend_breakout_demo.run()
        return
    cfg = load_config()
    out_dir = os.path.join(HERE, cfg.get("output_dir", "output"))
    con = db_connect(os.path.join(HERE, cfg.get("db_file", "radar.db")))
    if cmd == "report":
        r = get_hot_trends(out_dir)
        print_summary(r) if r else print("No scan yet. Run: python trend_breakout.py scan")
        return
    if cmd == "scan":
        key = cfg.get("youtube_api_key", "")
        if not key:
            sys.exit("No YouTube key found. Run 13_set_youtube_key.bat first.")
        yt = YouTube(key)
        ts = scan(cfg, con, yt)
        result = analyze(cfg, con, ts)
        write_outputs(result, out_dir)
        send_telegram(cfg, con, result)
        print_summary(result)
        print(f"\nReport: {os.path.join(out_dir, 'trends_latest.html')}")
        return
    print(__doc__)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    main()
