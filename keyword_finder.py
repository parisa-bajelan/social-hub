# -*- coding: utf-8 -*-
"""
Keyword Finder - what people really type into YouTube search (added 1 Nov 2026)
-------------------------------------------------------------------------------
Three free sources, combined into one list per seed word:

  1. YouTube autocomplete  - the suggestions under the search box. We ask "<seed>", "<seed> a".."<seed> z"
                             and question forms ("why <seed>", "how <seed>"...). A phrase that shows up high
                             and often is searched a lot. No API quota is used. NOT an official API: if Google
                             changes it, sources 2 and 3 still work.
  2. Our own search terms  - YouTube Analytics "YouTube search" traffic: the exact words viewers typed before
                             watching OUR videos, with views. Uses the client's existing YouTube sign-in.
  3. Competition check     - for the top phrases: views of the top videos, how many come from small channels
                             (< 100k subs), how fresh they are. Uses the YouTube Data API key (~100 units/phrase).

No source gives real monthly search volume (only Google Ads Keyword Planner does) - the page says so.

Results: clients/<c>/keywords/<slug>.json (kept 24 h, then a new run re-checks).
Command line test:  python keyword_finder.py "why do planes"
"""
import json
import os
import re
import statistics
import string
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import clients
try:
    import yt_quota  # noqa: F401  (logs every YouTube API call - 2 Nov 2026)
except Exception:
    pass

BASE = os.path.dirname(os.path.abspath(__file__))
PAGE_FILE = os.path.join(BASE, "keywords_page.html")
CACHE_HOURS = 24
SMALL_SUBS = 100_000
CHECK_TOP = 12                 # phrases that get the competition check (100 search units each)
SUGGEST_URL = "https://suggestqueries.google.com/complete/search"
QUESTIONS = {
    "en": ["why", "how", "what", "can", "is", "best", "what happens if", "how to"],
    "ar": ["لماذا", "كيف", "ما هو", "هل", "افضل"],
    "fa": ["چرا", "چگونه", "چطور", "آیا", "بهترین"],
}
ALPHABET = {"en": list(string.ascii_lowercase), "ar": list("ابتثجحخدذرزسشصضطظعغفقكلمنهوي"),
            "fa": list("ابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی")}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"

_LOCK = threading.Lock()
JOB = {"running": False, "step": "", "i": 0, "total": 0, "error": None, "client": None, "seed": ""}


class KeywordError(RuntimeError):
    pass


# ---------------------------------------------------------------- small helpers
def _dir(client):
    d = os.path.join(clients.folder(client), "keywords")
    os.makedirs(d, exist_ok=True)
    return d


def _slug(s):
    s = re.sub(r"\s+", "-", s.strip().lower())
    s = re.sub(r"[^\w-]+", "", s, flags=re.UNICODE)
    return (s or "seed")[:60]


def _read(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(p, data):
    tmp = p + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except OSError:
        pass                                  # OneDrive "Access is denied" - never fail a run for a cache write


def _clean(s):
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _now():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- 1. autocomplete
def suggest(q, lang="en", market="US", timeout=8):
    """YouTube autocomplete for one query -> list of phrases (best first). [] on any problem."""
    params = {"client": "firefox", "ds": "yt", "hl": lang, "q": q}
    if market and market != "WORLD":
        params["gl"] = market
    url = SUGGEST_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": lang})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        ctype = r.headers.get_content_charset() or "utf-8"
        txt = raw.decode(ctype, "replace")
    except Exception:  # noqa - network / blocked / changed
        return []
    m = re.search(r"\[.*\]", txt, re.S)
    try:
        data = json.loads(m.group(0)) if m else []
    except ValueError:
        return []
    out = []
    for x in (data[1] if len(data) > 1 and isinstance(data[1], list) else []):
        s = x[0] if isinstance(x, list) else x
        if isinstance(s, str) and s.strip():
            out.append(_clean(s))
    return out


def expand(seed, lang="en", market="US", progress=None):
    """Ask autocomplete many ways. Returns (rows, calls_ok). Each row: phrase, demand 0-100, hits, best_pos, question."""
    seed = _clean(seed)
    qs = [seed] + ["%s %s" % (seed, ch) for ch in ALPHABET.get(lang, ALPHABET["en"])]
    qs += ["%s %s" % (w, seed) for w in QUESTIONS.get(lang, QUESTIONS["en"])]
    found, ok = {}, 0
    done = [0]

    def one(q):
        r = suggest(q, lang, market)
        done[0] += 1
        if progress:
            progress(done[0], len(qs))
        return q, r

    with ThreadPoolExecutor(max_workers=6) as ex:
        for q, res in ex.map(one, qs):
            if res:
                ok += 1
            for pos, s in enumerate(res[:10]):
                if s == seed or len(s) > 90:
                    continue
                f = found.setdefault(s, {"phrase": s, "points": 0.0, "hits": 0, "best_pos": 99})
                f["points"] += (10 - pos) / 10.0 * (1.6 if q == seed else 1.0)   # the bare seed's list is the strongest hint
                f["hits"] += 1
                f["best_pos"] = min(f["best_pos"], pos + 1)
    rows = sorted(found.values(), key=lambda r: (-r["points"], r["best_pos"]))
    top = rows[0]["points"] if rows else 1
    qwords = tuple(w + " " for w in QUESTIONS.get(lang, QUESTIONS["en"]))
    for r in rows:
        r["demand"] = int(round(100 * min(1.0, (r["points"] / top) ** 0.6)))
        r["question"] = r["phrase"].startswith(qwords) or r["phrase"].endswith("?")
        r.pop("points")
    return rows, ok


def _filter(rows, client, lang):
    """Drop other languages and the client's block words (My topics)."""
    try:
        import content_profile
        block = content_profile._rx(content_profile.get(client).get("trend_block"))
    except Exception:  # noqa
        block = None
    try:
        import niche_finder
        lang_ok = lambda t: niche_finder.lang_ok(lang, "", t)
    except Exception:  # noqa
        lang_ok = lambda t: True
    out = []
    for r in rows:
        if block and block.search(r["phrase"]):
            continue
        if not lang_ok(r["phrase"]):
            continue
        out.append(r)
    return out


# ---------------------------------------------------------------- 2. our own YouTube search terms
def our_terms(client, days=90):
    """Words viewers typed in YouTube search before watching our videos. Returns {"terms": [...]} or {"note": ...}."""
    import dashboard
    with dashboard._lock:
        import youtube_poster as yt
        yt.print = lambda *a, **k: None
        prev = clients.current()
        clients.switch(client)
        try:
            if not os.path.exists(yt.TOKEN_FILE):
                return {"terms": [], "note": "YouTube is not connected for this client."}
            end = datetime.now().date()
            start = end - timedelta(days=days)
            rows = yt._report(start.isoformat(), end.isoformat(), "views", "insightTrafficSourceDetail",
                              sort="-views", max_results=25, filters="insightTrafficSourceType==YT_SEARCH")
        except Exception as e:  # noqa - expired sign-in, API off...
            return {"terms": [], "note": str(e)[:200]}
        finally:
            clients.switch(prev)
    terms = [{"phrase": _clean(r.get("insightTrafficSourceDetail")), "views": int(r.get("views") or 0)}
             for r in rows if r.get("insightTrafficSourceDetail")]
    return {"terms": terms, "days": days}


# ---------------------------------------------------------------- 3. competition
_ATLAS_SPENT = {"day": None}          # day on which the atlas key ran out (then we use the main key)


def _atlas_key():
    for name in ("app_settings.json", "config.json"):
        k = (_read(os.path.join(BASE, name), {}) or {}).get("atlas_youtube_api_key")
        if k:
            return k
    return ""


def _quota_day():
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
    except Exception:  # noqa
        return (_now() - timedelta(hours=8)).strftime("%Y-%m-%d")


def _api_get(endpoint, params):
    """Competition checks use the YouTube Atlas key first (its own free 10,000 units a day, 12 Nov 2026),
    and fall back to the main key when it runs out - so Niche Finder and trends keep their quota."""
    import niche_finder as nf
    ak = _atlas_key()
    if ak and _ATLAS_SPENT["day"] != _quota_day():
        url = "https://www.googleapis.com/youtube/v3/" + endpoint + "?" + urllib.parse.urlencode(dict(params, key=ak))
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if e.code == 403 and "quota" in body.lower():
                _ATLAS_SPENT["day"] = _quota_day()          # spent for today -> main key below
            else:
                raise KeywordError("YouTube API error %s: %s" % (e.code, body[:200]))
    key = nf.api_key()
    if not key:
        raise KeywordError("No YouTube API key - add it first (button 13).")
    return nf.api_get(endpoint, params, key)


def check_top():
    """How many phrases get the competition check: more when the atlas key gives us extra quota."""
    return 25 if _atlas_key() else CHECK_TOP


def check_one(client, body):
    """Check the competition of ONE phrase of a saved result (the "Check" button) and save it."""
    body = body or {}
    phrase = _clean(body.get("phrase"))
    seed, fmt = _clean(body.get("seed")), body.get("format") or "shorts"
    lang, market = body.get("lang") or "en", body.get("market") or "US"
    path = os.path.join(_dir(client), "%s_%s_%s_%s.json" % (_slug(seed), fmt, lang, market))
    data = _read(path)
    if not data:
        raise KeywordError("This result is not saved any more - search again.")
    row = next((r for r in data.get("rows") or [] if r.get("phrase") == phrase), None)
    if not row:
        raise KeywordError("Keyword not found in this result.")
    row["comp"] = competition(phrase, data.get("format", fmt), data.get("lang", lang), data.get("market", market))
    row["label"] = label(row)
    data["units_used"] = int(data.get("units_used") or 0) + 102
    _write(path, data)
    return {"row": row, "units_used": data["units_used"]}


def competition(phrase, fmt="shorts", lang="en", market="US"):
    """Top 10 videos for a phrase: median views, share from small channels, median age, views/day."""
    p = {"part": "snippet", "q": phrase, "type": "video", "maxResults": 10, "order": "relevance",
         "relevanceLanguage": lang, "safeSearch": "none"}
    if fmt == "shorts":
        p["videoDuration"] = "short"
    if market and market != "WORLD":
        p["regionCode"] = market
    items = _api_get("search", p).get("items", [])
    ids = [i["id"]["videoId"] for i in items if i.get("id", {}).get("videoId")]
    if not ids:
        return {"videos": 0}
    vids = _api_get("videos", {"part": "statistics,snippet", "id": ",".join(ids)}).get("items", [])
    chs = sorted({v["snippet"]["channelId"] for v in vids})
    subs = {}
    if chs:
        for c in _api_get("channels", {"part": "statistics", "id": ",".join(chs)}).get("items", []):
            st = c.get("statistics", {})
            subs[c["id"]] = None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount") or 0)
    now = _now()
    views, ages, per_day, small, top = [], [], [], 0, []
    for v in vids:
        n = int(v.get("statistics", {}).get("viewCount") or 0)
        try:
            pub = datetime.strptime(v["snippet"]["publishedAt"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            age = max(1, (now - pub).days)
        except (KeyError, ValueError):
            age = 365
        s = subs.get(v["snippet"]["channelId"])
        is_small = s is not None and s < SMALL_SUBS
        small += is_small
        views.append(n)
        ages.append(age)
        per_day.append(n / age)
        top.append({"title": v["snippet"].get("title", "")[:120], "channel": v["snippet"].get("channelTitle", "")[:60],
                    "views": n, "subs": s, "age_days": age, "small": is_small,
                    "url": "https://www.youtube.com/watch?v=" + v["id"]})
    top.sort(key=lambda x: -x["views"])
    return {"videos": len(vids), "median_views": int(statistics.median(views)), "small_share": round(small / len(vids), 2),
            "median_age_days": int(statistics.median(ages)), "views_per_day": int(statistics.median(per_day)),
            "top": top[:3]}


def label(r):
    """opportunity / popular_hard / steady / low_demand - an estimate, never a promise."""
    c = r.get("comp") or {}
    d = r.get("demand", 0)
    if not c.get("videos"):
        return "low_demand" if d < 35 else "unchecked"
    mv, sm = c.get("median_views", 0), c.get("small_share", 0)
    if mv < 3000 or d < 25:
        return "low_demand"
    if sm >= 0.4 and mv >= 10000:
        return "opportunity"
    if sm < 0.3 and mv >= 50000:
        return "popular_hard"
    return "steady"


# ---------------------------------------------------------------- 4. AI groups + ideas
def ai_groups(seed, rows, client, lang="en"):
    try:
        import gemini
        if not gemini.available():
            return None
    except Exception:  # noqa
        return None
    business = clients.info(client).get("business") or clients.info(client).get("niche") or ""
    lst = "\n".join("- %s (demand %s%s)" % (r["phrase"], r["demand"], ", " + r["label"] if r.get("label") not in (None, "unchecked") else "")
                    for r in rows[:70])
    language = {"en": "English", "ar": "Arabic", "fa": "Persian"}.get(lang, "English")
    prompt = ("Our page: %s\nSeed word: \"%s\"\nThese are real YouTube search suggestions (what people type), with a rough "
              "demand score:\n%s\n\nGroup them into 4-7 themes that fit our page (skip phrases that don't fit). Return JSON: "
              "{\"groups\":[{\"name\": short theme name in English, \"keywords\": [exact phrases from the list], "
              "\"ideas\": [3 short-video titles in %s, under 70 characters, curious and honest, no clickbait lies]}]}"
              % (business or "short educational videos", seed, lst, language))
    try:
        j = gemini.generate(prompt, system="You are a YouTube Shorts strategist. Answer with JSON only.",
                            json_mode=True, temperature=0.4, max_tokens=4096, timeout=90)
    except Exception:  # noqa - Gemini busy
        return None
    known = {r["phrase"] for r in rows}
    out = []
    for g in (j.get("groups") if isinstance(j, dict) else None) or []:
        kws = [_clean(k) for k in g.get("keywords") or [] if _clean(k) in known]
        ideas = [str(i).strip()[:120] for i in g.get("ideas") or [] if str(i).strip()][:3]
        if kws or ideas:
            out.append({"name": str(g.get("name") or "")[:60], "keywords": kws[:15], "ideas": ideas})
    return out[:7]


# ---------------------------------------------------------------- the whole run
def run(client, seed, fmt="shorts", lang=None, market=None, refresh=False, progress=None):
    seed = _clean(seed)[:60]
    if len(seed) < 2:
        raise KeywordError("Type a word first, e.g. airplane.")
    try:
        import content_profile
        prof = content_profile.get(client)
    except Exception:  # noqa
        prof = {}
    lang = lang if lang in ("en", "ar", "fa") else prof.get("content_lang", "en")
    market = (market or prof.get("market") or "US").upper()
    fmt = fmt if fmt in ("shorts", "long") else "shorts"
    path = os.path.join(_dir(client), "%s_%s_%s_%s.json" % (_slug(seed), fmt, lang, market))
    old = _read(path)
    if old and not refresh and time.time() - old.get("ts", 0) < CACHE_HOURS * 3600:
        return old
    prog = progress or (lambda *a: None)

    prog("autocomplete", 0, 1)
    rows, ok = expand(seed, lang, market, progress=lambda i, t: prog("autocomplete", i, t))
    problems = []
    if not ok:
        problems.append("YouTube suggestions didn't answer (it's not an official API). Showing only our own search words.")
    rows = _filter(rows, client, lang)[:150]

    prog("ours", 0, 1)
    ours = our_terms(client)
    ours_map = {t["phrase"]: t["views"] for t in ours.get("terms", [])}
    for r in rows:
        if r["phrase"] in ours_map:
            r["our_views"] = ours_map[r["phrase"]]
    seen = {r["phrase"] for r in rows}
    for t in ours.get("terms", []):              # our own words that autocomplete didn't show
        if t["phrase"] not in seen and t["phrase"]:
            rows.append({"phrase": t["phrase"], "demand": 0, "hits": 0, "best_pos": 99, "question": False,
                         "our_views": t["views"], "ours_only": True})

    picks = [r for r in rows if not r.get("ours_only")][:check_top()]
    units = 0
    for i, r in enumerate(picks):
        prog("competition", i, len(picks))
        try:
            r["comp"] = competition(r["phrase"], fmt, lang, market)
            units += 102
        except Exception as e:  # noqa - quota / key: keep what we have
            problems.append("Competition check stopped: %s" % str(e)[:160])
            break
    for r in rows:
        r["label"] = label(r)

    prog("ai", 0, 1)
    groups = ai_groups(seed, rows, client, lang)

    data = {"ts": time.time(), "generated": _now().strftime("%Y-%m-%dT%H:%M:%SZ"), "seed": seed, "format": fmt,
            "lang": lang, "market": market, "rows": rows, "groups": groups, "ours_note": ours.get("note"),
            "ours_count": len(ours.get("terms", [])), "units_used": units, "suggest_calls_ok": ok, "problems": problems}
    _write(path, data)
    return data


def history(client, limit=12):
    d = _dir(client)
    out = []
    for n in os.listdir(d):
        if n.endswith(".json"):
            j = _read(os.path.join(d, n)) or {}
            if j.get("seed"):
                out.append({"seed": j["seed"], "format": j.get("format"), "lang": j.get("lang"), "market": j.get("market"),
                            "generated": j.get("generated"), "file": n[:-5], "count": len(j.get("rows") or [])})
    out.sort(key=lambda x: x.get("generated") or "", reverse=True)
    return out[:limit]


def load(client, file_id):
    if not re.fullmatch(r"[\w-]+", file_id or "", re.UNICODE):
        raise KeywordError("Bad id")
    j = _read(os.path.join(_dir(client), file_id + ".json"))
    if not j:
        raise KeywordError("Not found")
    return j


def save_idea(client, title, keyword="", fmt="reel"):
    import radar
    title = str(title or "").strip()[:200]
    if not title:
        raise KeywordError("No title")
    topic = {"title": title, "niche": clients.info(client).get("niche", ""),
             "sources": [{"title": "YouTube search: " + keyword, "domain": "youtube.com",
                          "url": "https://www.youtube.com/results?search_query=" + urllib.parse.quote(keyword or title)}]}
    angle = ("People search YouTube for: \"%s\". Use these words in the title, the first line of the script and the tags." % keyword) if keyword else ""
    return radar.add_idea(topic, fmt if fmt in radar.FORMATS else "reel", client, angle)


# ---------------------------------------------------------------- background job (one at a time)
def start(client, body):
    body = body or {}
    seed = str(body.get("seed") or "")
    with _LOCK:
        if JOB["running"]:
            return {"error": "Hashy is already searching - wait for it to finish."}
        if len(_clean(seed)) < 2:
            return {"error": "Type a word first, e.g. airplane."}
        JOB.update(running=True, step="autocomplete", i=0, total=0, error=None, client=client, seed=_clean(seed), result=None)

    def work():
        try:
            def prog(step, i, t):
                JOB.update(step=step, i=i, total=t)
            d = run(client, seed, body.get("format", "shorts"), body.get("lang"), body.get("market"),
                    bool(body.get("refresh")), prog)
            JOB["result"] = os.path.basename("%s_%s_%s_%s" % (_slug(d["seed"]), d["format"], d["lang"], d["market"]))
        except Exception as e:  # noqa
            JOB["error"] = str(e)[:300]
        finally:
            JOB["running"] = False

    threading.Thread(target=work, daemon=True, name="keyword-finder").start()
    return {"ok": True}


def job():
    return dict(JOB)


def page_html():
    with open(PAGE_FILE, encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------- web routes (called from radar_web.py)
def handle(h, method, seg, q, ok):
    """/keywords/<c>/<k> page and /api/<c>/<k>/keywords/... JSON. Returns True when the request was ours."""
    if method == "GET" and len(seg) == 3 and seg[0] == "keywords":
        if not ok(seg[1], seg[2]):
            h.send(404, "Not found")
            return True
        try:
            h.send(200, page_html())
        except OSError:
            h.send(500, "keywords_page.html is missing")
        return True
    if not (len(seg) >= 4 and seg[0] == "api" and seg[3] == "keywords"):
        return False
    if not ok(seg[1], seg[2]):
        h.send(404, "Not found")
        return True
    c, a = seg[1], seg[4:]
    try:
        if method == "GET" and a == []:
            try:
                import content_profile
                p = content_profile.get(c)
                prof = {"topics": p.get("trend_topics", [])[:8], "lang": p.get("content_lang"), "market": p.get("market")}
            except Exception:  # noqa
                prof = {}
            return h.js(200, {"history": history(c), "job": job(), "profile": prof}) or True
        if method == "GET" and a == ["job"]:
            return h.js(200, job()) or True
        if method == "GET" and len(a) == 2 and a[0] == "result":
            return h.js(200, load(c, a[1])) or True
        if method == "POST" and a == ["run"]:
            r = start(c, h.body_json())
            return h.js(409 if r.get("error") else 200, r) or True
        if method == "POST" and a == ["check"]:
            return h.js(200, check_one(c, h.body_json())) or True
        if method == "POST" and a == ["idea"]:
            b = h.body_json() or {}
            return h.js(200, {"idea": save_idea(c, b.get("title"), str(b.get("keyword") or "")[:90])}) or True
    except KeywordError as e:
        return h.js(400, {"error": str(e)}) or True
    except Exception as e:  # noqa
        return h.js(500, {"error": "%s: %s" % (type(e).__name__, str(e)[:200])}) or True
    return h.js(404, {"error": "Not found"}) or True


if __name__ == "__main__":
    s = " ".join(sys.argv[1:]) or "airplane"
    rows, ok = expand(s)
    print("autocomplete calls answered: %d" % ok)
    for r in rows[:30]:
        print("%3d  %s%s" % (r["demand"], r["phrase"], "  ?" if r["question"] else ""))
