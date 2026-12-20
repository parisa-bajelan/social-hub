"""Social Hub niche research: sampled public YouTube data and local observations.

Commands:
  python niche_finder.py list
  python niche_finder.py run --niches aviation,science --refresh
  python collect_niches.py --niches aviation,science

No predictive opportunity score or income forecast is produced. Short-video
candidates are duration-filtered, not confirmed Shorts. NICHE_FAKE is for
isolated offline testing only. Existing YouTube credentials remain local.
"""
import json
import niche_database as db
import math
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
try:
    import yt_quota  # noqa: F401  (logs every YouTube API call - 2 Nov 2026)
except Exception:
    pass

BASE = os.path.dirname(os.path.abspath(__file__))
TABLE_FILE = os.path.join(BASE, "niche_rpm.json")
PAGE_FILE = os.path.join(BASE, "niche_page.html")
CACHE_DIR = os.path.join(BASE, "niche_cache")
if os.environ.get("NICHE_FAKE"):
    CACHE_DIR = os.path.join(BASE,"niche_cache_demo")
CACHE_HOURS = 24
API = "https://www.googleapis.com/youtube/v3/"

SMALL_SUBS = 100_000      # "small channel"
TINY_SUBS = 10_000
NEW_CHANNEL_DAYS = 365
OUTLIER_X = 3.0
SHORTS_MAX_SEC = 180
POSTS_PER_MONTH = {"shorts": 20, "long": 8}


# ---------------------------------------------------------------- paths
def _client_name():
    env = os.environ.get("AVD_CLIENT")
    if env:
        return env.strip()
    p = os.path.join(BASE, "clients", "active.txt")
    try:
        with open(p, encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def client_dir(client=None):
    """Per-client folder for results (clients/<c>/niches); fallback BASE/niche_results."""
    if os.environ.get("NICHE_FAKE"):
        d = os.path.join(BASE,"niche_results_demo")
        os.makedirs(d,exist_ok=True)
        return d
    c = client or _client_name()
    if c and os.path.isdir(os.path.join(BASE, "clients", c)):
        d = os.path.join(BASE, "clients", c, "niches")
    else:
        d = os.path.join(BASE, "niche_results")
    os.makedirs(d, exist_ok=True)
    return d


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write_json(path, data):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except OSError:
        # OneDrive sometimes says "Access is denied" - never fail the run for a cache write
        pass


def api_key():
    for name in ("app_settings.json", "config.json"):
        k = (_read_json(os.path.join(BASE, name), {}) or {}).get("youtube_api_key")
        if k:
            return k
    return os.environ.get("YOUTUBE_API_KEY")


# ---------------------------------------------------------------- table
def load_table(client=None):
    t = _read_json(TABLE_FILE)
    if not t:
        raise RuntimeError("niche_rpm.json is missing or broken")
    custom = _read_json(os.path.join(client_dir(client), "custom_niches.json"), []) or []
    ids = {n["id"] for n in t["niches"]}
    for n in custom:
        if n.get("id") not in ids:
            n = dict(n, custom=True)
            t["niches"].append(n)
    return t


def add_custom(topic, cat, fa=None, faceless=1, ai_ok=1, client=None):
    t = _read_json(TABLE_FILE)
    if cat not in t["categories"]:
        raise ValueError("category must be one of: " + ", ".join(t["categories"]))
    topic = topic.strip()
    if not topic:
        raise ValueError("empty topic")
    nid = "c-" + (re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")[:40] or __import__("hashlib").md5(topic.encode()).hexdigest()[:8])
    path = os.path.join(client_dir(client), "custom_niches.json")
    items = [n for n in (_read_json(path, []) or []) if n.get("id") != nid]
    items.append({"id": nid, "en": topic, "fa": fa or topic, "cat": cat, "q": [topic],
                  "faceless": int(bool(faceless)), "ai_ok": int(bool(ai_ok))})
    _write_json(path, items)
    return nid


def remove_custom(nid, client=None):
    path = os.path.join(client_dir(client), "custom_niches.json")
    items = _read_json(path, []) or []
    _write_json(path, [n for n in items if n.get("id") != nid])


# ---------------------------------------------------------------- YouTube API
class QuotaError(RuntimeError):
    pass


def api_get(endpoint, params, key):
    if os.environ.get("NICHE_FAKE"):
        return _fake_api(endpoint, params)
    try:
        db.reserve(endpoint)
    except RuntimeError as exc:
        raise QuotaError(str(exc)) from exc
    q = dict(params, key=key)
    url = API + endpoint + "?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"User-Agent": "SocialHub-NicheFinder/1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if e.code == 403 and "quota" in body.lower():
            raise QuotaError("YouTube API daily quota used up - try again tomorrow (resets at midnight Pacific time).")
        raise RuntimeError(f"YouTube API error {e.code}: {body[:300]}")


def _dur(iso):
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def _ts(s):
    try:
        return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


# Words that mark Hinglish / Hindi-in-Latin-letters titles (very common in "English" search results).
_HINGLISH = set("""hai hain kya kaise kyun kyu kyon nahi nahin aur bhi bhai yeh ye woh wo ka ki ke ko se mein me
hota hoti hote karo karna kare kar raha rahi rahe wala wali wale sabse bahut apna apni hamara tum aap hum
dekho dekhiye jaldi pehle baad sach jhooth duniya desi bharat hindustan paisa paise kaam log logon
hindi urdu sahi galat ekdam bilkul matlab samjho janiye jaaniye""".split())
_STRONG_HINGLISH = {"hai", "hain", "kya", "kaise", "kyun", "nahi", "bhai", "hindi", "janiye", "jaaniye", "dekho",
                    "tamil", "telugu", "malayalam", "kannada", "bangla", "bengali", "marathi", "gujarati", "punjabi", "odia"}
_NONLATIN = re.compile(r"[\u0590-\u08FF\u0900-\u0DFF\u0E00-\u0FFF\u1000-\u109F\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF\u0400-\u04FF]")
_ARABIC = re.compile(r"[\u0600-\u06FF]")


def lang_ok(lang, audio, title):
    """True when a video really is in `lang` (not just suggested by YouTube's relevanceLanguage hint)."""
    if not lang or lang == "any":
        return True
    a = (audio or "").lower().split("-")[0]
    words = re.findall(r"[a-z]+", (title or "").lower())
    if lang == "en":
        if a and a != "en":
            return False
        if _NONLATIN.search(title or ""):
            return False
        hits = [w for w in words if w in _HINGLISH]
        if any(w in _STRONG_HINGLISH for w in words) or len(hits) >= 2:
            return False
        return True
    if lang in ("ar", "fa"):
        if a:
            return a == lang
        return bool(_ARABIC.search(title or ""))
    return (not a) or a == lang


ENOUGH_VIDEOS = 30      # try the niche's next search phrase when fewer videos survive the language filter


def fetch(queries, fmt, days, lang, key, region=None, deep=False, tracked_ids=None):
    """Two search orders plus repeat observations of previously discovered videos.
    Short duration is a candidate filter, not confirmation of Shorts format.
    """
    now = datetime.now(timezone.utc)
    after = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    methods = {vid: {"tracked"} for vid in (tracked_ids or [])}
    units = dropped = 0
    for q in queries[:2 if deep else 1]:
        for order in ("date", "viewCount"):
            params = {"part":"snippet", "q":q, "type":"video", "order":order,
                      "publishedAfter":after, "maxResults":50}
            if fmt == "shorts":
                params["videoDuration"] = "short"
            if lang and lang != "any":
                params["relevanceLanguage"] = lang
            if region:
                params["regionCode"] = region
            result = api_get("search",params,key)
            units += 1
            for item in result.get("items",[]):
                vid = (item.get("id") or {}).get("videoId")
                if vid:
                    methods.setdefault(vid,set()).add(order)
    videos = []
    for chunk in _chunks(list(methods),50):
        result = api_get("videos",{"part":"snippet,statistics,contentDetails","id":",".join(chunk)},key)
        units += 1
        returned = {v["id"] for v in result.get("items",[])}
        db.remove_unavailable(set(chunk)-returned)
        for v in result.get("items",[]):
            sn, st = v.get("snippet",{}),v.get("statistics",{})
            duration = _dur(v.get("contentDetails",{}).get("duration"))
            if not duration or (fmt == "shorts" and duration > 180) or (fmt == "long" and duration <= 180):
                continue
            if sn.get("liveBroadcastContent") in ("live","upcoming"):
                continue
            pub = _ts(sn.get("publishedAt"))
            if not pub or pub < now-timedelta(days=days):
                continue
            audio = sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or ""
            if not lang_ok(lang,audio,sn.get("title","")):
                dropped += 1
                continue
            def count(name):
                value = st.get(name)
                return int(value) if value is not None else None
            views = count("viewCount")
            age = max(1/24,(now-pub).total_seconds()/86400)
            thumb = sn.get("thumbnails",{})
            videos.append({"id":v["id"], "title":sn.get("title",""),
                "channel_id":sn.get("channelId"),"channel":sn.get("channelTitle",""),
                "published":sn.get("publishedAt"),"age_days":round(age,3),
                "duration":duration,"views":views,"audio":audio,
                "likes":count("likeCount"),"comments":count("commentCount"),
                "vpd":views/age if views is not None else None,
                "thumb":(thumb.get("medium") or thumb.get("default") or {}).get("url",""),
                "discovery_methods":sorted(methods[v["id"]]),
                "format_certainty":"duration_proxy"})
    channels = {}
    ids = sorted({v["channel_id"] for v in videos if v["channel_id"]})
    for chunk in _chunks(ids,50):
        result = api_get("channels",{"part":"snippet,statistics","id":",".join(chunk)},key)
        units += 1
        for c in result.get("items",[]):
            st,sn = c.get("statistics",{}),c.get("snippet",{})
            def count(name):
                return int(st[name]) if st.get(name) is not None else None
            pub = _ts(sn.get("publishedAt"))
            channels[c["id"]] = {"title":sn.get("title",""),
                "subs":None if st.get("hiddenSubscriberCount") else count("subscriberCount"),
                "videos":count("videoCount"),"views":count("viewCount"),
                "age_days":(now-pub).days if pub else None,"country":sn.get("country")}
    return videos,channels,units,dropped


# ---------------------------------------------------------------- analysis
def _clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def _med(xs, default=0):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else default


def analyse(niche, cat, fmt, videos, channels):
    """Evidence mode: descriptive sample statistics, no predictive or income score."""
    available = [v for v in videos if v.get("views") is not None]
    small = [v for v in available if channels.get(v["channel_id"],{}).get("subs") is not None
             and channels[v["channel_id"]]["subs"] < SMALL_SUBS]
    recent = [v for v in available if "date" in v.get("discovery_methods",[])]
    popular = [v for v in available if "viewCount" in v.get("discovery_methods",[])]
    def median(rows):
        return round(statistics.median([v["views"] for v in rows])) if rows else None
    examples = []
    # Limit domination by one creator in examples; aggregates remain explicitly sampled.
    seen = set()
    for v in sorted(available,key=lambda x:x["views"],reverse=True):
        if v["channel_id"] in seen:
            continue
        seen.add(v["channel_id"])
        item = dict(v)
        item["subs"] = channels.get(v["channel_id"],{}).get("subs")
        item["history"] = db.history(v["id"])
        examples.append(item)
        if len(examples)>=12:
            break
    return {"id":niche["id"],"en":niche["en"],"fa":niche.get("fa",niche["en"]),
        "cat":niche["cat"],"cat_en":cat["en"],"cat_fa":cat.get("fa",cat["en"]),
        "custom":bool(niche.get("custom")),"faceless":niche.get("faceless",0),
        "ai_ok":niche.get("ai_ok",0),"format":fmt,"videos_found":len(videos),
        "channels":len({v["channel_id"] for v in videos}),"score":None,
        "verdict":"research" if videos else "no_data","tags":[],
        "sample_median_views":median(available),"recent_median_views":median(recent),
        "popular_median_views":median(popular),"small_median_views":median(small),
        "recent_count":len(recent),"popular_count":len(popular),"small_count":len(small),
        "age_bands":[{"label":label,"count":len(rows),"median_views":median(rows)}
            for label,rows in [("0–7 days",[v for v in available if v["age_days"]<7]),
                               ("7–30 days",[v for v in available if 7<=v["age_days"]<30]),
                               ("30+ days",[v for v in available if v["age_days"]>=30])]],
        "evidence_status":"limited" if len(videos)<30 or len(seen)<5 else "sample_available",
        "examples":examples,"methodology_version":"research-1"}


# ---------------------------------------------------------------- run
def quota_estimate(n_niches, deep=False, lang="en"):
    return n_niches * (4 if deep else 2)  # search requests, separate quota bucket


def scan(niche, cat, fmt="shorts", days=30, lang="en", region=None, deep=False, refresh=False, key=None):
    db.purge()
    queries = niche["q"]
    ctx = db.context(niche["id"],fmt,days,lang,region)
    sig = f'research1_{niche["id"]}_{fmt}_{days}_{lang}_{region or "all"}_{"d" if deep else "q"}'
    os.makedirs(CACHE_DIR, exist_ok=True)
    cpath = os.path.join(CACHE_DIR, re.sub(r"[^a-zA-Z0-9_.-]", "_", sig) + ".json")
    cached = _read_json(cpath)
    if cached and not refresh and time.time() - cached.get("_t", 0) < CACHE_HOURS * 3600:
        videos, channels, units = cached["videos"], cached["channels"], 0
        dropped = cached.get("dropped", 0)
        observed_at = cached["_t"]
    else:
        videos, channels, units, dropped = fetch(queries, fmt, days, lang, key, region, deep, db.tracked(ctx))
        observed_at = time.time()
        db.save(ctx, videos, channels, observed_at)
        _write_json(cpath, {"_t": observed_at, "videos": videos, "channels": channels, "dropped": dropped})
    res = analyse(niche, cat, fmt, [dict(v) for v in videos], channels)
    res["observed_at"] = observed_at
    res["cached"] = units == 0
    res["units"] = units
    res["other_lang_dropped"] = dropped
    res["queries"] = queries
    return res


def run(*args, **kwargs):
    with db.run_lock():
        rid = db.begin_run()
        try:
            result = _run(*args,**kwargs)
            db.end_run(rid,"partial" if result["problems"] else "complete","; ".join(result["problems"]))
            return result
        except Exception as exc:
            db.end_run(rid,"failed",type(exc).__name__)
            raise


def _run(ids=None, fmt="shorts", days=30, lang="en", region=None, deep=False, refresh=False,
        client=None, progress=None):
    """Scan niches and save results. ids=None -> all niches. Returns the result dict."""
    cleanup_local_data()
    if fmt not in ("shorts", "long"):
        raise ValueError("Unknown video format")
    days = max(3,min(180,int(days)))
    key = api_key()
    if not key and not os.environ.get("NICHE_FAKE"):
        raise RuntimeError("No YouTube API key - run 13_set_youtube_key.bat first.")
    cl = client or _client_name()
    t = load_table(cl)
    if ids is not None:
        known = {n["id"] for n in t["niches"]}
        if not isinstance(ids,list) or not ids or any(x not in known for x in ids):
            raise ValueError("Choose a non-empty list of known topic IDs")
    niches = [n for n in t["niches"] if ids is None or n["id"] in ids]
    results, problems, units = [], [], 0
    for i, n in enumerate(niches):
        if progress:
            progress(i, len(niches), n["en"])
        cat = t["categories"].get(n["cat"])
        if not cat:
            problems.append(f'{n["en"]}: unknown category {n["cat"]}')
            continue
        try:
            r = scan(n, cat, fmt, days, lang, region, deep, refresh, key)
            units += r.pop("units", 0)
            results.append(r)
        except QuotaError as e:
            problems.append(str(e))
            break
        except Exception as e:  # one broken niche never stops the whole run
            problems.append(f'{n["en"]}: {e}')
    results.sort(key=lambda r: r["en"].lower())
    for i, r in enumerate(results, 1):
        r["rank"] = i
    our = _our_niche(cl)
    data = {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "client": cl, "our_niche": our, "format": fmt, "days": days, "lang": lang,
        "region": region, "deep": deep, "units_used": units, "problems": problems,
        "posts_per_month": POSTS_PER_MONTH[fmt],
        "rpm_sources": t.get("sources", []), "rpm_updated": t.get("updated"),
        "categories": {k: {"en": v["en"], "fa": v.get("fa", v["en"])} for k, v in t["categories"].items()},
        "results": results, "methodology_version":"research-1",
        "database":db.stats(), "demo":bool(os.environ.get("NICHE_FAKE")),
    }
    d = client_dir(cl)
    # merge with the last saved run of the same format, so a single-niche scan
    # doesn't wipe the full ranking
    if ids:
        old = _read_json(os.path.join(d, f"latest_{fmt}.json"))
        if old and old.get("methodology_version") == "research-1" and old.get("days") == days and old.get("lang") == lang and old.get("region") == region and old.get("deep") == deep:
            keep = [r for r in old.get("results", []) if r["id"] not in {x["id"] for x in niches} and time.time()-r.get("observed_at",0)<29*86400]
            data["results"] = sorted(results + keep, key=lambda r:r["en"].lower())
            for i, r in enumerate(data["results"], 1):
                r["rank"] = i
    _write_json(os.path.join(d, f"latest_{fmt}.json"), data)
    _write_json(os.path.join(d, "latest.json"), data)
    return data


def latest(fmt=None, client=None):
    cleanup_local_data()
    d = client_dir(client)
    data = _read_json(os.path.join(d, f"latest_{fmt}.json" if fmt else "latest.json"))
    if not data or data.get("methodology_version") != "research-1":
        return None
    data["results"] = [r for r in data.get("results",[]) if time.time()-r.get("observed_at",0)<29*86400]
    data["database"] = db.stats()
    return data


def cleanup_local_data():
    from pathlib import Path
    db.purge()
    roots = [Path(CACHE_DIR),Path(BASE)/"niche_results"]
    clients = Path(BASE)/"clients"
    if clients.exists():
        roots.extend(clients.glob("*/niches"))
    for root in roots:
        if not root.exists():
            continue
        for path in root.iterdir():
            if path.is_file() and path.suffix in (".json",".html") and path.name!="custom_niches.json":
                if time.time()-path.stat().st_mtime>29*86400:
                    path.unlink()



def _our_niche(client):
    if not client:
        return None
    info = _read_json(os.path.join(BASE, "clients", client, "client.json"), {}) or {}
    return info.get("niche")


def write_report(data, path=None):
    """Standalone HTML report: the app page with the data baked in."""
    with open(PAGE_FILE, encoding="utf-8") as f:
        html = f.read()
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = html.replace("/*__NICHE_DATA__*/null", blob)
    path = path or os.path.join(client_dir(data.get("client")),
                                f'niche_report_{data["format"]}_{data["generated"][:10]}.html')
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return path


def summary_text(data, top=10):
    lines = ["YouTube research sample — not a prediction of future views."]
    for r in data["results"][:top]:
        lines.append(f'{r["en"]}: {r["videos_found"]} videos, {r["channels"]} channels; recent sample median views: {r.get("recent_median_views")}')
    lines.extend(data.get("problems",[]))
    return "\n".join(lines)


def _fake_api(endpoint, params):
    import hashlib
    import random

    def rng(*parts):
        return random.Random(int(hashlib.md5("|".join(map(str, parts)).encode()).hexdigest()[:8], 16))

    now = datetime.now(timezone.utc)
    if endpoint == "search":
        r = rng(params["q"], params.get("videoDuration","medium"))
        return {"items": [{"id": {"videoId": f'{params["q"][:6]}{params.get("videoDuration","medium")[0]}{i}'}} for i in range(50)]}
    if endpoint == "videos":
        items = []
        for vid in params["id"].split(","):
            r = rng(vid)
            scale = 10 ** r.uniform(3, 6.5)
            age = r.uniform(1, 30)
            short = vid[6] == "s"
            items.append({"id": vid, "snippet": {
                "title": f"Fake video {vid}", "channelId": "ch" + str(r.randint(0, 40)) + vid[:3],
                "channelTitle": "Channel " + str(r.randint(0, 40)),
                "publishedAt": (now - timedelta(days=age)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "thumbnails": {"medium": {"url": ""}}},
                "statistics": {"viewCount": str(int(scale)), "likeCount": str(int(scale * 0.03)),
                               "commentCount": str(int(scale * 0.002))},
                "contentDetails": {"duration": f"PT{r.randint(15, 70)}S" if short else f"PT{r.randint(5, 18)}M"}})
        return {"items": items}
    if endpoint == "channels":
        items = []
        for cid in params["id"].split(","):
            r = rng(cid)
            subs = int(10 ** r.uniform(2.5, 6.8))
            vc = r.randint(10, 900)
            items.append({"id": cid, "snippet": {
                "title": "Channel " + cid,
                "publishedAt": (now - timedelta(days=r.randint(60, 4000))).strftime("%Y-%m-%dT%H:%M:%SZ")},
                "statistics": {"subscriberCount": str(subs), "videoCount": str(vc),
                               "viewCount": str(int(subs * r.uniform(20, 300)))}})
        return {"items": items}
    return {"items": []}


# ---------------------------------------------------------------- CLI
def _arg(argv, name, default=None):
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return default


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return
    cmd = argv[0]
    fmt = _arg(argv, "--format", "shorts")
    days = int(_arg(argv, "--days", "30"))
    lang = _arg(argv, "--lang", "en")
    deep = "--deep" in argv
    if cmd == "list":
        t = load_table()
        for n in t["niches"]:
            c = t["categories"][n["cat"]]
            print(f'{n["id"]:<18} {n["en"]:<34} {c["en"]:<24} long RPM ${c["long"][1]}  shorts ${c["shorts"][1]}')
    elif cmd == "quota":
        t = load_table()
        n = len(t["niches"])
        print(f"{n} niches, one format: ~{quota_estimate(n, deep)} estimated search requests (check your Google Cloud quotas)")
    elif cmd == "custom":
        topic = argv[1] if len(argv) > 1 else ""
        cat = _arg(argv, "--cat", "education")
        nid = add_custom(topic, cat)
        data = run([nid], fmt, days, lang, deep=deep)
        print(summary_text(data, top=len(data["results"])))
    elif cmd == "run":
        ids = _arg(argv, "--niches")
        ids = [x.strip() for x in ids.split(",")] if ids else None
        t = load_table()
        n = len(ids) if ids else len(t["niches"])
        print(f"Scanning {n} niches ({fmt}, last {days} days) - up to {quota_estimate(n, deep, lang)} search requests plus metadata reads...")
        data = run(ids, fmt, days, lang, _arg(argv, "--region"), deep, "--refresh" in argv,
                   progress=lambda i, total, name: print(f"  [{i + 1}/{total}] {name}", flush=True))
        print()
        print(summary_text(data))
        if "--report" not in argv and "--open" not in argv:
            return
        path = write_report(data)
        print("\nReport:", path)
        if "--open" in argv:
            import webbrowser
            webbrowser.open("file:///" + path.replace("\\", "/"))
    else:
        print(__doc__)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    main(sys.argv[1:])
