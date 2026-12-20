# -*- coding: utf-8 -*-
"""
Trend Brain - the "smart" layer on top of trend_finder (added 2026-10-28)
-----------------------------------------------------------------------
A plain YouTube keyword search finds anything with the word in the title (air shows, TV news,
regional videos...). vidIQ is better because it understands what a video is ABOUT.
This module closes that gap - and adds things vidIQ can't know, because they come from OUR page:

  1. smart_topics()  Gemini reads our best-performing titles and writes the search phrases
                     viewers actually type for that kind of video (cached once a day).
  2. hard_filter()   throws out obvious noise before anything else: TV/news channels, air shows,
                     military/politics, regional-language hashtags, videos longer than 90 s.
  3. score_fit()     Gemini rates every video 0-10 on how well it fits OUR formula (passenger-side
                     "secret / on purpose / why" ideas), flags ideas we already made, and writes
                     a hook for our version. Cached per video, so each video is rated only once.
                     Without a Gemini key a keyword rule is used instead.
  4. smart_score     one ranking number = outlier x (log) x fit x speed (views/day) x small-channel bonus.
  5. bank            every run is added to trends/bank.json; results from the last 30 days are
                     ranked together with today's, so we build our own month-long idea bank
                     (vidIQ's advantage) - plus our competitors' outliers from competitor_watch.

Standard library only. Uses gemini.py (free key in app_settings.json).
Client settings it reads from client.json (all optional):
  trend_topics, content_rules, niche, trend_block (extra words to block), trend_fit_brief (text).
"""
import glob
import json
import math
import os
import re
from datetime import datetime, timedelta

import clients

try:
    import gemini
except Exception:  # pragma: no cover - app still works without it
    gemini = None

BANK_DAYS = 30
MAX_SECONDS = 90
MIN_FIT = 4           # below this a video is hidden (unless too few are left)
MAX_TOPICS = 12

# Aviation brief - used when the client has no trend_fit_brief of its own
AVIATION_BRIEF = """Our page: Aviation Daily - fully AI-generated Shorts/Reels about PASSENGER AIRLINERS.
What works for us (by far): hidden 'secrets' and things done ON PURPOSE that passengers themselves see,
hear or feel on a flight - e.g. the secret crew bedroom above the seats, why the cabin door can't open
mid-flight, the triangle above the window, dumping fuel, burning the brakes in tests, ears blocking.
Formats: 'They do X. On purpose.' / 'Why does the plane do X?' / 'The secret behind X'.
What flops for us: airline money/business news, single accident/incident news, 'Part 2' videos.
Scoring guide:
 9-10 = a passenger-side airliner secret / why / on-purpose idea, curious to everyone who flies,
        that can be shown fully with AI visuals.
 7-8  = airliner / pilot / airport secrets or how-it-works that passengers care about.
 4-6  = general aviation curiosities (fighters, cargo, history, odd aircraft) - interesting but less ours.
 0-3  = news, air shows, vlogs, plane spotting, needs real footage, politics/military, regional
        language, money/business, one-off incident report, not about aviation."""

SEED_TOPICS = [
    "airplane secrets", "on purpose airplane", "why airplanes", "plane facts passengers",
    "things pilots never tell passengers", "airplane hidden features", "flight attendant secrets",
    "airplane toilet", "airplane window", "airplane seat secrets",
]

BLOCK = re.compile(
    r"\b(news|breaking|live|update|airshow|air show|air force|iaf|missile|drone strike|airstrike|army|"
    r"military|war|warplane|defen[cs]e|election|minister|politic\w*|parliament|varanasi|nda|upsc|ias|"
    r"vlog|day in (the|my) life|grwm|unboxing|prank|giveaway|asmr)\b", re.I)
REGION_TAGS = re.compile(
    r"#(hindi|tamil|telugu|bangla|bengali|urdu|marathi|malayalam|kannada|gujarati|punjabi|odia|"
    r"hindifacts|tamilfacts|indian|india|pakistan|bangladesh|nepal)\b", re.I)
REGION_FLAGS = ("\U0001F1EE\U0001F1F3", "\U0001F1F5\U0001F1F0", "\U0001F1E7\U0001F1E9")  # IN PK BD
NEWS_CHANNEL = re.compile(r"\b(news|tv|abc|cbs|nbc|fox ?\d*|cnn|bbc|stv|wham|ktla|channel ?\d+|times|daily ?mail)\b", re.I)

FIT_WORDS = {
    3: r"\b(on purpose|secret\w*|hidden|nobody|never tells?|why|what happens|how (do|does|can))\b",
    2: r"\b(passengers?|seats?|windows?|toilets?|lavator\w*|cabin|tray|overhead|doors?|ears?|turbulence|"
       r"takeoff|take-off|landing|lands?|flight attendants?|crew|pilots?|cockpit|engines?|wings?|tyres?|tires?|"
       r"fuel|brakes?|oxygen|black box)\b",
    1: r"\b(planes?|airplanes?|aeroplanes?|aircraft|jets?|airliners?|boeing|airbus|a3\d\d|7[0-9]7|runways?|"
       r"airports?|flights?)\b",
}
NEGATIVE = re.compile(r"\b(crash\w*|rescued|died|dies|killed|coming to|on pause|delayed|profit|billion|"
                      r"million|\$\d|wife|husband|girlfriend|boyfriend|suspend\w*)\b", re.I)


# ---------------------------------------------------------------- helpers
def _dir():
    d = os.path.join(clients.folder(), "trends")
    os.makedirs(d, exist_ok=True)
    return d


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except OSError:
        pass  # OneDrive can lock files - the caches are only speed-ups



def _is_aviation(info=None):
    """True only for the aviation client. A client with no niche yet is NOT treated as aviation
    (that bug made new clients get aviation topics and aviation fit scores - fixed 2026-11-01)."""
    info = info or clients.info()
    n = (info.get("niche") or "").strip().lower()
    if n:
        return n == "aviation"
    return info.get("name") == "aviationdaily"


def _clean_title(t):
    t = re.sub(r"#\S+", "", t or "")
    return re.sub(r"\s+", " ", t).strip()[:110]


def brief():
    info = clients.info()
    own = info.get("trend_fit_brief")
    if own:
        return own
    if _is_aviation(info):
        rules = "\n".join("- " + r for r in info.get("content_rules", []))
        return AVIATION_BRIEF + ("\nChannel rules learned from our stats:\n" + rules if rules else "")
    return ("Our page: %s. Score 9-10 for ideas that fit this page and could go viral as an "
            "AI-made Short; 5-8 for related topics; 0-3 for news, vlogs, off-niche or real-footage-only videos." %
            (info.get("business") or info.get("niche") or "general"))


def gemini_ok():
    try:
        return bool(gemini and gemini.available())
    except Exception:
        return False


# ---------------------------------------------------------------- our own page
def our_posts():
    """[(title, views, platform)] from the newest daily stats snapshot (Instagram + YouTube)."""
    files = sorted(glob.glob(os.path.join(clients.folder(), "stats_history", "daily", "*.json")))
    if not files:
        return []
    d = _load(files[-1], {})
    out = []
    for p in (d.get("instagram") or {}).get("posts", []):
        cap = (p.get("caption") or "").split("\n")[0]
        if cap:
            out.append((_clean_title(cap), int(p.get("views") or 0), "IG"))
    for v in (d.get("youtube") or {}).get("videos", []):
        if v.get("title"):
            out.append((_clean_title(v["title"]), int(v.get("views") or 0), "YT"))
    return out


def winners(n=8):
    seen, out = set(), []
    for t, v, _ in sorted(our_posts(), key=lambda r: -r[1]):
        k = t.lower()[:40]
        if k not in seen:
            seen.add(k)
            out.append(t)
        if len(out) >= n:
            break
    return out


def done_titles():
    return sorted({t for t, _, _ in our_posts()})


# ---------------------------------------------------------------- 1) smart topics
def smart_topics(base_topics=None, n=MAX_TOPICS):
    """Client topics + Gemini search phrases built from our winners (cached for the day)."""
    seed = SEED_TOPICS if _is_aviation() else []          # aviation seed list only for the aviation client
    base = [t.strip() for t in (base_topics or clients.info().get("trend_topics") or seed) if t.strip()]
    cache_path = os.path.join(_dir(), ".smart_topics.json")
    today = datetime.now().strftime("%Y-%m-%d")
    cache = _load(cache_path, {})
    extra = cache.get("topics") if cache.get("date") == today else None
    if extra is None and gemini_ok():
        win = winners()
        prompt = (brief() + "\n\nOur best-performing titles:\n" + "\n".join("- " + w for w in win) +
                  "\n\nWrite 10 short YouTube search phrases (2-5 words, English, lower case) that viewers type "
                  "and that would surface viral Shorts with the SAME kind of idea as our best titles - different "
                  "sub-topics, not news, not air shows, not military. Return JSON: {\"topics\": [..]}")
        try:
            extra = (gemini.generate(prompt, json_mode=True, temperature=0.6, timeout=60) or {}).get("topics") or []
            extra = [re.sub(r"[^a-z0-9' ]", "", str(t).lower()).strip() for t in extra][:10]
            _save(cache_path, {"date": today, "topics": extra})
        except Exception as e:
            print("  (smart topics skipped: %s)" % e)
            extra = []
    out, seen = [], set()
    for t in (extra or [])[:6] + base + seed:   # Gemini ideas first, then ours, then the seed list
        k = t.lower()
        if t and k not in seen:
            seen.add(k)
            out.append(t)
    return out[:n]


# ---------------------------------------------------------------- 2) hard filter
def hard_filter(r, max_seconds=MAX_SECONDS):
    """Return a reason string if the video is noise, else None."""
    title, desc = r.get("title", ""), r.get("description", "")
    text = title + " " + " ".join(r.get("tags") or [])
    extra = clients.info().get("trend_block") or []
    if BLOCK.search(title):
        return "blocked word"
    if extra and re.search(r"\b(" + "|".join(map(re.escape, extra)) + r")\b", text, re.I):
        return "client block word"
    if REGION_TAGS.search(title + " " + desc[:300]) or any(f in title for f in REGION_FLAGS):
        return "regional"
    if NEWS_CHANNEL.search(r.get("channel", "")):
        return "news channel"
    if r.get("duration_sec") and r["duration_sec"] > max_seconds:
        return "too long"
    return None


# ---------------------------------------------------------------- 3) fit score
def _keyword_fit(r):
    """Fallback when Gemini can't be reached: secret/why words + passenger words + aviation words."""
    t = (r.get("title", "") + " " + r.get("description", "")[:150]).lower()
    if not _is_aviation():     # other clients: their own topic words
        try:
            import content_profile
            on = content_profile.matcher()(r.get("title", ""), r.get("description", "")[:150])
        except Exception:  # noqa
            on = True
        s = (6 if on else 2) + (2 if re.search(FIT_WORDS[3], t) else 0) - (3 if NEGATIVE.search(t) else 0)
        return max(0, min(10, s))
    hits = {w: bool(re.search(rx, t)) for w, rx in FIT_WORDS.items()}
    s = 2 + sum(w for w, h in hits.items() if h)
    if not (hits[1] or hits[2]):
        s = min(s, 3)                       # not about planes at all
    if NEGATIVE.search(t):
        s -= 3
    return max(0, min(10, s))


def score_fit(results):
    """Adds fit (0-10), fit_why, angle (our hook), repeat (bool) to every result. Cached per video."""
    cache_path = os.path.join(_dir(), ".fit_cache_v2.json")
    cache = _load(cache_path, {})
    # scores are only valid for the brief they were made with - a changed brief starts a fresh cache
    import hashlib
    bh = hashlib.md5(brief().encode("utf-8")).hexdigest()[:10]
    if cache.get("_brief") != bh:
        cache = {"_brief": bh}
    todo = [r for r in results if r["video_id"] not in cache]
    if todo and gemini_ok():
        done = done_titles()
        system = (brief() + "\n\nOur videos already made (an idea that is basically the same as one of these "
                  "is a repeat):\n" + "\n".join("- " + d for d in done[:60]))
        for i in range(0, len(todo), 20):
            batch = todo[i:i + 20]
            items = [{"i": k, "title": r["title"][:140], "desc": _clean_title(r.get("description", ""))[:140],
                      "seconds": r.get("duration_sec")} for k, r in enumerate(batch)]
            prompt = ("Rate each video for OUR page. For each return: i, title_start (its first 4 words, to "
                      "prove you matched the right video), fit (0-10 by the guide), why (max 8 words, about THIS "
                      "video), same_as (copy the title of OUR video that has the same core idea - e.g. both about "
                      "fuel dumping, the cabin/emergency door, the crew bed, the window triangle, brake tests, "
                      "bird/chicken tests, ear pressure - else empty string), "
                      "angle (OUR hook for an AI-made version, max 12 words, in our style - "
                      "a contradiction or open question; empty if fit < 5).\n"
                      "Return JSON: {\"videos\": [{\"i\":0,\"fit\":7,\"why\":\"..\",\"repeat\":false,\"angle\":\"..\"}]}\n\n"
                      + json.dumps(items, ensure_ascii=False))
            try:
                ans = gemini.generate(prompt, system=system, json_mode=True, temperature=0.2, timeout=90) or {}
                for a in ans.get("videos", []):
                    k = a.get("i")
                    if isinstance(k, int) and 0 <= k < len(batch):
                        start = str(a.get("title_start", "")).lower().split()[:2]
                        if start and not all(w in batch[k]["title"].lower() for w in start):
                            continue            # Gemini mixed up the rows - leave it for the next run
                        same = str(a.get("same_as") or "").strip()
                        cache[batch[k]["video_id"]] = {
                            "fit": max(0, min(10, int(round(float(a.get("fit", 0)))))),
                            "why": str(a.get("why", ""))[:80], "repeat": bool(same), "same_as": same[:80],
                            "angle": str(a.get("angle", ""))[:120], "by": "gemini"}
            except Exception as e:
                print("  (Gemini fit scoring skipped for %d videos: %s)" % (len(batch), e))
                break
        _save(cache_path, cache)
    for r in results:
        c = cache.get(r["video_id"]) or {"fit": _keyword_fit(r), "why": "keyword rule", "repeat": False,
                                         "angle": "", "by": "keywords"}
        r["fit"], r["fit_why"], r["repeat"], r["angle"], r["fit_by"] = (
            c["fit"], c.get("why", ""), c.get("repeat", False), c.get("angle", ""), c.get("by", ""))
        r["same_as"] = c.get("same_as", "")
    return results


# ---------------------------------------------------------------- 4) smart score
def smart_score(r):
    x = r.get("outlier_raw") or r.get("outlier_x") or 1
    xs = math.log2(1 + min(max(x, 0), 300))                     # 1x -> 1, 15x -> 4, 100x -> 6.7
    vpd = max(r.get("views_per_day") or 0, 1)
    speed = 0.75 + 0.25 * max(0.0, min(3.0, math.log10(vpd / 1000) + 1))   # 100/day 0.75 .. 100K/day 1.5
    fit = (r.get("fit", 5) / 10) ** 1.5
    small = 1.15 if (r.get("channel_subscribers") or 0) and r["channel_subscribers"] < 100_000 else 1.0
    rep = 0.3 if r.get("repeat") else 1.0
    if r.get("new_channel"):
        xs = min(xs, math.log2(21))
    return round(10 * xs * speed * fit * small * rep, 1)


# ---------------------------------------------------------------- 5) bank + competitors
def _competitor_candidates():
    rep = _load(os.path.join(clients.folder(), "competitors", "latest_report.json"), {})
    out = []
    for o in rep.get("outliers", []):
        if not o.get("id"):
            continue
        pub = (o.get("published") or "")[:10]
        try:
            age = max((datetime.now() - datetime.strptime(pub, "%Y-%m-%d")).days, 0.5)
        except ValueError:
            age = 7
        out.append({"video_id": o["id"], "title": o.get("title", ""), "channel": o.get("channel", ""),
                    "channel_id": "", "topic": "competitor", "url": o.get("url", ""), "thumbnail":
                    "https://i.ytimg.com/vi/%s/hqdefault.jpg" % o["id"], "published": pub,
                    "age_days": round(age, 1), "duration_sec": o.get("duration") or 0,
                    "views": int(o.get("views") or 0), "views_per_day": int(o.get("per_day") or 0),
                    "likes": int(o.get("likes") or 0), "comments": int(o.get("comments") or 0),
                    "engagement_pct": round((int(o.get("likes") or 0) + int(o.get("comments") or 0)) /
                                            max(int(o.get("views") or 1), 1) * 100, 2),
                    "channel_subscribers": None, "outlier_x": o.get("x"), "outlier_raw": o.get("x"),
                    "new_channel": False, "tags": [], "description": "", "source": "competitor"})
    return out


def update_bank(results):
    path = os.path.join(_dir(), "bank.json")
    bank = _load(path, {})
    today = datetime.now().strftime("%Y-%m-%d")
    for r in results:
        old = bank.get(r["video_id"], {})
        bank[r["video_id"]] = dict(r, first_seen=old.get("first_seen", today), last_seen=today)
    cutoff = (datetime.now() - timedelta(days=BANK_DAYS)).strftime("%Y-%m-%d")
    bank = {k: v for k, v in bank.items() if (v.get("published") or today) >= cutoff}
    _save(path, bank)
    return bank


# ---------------------------------------------------------------- main entry
def enrich(results, top=25, use_bank=True, use_competitors=True, max_seconds=MAX_SECONDS):
    """Filter + fit-score + rank. Returns the top list (best smart_score first)."""
    today = datetime.now().strftime("%Y-%m-%d")
    for r in results:
        r.setdefault("source", "search")
    pool = {r["video_id"]: r for r in results}
    if use_competitors:
        for c in _competitor_candidates():
            pool.setdefault(c["video_id"], c)
    sigs = None
    try:                                     # all the app's other trend data (signal_boost.py, 2 Nov 2026)
        import signal_boost
        sigs = signal_boost.gather()
        for c in signal_boost.live_candidates(sigs):
            pool.setdefault(c["video_id"], c)
    except Exception as e:
        print("  (signal boost off: %s)" % str(e)[:100])

    kept, dropped = [], {}
    for r in pool.values():
        why = hard_filter(r, max_seconds)
        if why:
            dropped[why] = dropped.get(why, 0) + 1
        else:
            kept.append(r)
    if dropped:
        print("  filtered out: " + ", ".join("%d %s" % (n, k) for k, n in sorted(dropped.items(), key=lambda x: -x[1])))

    bank = update_bank([r for r in kept if r.get("source") == "search"])
    if use_bank:
        ids = {r["video_id"] for r in kept}
        for vid, b in bank.items():
            if vid not in ids and not hard_filter(b, max_seconds):
                kept.append(dict(b, source="bank"))

    score_fit(kept)          # cached per video: only new videos go to Gemini
    for r in kept:
        r["smart_score"] = smart_score(r)
        if sigs is not None:
            signal_boost.boost(r, sigs)
    if sigs is not None:
        print("  signals used: %d live speeds, %d breakout words, %d rising searches, %d hot Reels -> %d ideas boosted"
              % (len(sigs.get("live_all", {})), len(sigs.get("terms", [])), len(sigs.get("searches", [])),
                 len(sigs.get("ig", [])), sum(1 for r in kept if r.get("signals"))))

    kept.sort(key=lambda r: r["smart_score"], reverse=True)
    good = [r for r in kept if r.get("fit", 0) >= MIN_FIT]
    out = good if len(good) >= min(top, 10) else kept
    by = "Gemini" if any(r.get("fit_by") == "gemini" for r in out) else "keyword rule (no Gemini key)"
    print("  ranked %d videos (fit by %s, %d from the 30-day bank)" %
          (len(out), by, sum(1 for r in out if r.get("source") == "bank")))
    return out[:top]
