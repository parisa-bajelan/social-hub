# -*- coding: utf-8 -*-
"""
Ad Research (5 Nov 2026) - which ads and videos work for an agency client (first used for Agentica).
Page: /ads/<client>/<key>    API: /api/<client>/<key>/ads/...
  1. Watch list scan   - Business Discovery on public Business/Creator accounts worldwide.
                         Meta gives no views for other accounts, so the score is
                         engagement (likes + comments) / that account's median of its last 25 posts.
  2. Winning ads       - Meta Ad Library API (ads_archive). Commercial ads only come back if they reached the EU.
                         An ad still running after 60+ days = "likely winner" (nobody pays 2 months for a loser).
  3. From Claude       - findings Claude adds by hand (Ad Library website checks for Oman/Gulf, vidIQ searches).
  4. AI read           - Gemini reads a caption/ad text: hook, format, offer, CTA.
Files: clients/<name>/ad_research/watch.json, scan_last.json, library_last.json, manual.json
Standard library only. If the client has no Facebook connection yet, the main client's one is used for reading.
"""
import json, os, re, statistics, sys, threading, time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients

GRAPH = "https://graph.facebook.com/v26.0"
PAGE_FILE = os.path.join(HERE, "ads_page.html")
WIN_DAYS = 60
OUTLIER_X = 3.0
EU = ["DE", "FR", "NL", "IT", "ES", "BE", "IE", "SE", "PL", "AT", "DK", "PT"]
BD_FIELDS = ("business_discovery.username(%s){username,name,followers_count,media_count,"
             "media.limit(25){caption,like_count,comments_count,media_type,media_product_type,timestamp,permalink,media_url,thumbnail_url}}")
LIB_FIELDS = ("id,page_id,page_name,ad_creative_bodies,ad_creative_link_titles,ad_creative_link_captions,"
              "ad_delivery_start_time,ad_delivery_stop_time,ad_snapshot_url,publisher_platforms,languages")

# Global marketing / agency / creator-education accounts (Business or Creator accounts). Edit on the page.
DEFAULT_WATCH = ["metaforbusiness", "hubspot", "neilpatel", "garyvee", "later", "buffer", "canva",
                 "robertmckeaveney", "bina.au_", "chartrecar", "just_sfurti", "b.socialgroup.lb"]
DEFAULT_TERMS = ["website design", "web design agency", "SEO services", "social media marketing agency",
                 "UGC ads", "content creation agency"]

_lock = threading.Lock()
JOB = {"running": False, "what": "", "done": 0, "total": 0, "error": ""}


# ---------------------------------------------------------------- files
def _dir(client):
    p = os.path.join(clients.folder(client), "ad_research")
    os.makedirs(p, exist_ok=True)
    return p


def _read(client, name, default):
    try:
        with open(os.path.join(_dir(client), name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(client, name, data):
    p = os.path.join(_dir(client), name)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- Facebook connection
def _fb(client):
    """The client's own Facebook connection, or the main client's one (reading public data only)."""
    for n in [client, clients.DEFAULT] + clients.names():
        p = os.path.join(clients.folder(n), "facebook_token.json")
        if os.path.exists(p):
            try:
                t = json.load(open(p, encoding="utf-8"))
            except ValueError:
                continue
            if t.get("user_token"):
                t["_from"] = n
                return t
    raise RuntimeError("No Facebook connection yet. Run 32_connect_facebook.bat (Settings > Connect Facebook) first.")


def _http(url, params, timeout=60):
    import urllib.parse, urllib.request, urllib.error
    url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            err = json.loads(raw).get("error", {})
            raw = "%s (code %s%s)" % (err.get("message", raw), err.get("code"),
                                      ", sub %s" % err["error_subcode"] if err.get("error_subcode") else "")
        except Exception:  # noqa
            pass
        raise RuntimeError("Meta said: " + raw[:400])


# ---------------------------------------------------------------- watch list
def _clean(u):
    u = (u or "").strip().rstrip("/")
    if "instagram.com/" in u:
        u = u.split("instagram.com/")[1].split("/")[0].split("?")[0]
    return re.sub(r"[^a-z0-9._]", "", u.lstrip("@").lower())[:30]


def watch(client):
    w = _read(client, "watch.json", None)
    if w is None:
        w = list(DEFAULT_WATCH)
        _write(client, "watch.json", w)
    return w


def watch_set(client, names):
    lst = []
    for n in names or []:
        c = _clean(n)
        if c and c not in lst:
            lst.append(c)
    _write(client, "watch.json", lst[:60])
    return lst[:60]


# ---------------------------------------------------------------- simple pattern tags (no AI needed)
TAGS = [
    ("comment-to-get", r"\bcomment\b[^.\n]{0,25}\b(and|&|to)\b|\bcomment\s+[\"'“]?[A-Z]{2,}|\bdm me\b|\bdm [\"'“]?[A-Z]{2,}"),
    ("comparison", r"\bvs\.?\b|\bversus\b|\bbefore\b.{0,40}\bafter\b|\bsmall\b.{0,20}\b\$?1m\b|\btwo (people|businesses|brands)\b|\bwhich (one|video)\b"),
    ("list / tips", r"\b\d{1,2}\s+(ways|tips|tools|mistakes|steps|reasons|secrets|ideas)\b"),
    ("AI / tools", r"\b(ai|chatgpt|gemini|claude|canva|capcut|midjourney|automation|agent)\b"),
    ("case study / results", r"\b(case study|results?|clients?|revenue|sales|roi|grew|growth|\d+k|\d+%)\b"),
    ("free offer", r"\bfree\b|\bgiveaway\b|\btemplate\b|\bchecklist\b|\bguide\b|\baudit\b"),
    ("question hook", r"^[^\n]{0,80}\?"),
]


def tags(text):
    t = (text or "")
    out = [name for name, rx in TAGS if re.search(rx, t, re.I | re.M)]
    return out


def _hook(text):
    t = re.sub(r"\s+", " ", (text or "").strip())
    m = re.split(r"(?<=[.!?])\s|\n", t, maxsplit=1)
    return (m[0] if m else t)[:140]


# ---------------------------------------------------------------- 1. scan the watch list
def _scan_one(t, user):
    r = _http("%s/%s" % (GRAPH, t["ig_business_id"]), {"fields": BD_FIELDS % user, "access_token": t["user_token"]})
    bd = r.get("business_discovery", {})
    media = bd.get("media", {}).get("data", [])
    eng = [(m.get("like_count") or 0) + (m.get("comments_count") or 0) for m in media]
    med = statistics.median(eng) if eng else 0
    rows = []
    for m, e in zip(media, eng):
        x = round(e / med, 1) if med else 0
        cap = m.get("caption") or ""
        rows.append({"account": bd.get("username") or user, "followers": bd.get("followers_count"),
                     "date": (m.get("timestamp") or "")[:10], "type": m.get("media_product_type") or m.get("media_type"),
                     "likes": m.get("like_count"), "comments": m.get("comments_count"), "engagement": e,
                     "median": med, "x": x, "hook": _hook(cap), "caption": cap[:1200], "tags": tags(cap),
                     "url": m.get("permalink"), "thumb": m.get("thumbnail_url") or (m.get("media_url") if m.get("media_type") == "IMAGE" else ""),
                     "video_url": m.get("media_url") if m.get("media_type") == "VIDEO" else ""})
    return rows


def _scan_worker(client):
    try:
        t = _fb(client)
        if not t.get("ig_business_id"):
            raise RuntimeError("The Facebook connection has no Instagram business account. Run 32_connect_facebook.bat again.")
        users = watch(client)
        JOB.update(total=len(users), done=0)
        posts, problems = [], []
        for u in users:
            try:
                posts.extend(_scan_one(t, u))
            except Exception as e:  # noqa - one bad account must not stop the rest
                problems.append({"account": u, "error": str(e)[:200]})
            JOB["done"] += 1
            time.sleep(0.4)
        posts.sort(key=lambda p: (p["x"], p["engagement"]), reverse=True)
        top = [p for p in posts if p["x"] >= OUTLIER_X]
        patterns = {}
        for p in top:
            for tg in p["tags"] or ["other"]:
                patterns[tg] = patterns.get(tg, 0) + 1
        _write(client, "scan_last.json", {"when": _now(), "accounts": len(users), "posts": len(posts),
                                          "outliers": top[:80], "all_top": posts[:150],
                                          "patterns": sorted(patterns.items(), key=lambda kv: -kv[1]),
                                          "problems": problems, "token_from": t.get("_from")})
    except Exception as e:  # noqa
        JOB["error"] = str(e)[:300]
    finally:
        JOB["running"] = False


def start_scan(client):
    with _lock:
        if JOB["running"]:
            return {"error": "A scan is already running (%s) - wait for it." % JOB["what"]}
        JOB.update(running=True, what="watch list", done=0, total=0, error="")
    threading.Thread(target=_scan_worker, args=(client,), daemon=True).start()
    return {"ok": True}


# ---------------------------------------------------------------- 2. Meta Ad Library API
def _days(start, stop=None):
    try:
        a = datetime.fromisoformat(start[:10])
        b = datetime.fromisoformat(stop[:10]) if stop else datetime.now()
        return max(0, (b - a).days)
    except (TypeError, ValueError):
        return None


def library(client, terms=None, countries=None, limit_per_term=50):
    t = _fb(client)
    terms = [s.strip() for s in (terms or DEFAULT_TERMS) if s.strip()][:8]
    countries = [c for c in (countries or EU) if re.fullmatch(r"[A-Z]{2}", c)][:20]
    ads, seen, problems = [], set(), []
    for term in terms:
        try:
            r = _http(GRAPH + "/ads_archive", {
                "search_terms": term, "ad_type": "ALL", "ad_active_status": "ACTIVE",
                "ad_reached_countries": json.dumps(countries), "fields": LIB_FIELDS,
                "limit": limit_per_term, "access_token": t["user_token"]})
        except RuntimeError as e:
            msg = str(e)
            if "2332002" in msg or "identity" in msg.lower() or "permission" in msg.lower() or "(code 10" in msg:
                raise RuntimeError("Meta hasn't opened the Ad Library API for this account yet. Go to "
                                   "facebook.com/ads/library/api, press 'Get started' and confirm your identity, "
                                   "then try again. (%s)" % msg[:160])
            problems.append({"term": term, "error": msg[:200]})
            continue
        for a in r.get("data", []):
            if a.get("id") in seen:
                continue
            seen.add(a.get("id"))
            body = " ".join(a.get("ad_creative_bodies") or [])
            d = _days(a.get("ad_delivery_start_time"), a.get("ad_delivery_stop_time"))
            ads.append({"id": a.get("id"), "page": a.get("page_name"), "term": term,
                        "start": (a.get("ad_delivery_start_time") or "")[:10], "days": d,
                        "winner": bool(d is not None and d >= WIN_DAYS),
                        "title": " / ".join(a.get("ad_creative_link_titles") or [])[:200],
                        "text": body[:1500], "hook": _hook(body), "tags": tags(body),
                        "platforms": a.get("publisher_platforms") or [], "snapshot": a.get("ad_snapshot_url")})
    ads.sort(key=lambda x: (x["winner"], x["days"] or 0), reverse=True)
    res = {"when": _now(), "terms": terms, "countries": countries, "ads": ads, "problems": problems,
           "winners": sum(1 for a in ads if a["winner"])}
    _write(client, "library_last.json", res)
    return res


# ---------------------------------------------------------------- 3. findings added by Claude
def manual(client):
    return _read(client, "manual.json", {"checks": []})


def add_manual(client, check):
    """check = {source, where, query, notes, ads:[{page, started, days, hook, offer, format, cta, url}]}"""
    d = manual(client)
    check = dict(check or {})
    check.setdefault("when", _now())
    d["checks"].insert(0, check)
    d["checks"] = d["checks"][:60]
    _write(client, "manual.json", d)
    return check


# ---------------------------------------------------------------- 4. AI read + save as idea
def ai_read(text, kind="post"):
    import gemini
    if not gemini.available():
        raise RuntimeError("No Gemini key yet - run 37_set_gemini_key.bat.")
    prompt = ("You analyse marketing %s for a small digital agency (websites, SEO, content, ads). "
              "Read this text and answer as JSON with keys: hook (the opening line idea, max 15 words), "
              "format (e.g. comparison, before/after, talking head tip, case study, list, demo), offer (what is promised), "
              "cta (what the viewer is asked to do), why_it_works (one sentence), our_version (one sentence: how Agentica "
              "could make its OWN version without copying).\n\nTEXT:\n%s" % (kind, (text or "")[:3000]))
    return gemini.generate(prompt, json_mode=True, temperature=0.3, max_tokens=800, timeout=90)


def save_idea(client, item):
    import radar
    title = (item.get("hook") or item.get("title") or "Ad idea").strip()[:200]
    url = item.get("url") or item.get("snapshot") or ""
    angle = ("Ad Research: %s from %s (%s). Make our own version for %s - same idea, our offer and style, do not copy."
             % ("winning ad running %s days" % item.get("days") if item.get("days") else "%sx their usual engagement" % item.get("x", "?"),
                item.get("account") or item.get("page") or "?", url, clients.info(client)["display_name"]))
    idea = radar.add_idea({"title": title, "niche": clients.info(client).get("niche", ""),
                           "sources": [{"title": title, "url": url, "domain": "instagram.com" if "instagram" in url else "facebook.com"}]},
                          "reel", client=client, angle=angle)
    return {"id": idea["id"], "title": idea["title"]}


# ---------------------------------------------------------------- web routes
def handle(h, method, seg, q, ok):
    if method == "GET" and len(seg) == 3 and seg[0] == "ads":
        if not ok(seg[1], seg[2]):
            h.send(404, "Not found")
            return True
        try:
            with open(PAGE_FILE, encoding="utf-8") as f:
                page = f.read()
        except OSError:
            h.send(500, "ads_page.html is missing")
            return True
        name = str(clients.info(seg[1])["display_name"]).replace("&", "&amp;").replace("<", "&lt;")
        h.send(200, page.replace("__NAME__", name))
        return True
    if not (len(seg) >= 5 and seg[0] == "api" and seg[3] == "ads"):
        return False
    client, act = seg[1], seg[4:]
    if not ok(client, seg[2]):
        h.send(404, "Not found")
        return True
    try:
        if method == "GET":
            if act == ["state"]:
                return _js(h, 200, {"client": clients.info(client)["display_name"], "watch": watch(client),
                                    "scan": _read(client, "scan_last.json", {}), "library": _read(client, "library_last.json", {}),
                                    "manual": manual(client), "job": JOB, "terms": DEFAULT_TERMS, "eu": EU,
                                    "win_days": WIN_DAYS, "outlier_x": OUTLIER_X})
            if act == ["job"]:
                return _js(h, 200, JOB)
        if method == "POST":
            b = h.body_json() or {}
            if act == ["watch"]:
                return _js(h, 200, {"watch": watch_set(client, b.get("watch") or [])})
            if act == ["scan"]:
                r = start_scan(client)
                return _js(h, 409 if r.get("error") else 200, r)
            if act == ["library"]:
                terms = b.get("terms") or DEFAULT_TERMS
                if isinstance(terms, str):
                    terms = [s for s in terms.split(",")]
                return _js(h, 200, library(client, terms, b.get("countries") or EU))
            if act == ["read"]:
                return _js(h, 200, {"read": ai_read(b.get("text", ""), b.get("kind", "post"))})
            if act == ["idea"]:
                return _js(h, 200, save_idea(client, b))
            if act == ["manual"]:
                return _js(h, 200, {"check": add_manual(client, b)})
    except RuntimeError as e:
        return _js(h, 400, {"error": str(e)})
    except Exception as e:  # noqa
        return _js(h, 500, {"error": "%s: %s" % (type(e).__name__, str(e)[:200])})
    h.send(404, "Not found")
    return True


def _js(h, code, obj):
    h.js(code, obj)
    return True


# ---------------------------------------------------------------- command line (for Claude / .bat)
if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa
        pass
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    c = clients.current()
    if cmd == "scan":
        JOB["running"] = True
        _scan_worker(c)
        d = _read(c, "scan_last.json", {})
        print(JOB["error"] or "Scanned %s accounts, %s posts, %d outliers." % (d.get("accounts"), d.get("posts"), len(d.get("outliers", []))))
        for p in d.get("outliers", [])[:15]:
            print("  %4.1fx  @%-20s %s  %s" % (p["x"], p["account"], p["hook"][:70], p["url"]))
    elif cmd == "library":
        r = library(c, sys.argv[2].split(",") if len(sys.argv) > 2 else None)
        print("%d ads, %d running %d+ days" % (len(r["ads"]), r["winners"], WIN_DAYS))
        for a in r["ads"][:20]:
            print("  %s %4s days  %-25s %s" % ("WIN" if a["winner"] else "   ", a["days"], (a["page"] or "")[:25], a["hook"][:70]))
    elif cmd == "add_manual":
        print(add_manual(c, json.load(open(sys.argv[2], encoding="utf-8"))).get("when"))
    else:
        print("ad_research.py scan | library [term1,term2] | add_manual file.json   (client from AVD_CLIENT)")
