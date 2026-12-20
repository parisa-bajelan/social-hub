# -*- coding: utf-8 -*-
"""
AviationDaily Trend Finder (YouTube)
------------------------------------
Finds the videos in a niche that got the most views in the last N days,
and how much they beat their own channel's average ("outlier" score) -
the same idea vidIQ uses, but free, with the official YouTube Data API v3.

Standard library only (Python 3.12). Lives in the AVIATIONDAILY_POSTER folder.

Usage:
  python trend_finder.py --set-key YOUR_API_KEY
  python trend_finder.py                      (aviation, last 7 days, Shorts)
  python trend_finder.py --topic "airplane facts, pilot life" --days 14
  python trend_finder.py --long               (long videos instead of Shorts)

Output (folder "trends"):
  trends_YYYY-MM-DD_HHMM.html  -> visual report (opens automatically)
  trends_YYYY-MM-DD_HHMM.csv   -> for Excel
  latest_trends.json           -> for Claude to read and turn into ideas

Quota: each topic search costs 100 of the 10,000 free daily units,
so ~90 topic searches per day are free.
"""

import argparse
import csv
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients
try:
    import yt_quota  # noqa: F401  (logs every YouTube API call - 2 Nov 2026)
except Exception:
    pass
CONFIG_PATH = clients.SETTINGS  # app_settings.json, shared by all clients
API = "https://www.googleapis.com/youtube/v3/"

AVIATION_TOPICS = [
    "aviation facts",
    "why airplanes",
    "airplane secrets",
    "how planes work",
    "pilot explains",
    "airport runway",
    "boeing airbus",
]
DEFAULT_TOPICS = AVIATION_TOPICS
LAST_TOPICS = []   # the topics the last find_trends really searched (smart mode adds its own)


def _set_paths(base, info=None):
    """Trend reports and default topics follow the active client (topics from its client.json)."""
    global OUT_DIR, DEFAULT_TOPICS
    OUT_DIR = os.path.join(base, "trends")
    DEFAULT_TOPICS = list((info or {}).get("trend_topics") or AVIATION_TOPICS)


clients.register(sys.modules[__name__])


# ---------------------------------------------------------------- config
def load_config():
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return {}
    return {}


def save_key(key):
    """Saves youtube_api_key in app_settings.json (shared by all clients)."""
    key = key.strip().strip('"')
    if not key:
        raise SystemExit("No key given.")
    cfg = load_config()
    cfg["youtube_api_key"] = key
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    print("YouTube API key saved in app_settings.json")


# ---------------------------------------------------------------- API
def api_get(endpoint, params):
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "AviationDailyTrendFinder/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        reason, message = "", body[:300]
        try:
            err = json.loads(body)["error"]
            message = err.get("message", message)
            reason = (err.get("errors") or [{}])[0].get("reason", "")
        except Exception:
            pass
        if reason == "quotaExceeded":
            raise RuntimeError("Today's free YouTube quota is used up. Try again tomorrow.")
        if reason in ("keyInvalid", "badRequest") and "key" in message.lower():
            raise RuntimeError("The API key is not valid. Run 13_set_youtube_key.bat again.")
        if "has not been used" in message or "disabled" in message:
            raise RuntimeError("YouTube Data API v3 is not enabled for this key's project. "
                               "Enable it in Google Cloud > APIs & Services > Library.")
        raise RuntimeError(f"YouTube API error {e.code}: {message}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"No internet connection to YouTube: {e.reason}")


def parse_duration(iso):
    """'PT1M5S' -> 65 seconds."""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


NON_LATIN = re.compile(r"[֐-ࣿऀ-෿฀-࿿က-႟"
                       r"Ѐ-ӿ぀-ヿ一-鿿가-힯]")


# Hindi/Urdu written in Latin letters ("Hinglish") - 2+ of these words = not an English title
HINGLISH = re.compile(r"\b(hai|hain|kyun|kyu|kyon|nahi|nahin|nhi|kya|kaise|kaisa|aur|bhi|karo|karte|wala|"
                      r"wali|kaun|dekho|sach|yeh|ye|kab|kahan|kaha|mera|tera|apna|bahar|aasaan|asaan|"
                      r"mt|se|ko|ki|ka|hota|hoti|jaata|jata|par)\b", re.I)


def matches_language(snippet, language):
    """Keeps a video only if its real language fits.
    YouTube's language tag is often missing or wrong, so the title itself is checked too:
    for English, no non-Latin script, no Hinglish, and a description mostly in Latin letters."""
    title = snippet.get("title", "")
    tag = (snippet.get("defaultAudioLanguage") or snippet.get("defaultLanguage") or "").lower().split("-")[0]
    if language == "en":
        if NON_LATIN.search(title):
            return False
        if len(HINGLISH.findall(title)) >= 2:
            return False
        if len(NON_LATIN.findall((snippet.get("description") or "")[:400])) >= 10:
            return False
        return tag in ("", "en")
    if tag:
        return tag == language
    return True


def chunks(items, n=50):
    for i in range(0, len(items), n):
        yield items[i:i + n]


# ---------------------------------------------------------------- channel baseline
BASELINE_UPLOADS = 30      # recent uploads used for the "typical video" of a channel
BASELINE_MIN_AGE_D = 3     # uploads younger than this are skipped (their views are still growing)
BASELINE_CACHE_H = 24
FEW_UPLOADS = 10           # fewer measured uploads than this = "new channel": score is capped
NEW_CHANNEL_CAP = 20.0     # max x shown for a new channel (its median is too unreliable)


def _median(nums):
    nums = sorted(nums)
    if not nums:
        return 0
    m = len(nums) // 2
    return nums[m] if len(nums) % 2 else (nums[m - 1] + nums[m]) / 2


def channel_baselines(channels, key, shorts=True):
    """For each channel: views of its last ~30 uploads (2+ units per channel, cached 24 h).
    Returns {channel_id: [[video_id, views, seconds], ...]} - newest first, only uploads older
    than 3 days. Missing channels (no uploads playlist / API problem) are simply left out."""
    cache_path = os.path.join(OUT_DIR, ".channel_baseline_cache.json")
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            cache = json.load(f)
    except Exception:
        cache = {}
    now = datetime.now(timezone.utc)
    fresh = now.timestamp() - BASELINE_CACHE_H * 3600
    out, todo = {}, []
    for cid in channels:
        hit = cache.get(cid)
        if hit and hit.get("t", 0) > fresh:
            out[cid] = hit["videos"]
        else:
            todo.append(cid)

    # 1) last uploads of each channel (playlistItems, 1 unit each)
    recent = {}  # channel -> [video ids]
    cutoff = now - timedelta(days=BASELINE_MIN_AGE_D)
    for cid in todo:
        pl = (channels[cid].get("contentDetails", {}).get("relatedPlaylists", {}) or {}).get("uploads")
        if not pl:
            continue
        try:
            data = api_get("playlistItems", {"part": "contentDetails", "playlistId": pl,
                                             "maxResults": 50, "key": key})
        except RuntimeError as e:
            if "quota" in str(e).lower():
                raise
            continue
        ids = []
        for it in data.get("items", []):
            cd = it.get("contentDetails", {})
            pub = cd.get("videoPublishedAt")
            try:
                if pub and datetime.fromisoformat(pub.replace("Z", "+00:00")) > cutoff:
                    continue
            except ValueError:
                pass
            if cd.get("videoId"):
                ids.append(cd["videoId"])
        recent[cid] = ids[:50]

    # 2) their views + length (1 unit per 50 videos)
    all_ids = [v for ids in recent.values() for v in ids]
    stats = {}
    for group in chunks(all_ids):
        try:
            data = api_get("videos", {"part": "statistics,contentDetails", "id": ",".join(group), "key": key})
        except RuntimeError as e:
            if "quota" in str(e).lower():
                raise
            continue
        for v in data.get("items", []):
            stats[v["id"]] = (int(v.get("statistics", {}).get("viewCount", 0)),
                              parse_duration(v.get("contentDetails", {}).get("duration")))
    for cid, ids in recent.items():
        vids = [[i, stats[i][0], stats[i][1]] for i in ids if i in stats]
        out[cid] = vids
        cache[cid] = {"t": now.timestamp(), "videos": vids}

    try:
        os.makedirs(OUT_DIR, exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(cache, f)
    except OSError:
        pass  # OneDrive can lock the file; the cache is only a speed-up
    return out


def typical_views(baseline, video_id, shorts=True):
    """Median views of the channel's recent uploads of the same kind (Shorts <= 3 min or long),
    without the video itself. Falls back to all recent uploads when fewer than 5 match."""
    rows = [r for r in (baseline or []) if r[0] != video_id]
    same = [r[1] for r in rows if (0 < r[2] <= 180) == shorts]
    use = same if len(same) >= 5 else [r[1] for r in rows]
    use = use[:BASELINE_UPLOADS]
    if len(use) < 3:
        return None, 0
    return _median(use), len(use)


# ---------------------------------------------------------------- core
def find_trends(topics=None, days=7, shorts=True, region=None, language=None,
                min_views=10000, top=40, per_topic=100, smart=False):
    """
    Returns a list of dicts sorted by outlier score:
    views / the channel's TYPICAL recent video (median of its last ~30 uploads of the same kind).
    If that can't be measured, the channel's lifetime average is used (baseline "lifetime avg").
    per_topic: videos searched per topic (100 = 2 pages = 200 quota units per topic).
    smart=True (trend_brain.py): more topics written from our own best videos, noise filter,
    Gemini fit score for OUR formula + a hook idea per video, 30-day bank and competitor outliers;
    the list is then sorted by smart_score instead of x.
    """
    key = load_config().get("youtube_api_key")
    if not key:
        raise RuntimeError("No YouTube API key yet. Run 13_set_youtube_key.bat first.")

    topics = [t.strip() for t in (topics or DEFAULT_TOPICS) if t.strip()]
    if smart:
        import trend_brain
        topics = trend_brain.smart_topics(topics)
        per_topic = min(per_topic, 50)      # more topics, one page each (100 units per topic)
        print("  smart topics: " + ", ".join(topics))
    global LAST_TOPICS
    LAST_TOPICS = list(topics)
    after = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # 1) search each topic, most viewed first (100 units per page of 50)
    found = {}  # video id -> topic
    for t in topics:
        got, page = 0, None
        while got < per_topic:
            params = {
                "part": "id", "q": t, "type": "video", "order": "viewCount",
                "publishedAfter": after, "maxResults": min(50, per_topic - got), "key": key,
                "videoDuration": "short" if shorts else "medium",
            }
            if page:
                params["pageToken"] = page
            if region:
                params["regionCode"] = region
            if language:
                params["relevanceLanguage"] = language
            data = api_get("search", params)
            items = data.get("items", [])
            for item in items:
                vid = item.get("id", {}).get("videoId")
                if vid and vid not in found:
                    found[vid] = t
            got += len(items)
            page = data.get("nextPageToken")
            if not page or not items:
                break
        print(f"  searched '{t}': {got} videos")

    if not found:
        return []

    # 2) video details (1 unit per 50)
    videos = []
    for group in chunks(list(found)):
        data = api_get("videos", {"part": "snippet,statistics,contentDetails",
                                  "id": ",".join(group), "key": key})
        videos.extend(data.get("items", []))

    # 3) channel stats for the "outlier" comparison (1 unit per 50)
    channel_ids = list({v["snippet"]["channelId"] for v in videos})
    channels = {}
    for group in chunks(channel_ids):
        data = api_get("channels", {"part": "statistics,snippet,contentDetails",
                                    "id": ",".join(group), "key": key})
        for c in data.get("items", []):
            channels[c["id"]] = c

    now = datetime.now(timezone.utc)
    candidates = []
    for v in videos:
        sn, st = v["snippet"], v.get("statistics", {})
        if language and not matches_language(sn, language):
            continue
        secs = parse_duration(v.get("contentDetails", {}).get("duration"))
        if shorts and (secs == 0 or secs > 180):
            continue
        if int(st.get("viewCount", 0)) < min_views:
            continue
        candidates.append(v)
    videos = candidates
    base_ch = {v["snippet"]["channelId"] for v in videos}
    baselines = channel_baselines({c: channels[c] for c in base_ch if c in channels}, key, shorts)

    results = []
    for v in videos:
        sn, st = v["snippet"], v.get("statistics", {})
        if language and not matches_language(sn, language):
            continue
        secs = parse_duration(v.get("contentDetails", {}).get("duration"))
        if shorts and (secs == 0 or secs > 180):      # Shorts are up to 3 minutes
            continue
        views = int(st.get("viewCount", 0))
        if views < min_views:
            continue
        ch = channels.get(sn["channelId"], {})
        cst = ch.get("statistics", {})
        ch_views = int(cst.get("viewCount", 0))
        ch_count = int(cst.get("videoCount", 0)) or 1
        ch_avg = ch_views / ch_count if ch_views else 0
        typical, n_used = typical_views(baselines.get(sn["channelId"]), v["id"], shorts)
        if typical:
            base_views, base_label = typical, f"median of last {n_used} uploads"
        else:
            base_views, base_label = ch_avg, "lifetime avg"
        raw_x = round(views / base_views, 1) if base_views else None
        # new/tiny channels: too few uploads to know their "normal" -> cap the score and label it
        new_channel = (not typical) or n_used < FEW_UPLOADS
        shown_x = min(raw_x, NEW_CHANNEL_CAP) if (raw_x is not None and new_channel) else raw_x
        subs = None if cst.get("hiddenSubscriberCount") else int(cst.get("subscriberCount", 0))
        published = datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00"))
        age_days = max((now - published).total_seconds() / 86400, 0.04)
        likes = int(st.get("likeCount", 0))
        comments = int(st.get("commentCount", 0))
        thumbs = sn.get("thumbnails", {})
        thumb = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
        results.append({
            "video_id": v["id"],
            "title": sn.get("title", ""),
            "channel": sn.get("channelTitle", ""),
            "channel_id": sn["channelId"],
            "topic": found.get(v["id"], ""),
            "url": (f"https://www.youtube.com/shorts/{v['id']}" if shorts
                    else f"https://www.youtube.com/watch?v={v['id']}"),
            "thumbnail": thumb,
            "published": published.strftime("%Y-%m-%d"),
            "age_days": round(age_days, 1),
            "duration_sec": secs,
            "views": views,
            "views_per_day": round(views / age_days),
            "likes": likes,
            "comments": comments,
            "engagement_pct": round((likes + comments) / views * 100, 2) if views else 0,
            "channel_subscribers": subs,
            "channel_avg_views": round(ch_avg),
            "channel_typical_views": round(base_views) if base_views else None,
            "baseline": base_label,
            "outlier_x": shown_x,
            "outlier_raw": raw_x,
            "new_channel": new_channel,
            "tags": sn.get("tags", [])[:15],
            "description": (sn.get("description") or "")[:300],
        })

    results.sort(key=lambda r: (r["outlier_x"] or 0), reverse=True)
    if smart:
        import trend_brain
        return trend_brain.enrich(results, top=top)
    return results[:top]


# ---------------------------------------------------------------- reports
def fmt(n):
    if n is None:
        return "-"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def save_reports(results, topics, days, shorts):
    os.makedirs(OUT_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    base = os.path.join(OUT_DIR, f"trends_{stamp}")
    meta = {"created": datetime.now().isoformat(timespec="minutes"), "topics": topics,
            "smart": any("smart_score" in r for r in results),
            "days": days, "type": "shorts" if shorts else "long", "count": len(results)}

    with open(os.path.join(OUT_DIR, "latest_trends.json"), "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "videos": results}, f, ensure_ascii=False, indent=2)

    cols = ["smart_score", "boost", "signals", "fit", "angle", "fit_why", "repeat", "source", "outlier_x", "views", "views_per_day", "engagement_pct", "title", "channel",
            "channel_subscribers", "channel_typical_views", "baseline", "new_channel", "outlier_raw", "channel_avg_views", "published", "duration_sec", "topic", "url"]
    with open(base + ".csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(results)

    cards = []
    for i, r in enumerate(results, 1):
        cards.append(f"""
<a class="card" href="{html.escape(r['url'])}" target="_blank"
   data-outlier="{r['outlier_x'] or 0}" data-views="{r['views']}" data-vpd="{r['views_per_day']}" data-smart="{r.get('smart_score', 0)}">
  <img src="{html.escape(r['thumbnail'])}" loading="lazy" alt="">
  <div class="body">
    <div class="rank">#{i} · {html.escape(r['topic'])}</div>
    <div class="title">{html.escape(r['title'])}</div>
    <div class="channel">{html.escape(r['channel'])} · {fmt(r['channel_subscribers'])} subs</div>
    <div class="stats">
      <span class="x">{r['outlier_x'] if r['outlier_x'] is not None else '-'}×{' <small>new channel</small>' if r.get('new_channel') else ''}</span>
      <span>👁 {fmt(r['views'])}</span>
      <span>⚡ {fmt(r['views_per_day'])}/day</span>
      <span>❤ {r['engagement_pct']}%</span>
      <span>{r['duration_sec']}s · {r['published']}</span>
    </div>{('<div class="fit">Score ' + str(r.get('smart_score')) + ' · fit ' + str(r.get('fit')) + '/10' + (' · already made' if r.get('repeat') else '') + (' · ' + r['source'] if r.get('source') in ('bank', 'competitor', 'live') else '') + (('<br>🔥 ' + html.escape(' · '.join(r['signals']))) if r.get('signals') else '') + '<br><b>' + html.escape(r.get('angle') or '') + '</b></div>') if 'fit' in r else ''}
  </div>
</a>""")

    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Trend Finder {stamp}</title>
<style>
:root{{--bg:#f6f7f9;--card:#fff;--ink:#16181d;--muted:#667085;--acc:#0b63ce;--hot:#d92d20}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0f1115;--card:#181b21;--ink:#eef0f3;--muted:#98a2b3;--acc:#5ea3ff;--hot:#ff6b5e}}}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:Segoe UI,system-ui,sans-serif}}
header{{padding:20px 16px 8px;max-width:1100px;margin:auto}}
h1{{margin:0 0 4px;font-size:22px}} .sub{{color:var(--muted);font-size:14px}}
.bar{{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}}
button{{border:1px solid var(--muted);background:var(--card);color:var(--ink);padding:6px 12px;border-radius:999px;cursor:pointer}}
button.on{{background:var(--acc);color:#fff;border-color:var(--acc)}}
.grid{{max-width:1100px;margin:auto;padding:8px 16px 40px;display:grid;gap:14px;grid-template-columns:repeat(auto-fill,minmax(250px,1fr))}}
.card{{background:var(--card);border-radius:14px;overflow:hidden;text-decoration:none;color:inherit;box-shadow:0 1px 3px #0002}}
.card img{{width:100%;aspect-ratio:16/9;object-fit:cover;display:block;background:#0003}}
.body{{padding:10px 12px 12px}} .rank{{font-size:12px;color:var(--muted)}}
.title{{font-weight:600;margin:4px 0;line-height:1.3}} .channel{{font-size:13px;color:var(--muted)}}
.stats{{display:flex;flex-wrap:wrap;gap:8px;font-size:13px;margin-top:8px}}
.x{{color:var(--hot);font-weight:700}}
.fit{{margin-top:8px;font-size:13px;color:var(--muted)}} .fit b{{color:var(--ink)}}
</style></head><body>
<header>
  <h1>Trend Finder — {'Shorts' if shorts else 'Long videos'}, last {days} days</h1>
  <div class="sub">Topics: {html.escape(', '.join(topics))} · {len(results)} videos ·
  <b>×</b> = how many times more views than the channel's typical recent video (median of its last ~30 uploads)</div>
  <div class="bar">
    <button class="on" data-k="smart">Best for us (smart)</button>
    <button data-k="outlier">Biggest jump (×)</button>
    <button data-k="views">Most views</button>
    <button data-k="vpd">Fastest (views/day)</button>
  </div>
</header>
<div class="grid" id="g">{''.join(cards)}</div>
<script>
document.querySelectorAll('button').forEach(b=>b.onclick=()=>{{
  document.querySelectorAll('button').forEach(x=>x.classList.remove('on'));b.classList.add('on');
  const g=document.getElementById('g'),k=b.dataset.k;
  [...g.children].sort((a,c)=>c.dataset[k]-a.dataset[k]).forEach(el=>g.appendChild(el));
}});
</script></body></html>"""
    with open(base + ".html", "w", encoding="utf-8") as f:
        f.write(page)
    return base + ".html", base + ".csv"


# ---------------------------------------------------------------- main
def main():
    p = argparse.ArgumentParser(description="Find trending videos in a niche on YouTube.")
    p.add_argument("--set-key", help="save your YouTube API key")
    p.add_argument("--topic", help="comma-separated topics, e.g. \"airplane facts, pilot life\"")
    p.add_argument("--days", type=int, default=7, help="look back this many days (default 7)")
    p.add_argument("--long", action="store_true", help="long videos instead of Shorts")
    p.add_argument("--region", help="country code, e.g. US, GB, OM")
    p.add_argument("--lang", default="en",
                   help="video language, e.g. en, ar, fa (default en; 'any' = all languages)")
    p.add_argument("--min-views", type=int, default=10000)
    p.add_argument("--top", type=int, default=40)
    p.add_argument("--no-open", action="store_true", help="don't open the report")
    p.add_argument("--plain", action="store_true", help="old plain search (no smart filter/fit score)")
    a = p.parse_args()
    clients.banner()

    if a.set_key:
        save_key(a.set_key)
        return

    topics = [t for t in (a.topic or "").split(",") if t.strip()] or DEFAULT_TOPICS
    shorts = not a.long
    print(f"Searching YouTube ({'Shorts' if shorts else 'long videos'}, last {a.days} days, "
          f"language: {a.lang})...")
    try:
        lang = None if a.lang.lower() == "any" else a.lang.lower()
        results = find_trends(topics, a.days, shorts, a.region, lang, a.min_views, a.top, smart=not a.plain)
    except RuntimeError as e:
        print("\nERROR:", e)
        sys.exit(1)

    if not results:
        print("No videos found. Try more days (e.g. 14) or a broader topic.")
        return
    html_path, csv_path = save_reports(results, LAST_TOPICS or [t.strip() for t in topics], a.days, shorts)
    print(f"\nFound {len(results)} videos. Top 5:")
    for r in results[:5]:
        sc = f"score {r['smart_score']:>5} fit {r['fit']:>2} " if "smart_score" in r else ""
        print(f"  {sc}{r['outlier_x']}x  {fmt(r['views']):>6}  {r['title'][:70]}")
        if r.get("angle"):
            print(f"        our hook: {r['angle']}")
    print(f"\nReport: {html_path}\nExcel:  {csv_path}")
    if not a.no_open:
        webbrowser.open("file:///" + html_path.replace("\\", "/"))


if __name__ == "__main__":
    main()
