# Content Radar - "Discover what's happening. Know what to post."
# Finds recent, source-linked stories for a niche and a country, says honestly how fast they are
# growing (only from real counts), and turns a chosen story into a content idea that Claude writes
# (through the connector, or directly with an Anthropic API key) and that can be planned in a calendar.
# Only Python's standard library is used.
#
# Data sources
#   GDELT DOC 2.0 API (free, open; max 1 request per 5 s)  - news articles + volume per country
#   YouTube Data API (your key in app_settings.json)        - fast-growing Shorts per country (via trend_finder)
import hashlib, json, math, os, re, sys, threading, time, urllib.error, urllib.parse, urllib.request, uuid
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients

CACHE_DIR = os.path.join(HERE, "radar_cache")
NICHES_FILE = os.path.join(HERE, "radar_niches.json")
COUNTRIES_FILE = os.path.join(HERE, "radar_static", "countries.json")
GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"
UA = "Mozilla/5.0 (ContentRadar; +https://www.instagram.com/aviationdaily.facts/)"


class RadarError(RuntimeError):
    pass


# ============================================================================ niches & countries
DEFAULT_NICHES = {
    "aviation": {
        "label": "Aviation",
        "words": ["airline", "airlines", "airport", "airports", "aviation", "aircraft", "airplane", "plane", "planes",
                  "jet", "jets", "pilot", "pilots", "flight", "flights", "airbus", "boeing", "embraer", "cabin",
                  "runway", "airspace", "carrier", "flydubai", "emirates", "etihad", "qatar airways", "oman air",
                  "salamair", "a320", "a350", "a380", "737", "777", "787", "helicopter", "drone", "faa", "easa", "iata",
                  "طيران", "مطار", "طائرة", "رحلة", "رحلات", "الطيران"],
        "gdelt": "(airline OR airport OR aviation OR aircraft OR airplane OR pilot OR flight OR airbus OR boeing)",
        "youtube": ["aviation", "airplane"],
        # war / attack news is left out (Parisa's choice, 24 Oct). Military aviation history and accidents stay.
        "exclude": ["attack", "attacks", "attacked", "airstrike", "airstrikes", "strike on", "strikes on", "missile",
                    "missiles", "troops", "war in", "war with", "at war", "civil war",
                    "war zone", "warzone", "wartime", "warplanes", "bombing",
                    "bombed", "shot down", "intercept", "intercepts", "intercepted", "air defense", "air defenses",
                    "air defence", "hostage", "terror", "terrorist", "militant", "militants", "houthi", "houthis",
                    "assault", "drone attack", "drone strike", "military exercise", "joint exercise",
                    "هجوم", "قصف", "صاروخ", "صواريخ", "قتلى", "مقتل", "حرب", "غارة", "غارات", "اعتراض", "مسيرة", "مسيرات"],
    },
    "travel": {
        "label": "Travel & tourism",
        "words": ["travel", "tourism", "tourist", "tourists", "hotel", "hotels", "resort", "visa", "holiday",
                  "vacation", "destination", "cruise", "trip", "سياحة", "سياح", "فندق"],
        "gdelt": "(travel OR tourism OR tourist OR hotel OR resort OR visa OR holiday)",
        "youtube": ["travel vlog", "travel tips"],
    },
    "landscaping": {
        "label": "Landscaping & gardens",
        "words": ["garden", "gardens", "gardening", "landscape", "landscaping", "landscaped", "park", "parks", "greenery",
                  "trees", "tree", "plants", "irrigation", "lawn", "outdoor", "villa", "green", "afforestation",
                  "حديقة", "حدائق", "تشجير", "زراعة"],
        "gdelt": "(garden OR gardening OR landscaping OR landscape OR park OR greenery OR irrigation OR afforestation)",
        "youtube": ["landscape design", "garden makeover"],
    },
    "food": {
        "label": "Food & restaurants",
        "words": ["food", "restaurant", "restaurants", "chef", "cafe", "coffee", "dish", "cuisine", "recipe", "dining",
                  "مطعم", "طعام", "قهوة"],
        "gdelt": "(restaurant OR food OR chef OR cafe OR cuisine OR dining)",
        "youtube": ["food review", "street food"],
    },
    "real-estate": {
        "label": "Real estate",
        "words": ["property", "properties", "real estate", "housing", "apartment", "apartments", "villa", "villas",
                  "rent", "rents", "mortgage", "developer", "tower", "عقار", "عقارات", "سكن"],
        "gdelt": "(property OR \"real estate\" OR housing OR apartment OR villa OR mortgage)",
        "youtube": ["real estate", "property tour"],
    },
    "beauty": {
        "label": "Beauty & skincare",
        "words": ["skincare", "skin", "beauty", "cosmetics", "makeup", "serum", "sunscreen", "dermatologist",
                  "fragrance", "perfume", "تجميل", "بشرة"],
        "gdelt": "(skincare OR beauty OR cosmetics OR makeup OR sunscreen OR dermatologist OR perfume)",
        "youtube": ["skincare", "skincare routine"],
    },
    "cars": {
        "label": "Cars",
        "words": ["car", "cars", "vehicle", "vehicles", "ev", "electric vehicle", "motor", "automaker", "suv",
                  "toyota", "nissan", "tesla", "byd", "سيارة", "سيارات"],
        "gdelt": "(car OR cars OR vehicle OR automaker OR SUV OR \"electric vehicle\")",
        "youtube": ["car review", "used car"],
    },
    "tech-ai": {
        "label": "Tech & AI",
        "words": ["ai", "artificial intelligence", "tech", "technology", "app", "apps", "startup", "chip", "robot",
                  "software", "openai", "google", "apple", "microsoft", "anthropic", "الذكاء الاصطناعي", "تقنية"],
        "gdelt": "(\"artificial intelligence\" OR technology OR startup OR software OR robot OR smartphone)",
        "youtube": ["ai tools", "tech news"],
    },
    "fitness": {
        "label": "Fitness & health",
        "words": ["fitness", "gym", "workout", "exercise", "marathon", "running", "health", "nutrition", "diet",
                  "رياضة", "لياقة"],
        "gdelt": "(fitness OR gym OR workout OR exercise OR marathon OR nutrition)",
        "youtube": ["workout", "fitness tips"],
    },
}

# extra place words so local stories are found (city names are often used instead of the country)
PLACE_WORDS = {
    "OM": ["Muscat", "Salalah", "Sohar", "Duqm", "Nizwa", "Omani"],
    "AE": ["Dubai", "\"Abu Dhabi\"", "Sharjah", "UAE", "Emirati"],
    "SA": ["Riyadh", "Jeddah", "Saudi", "NEOM"],
    "QA": ["Doha", "Qatari"],
    "KW": ["Kuwaiti"],
    "BH": ["Manama", "Bahraini"],
    "IR": ["Tehran", "Iranian"],
    "IN": ["Delhi", "Mumbai", "Indian"],
    "PK": ["Karachi", "Lahore", "Pakistani"],
    "EG": ["Cairo", "Egyptian"],
    "GB": ["London", "British", "UK"],
    "US": ["USA", "American", "FAA"],
    "TR": ["Istanbul", "Turkish"],
    "DE": ["Berlin", "Frankfurt", "German"],
    "FR": ["Paris", "French"],
}


def niches():
    d = dict(DEFAULT_NICHES)
    try:
        with open(NICHES_FILE, encoding="utf-8") as f:
            d.update(json.load(f))           # your own niches / changes win
    except (OSError, ValueError):
        pass
    return d


_countries = None


def countries():
    """[{code, name, gdelt}] - from radar_static/countries.json (made from Natural Earth / ISO 3166)."""
    global _countries
    if _countries is None:
        with open(COUNTRIES_FILE, encoding="utf-8") as f:
            _countries = json.load(f)
    return _countries


def country(code):
    code = (code or "").upper()
    if code in ("", "WORLD", "WW"):
        return None
    for c in countries():
        if c["code"] == code:
            return c
    raise RadarError("Unknown country code '%s'." % code)


def _q(term):
    return term if term.startswith('"') or " " not in term else '"%s"' % term


# ============================================================================ GDELT (rate limit + cache)
_gdelt_lock = threading.Lock()
_last_call = [0.0]


def _cache_get(key, ttl):
    p = os.path.join(CACHE_DIR, hashlib.sha1(key.encode()).hexdigest() + ".json")
    try:
        if time.time() - os.path.getmtime(p) < ttl:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
    except (OSError, ValueError):
        pass
    return None


def _cache_put(key, value):
    _cache_put_path(os.path.join(CACHE_DIR, hashlib.sha1(key.encode()).hexdigest() + ".json"), value)


LOCK_FILE = os.path.join(CACHE_DIR, ".last_gdelt_call")   # shared by the page server and the Claude connector
GAP = 8.0                                                   # seconds between GDELT calls (GDELT asks for 5+)


def _wait_turn():
    """Wait until GDELT may be called again, across all processes on this computer/server."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    while True:
        try:
            last = os.path.getmtime(LOCK_FILE)
        except OSError:
            last = 0.0
        wait = GAP - (time.time() - max(last, _last_call[0]))
        if wait <= 0:
            break
        time.sleep(min(wait, GAP))
    _last_call[0] = time.time()
    with open(LOCK_FILE, "w") as f:
        f.write(str(_last_call[0]))


def _stale(url):
    p = os.path.join(CACHE_DIR, hashlib.sha1(url.encode()).hexdigest() + ".json")
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        data["_stale_minutes"] = int((time.time() - os.path.getmtime(p)) / 60)
        return data
    except (OSError, ValueError):
        return None


COOLDOWN_FILE = os.path.join(CACHE_DIR, ".gdelt_cooldown")
COOLDOWN = 15 * 60          # after GDELT says "too many requests", leave it alone for 15 minutes


def _cooling():
    try:
        return time.time() - os.path.getmtime(COOLDOWN_FILE) < COOLDOWN
    except OSError:
        return False


def _start_cooldown():
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(COOLDOWN_FILE, "w") as f:
            f.write(str(time.time()))
    except OSError:
        pass


def gdelt(params, ttl=1800):
    params = dict(params, format="json")
    url = GDELT + "?" + urllib.parse.urlencode(params)
    hit = _cache_get(url, ttl)
    if hit is not None:
        return hit
    if _cooling():                            # GDELT asked us to slow down recently: answer at once
        old = _stale(url)
        if old is not None:
            return old
        raise RadarError("GDELT asked us to slow down; it is skipped for a few minutes.")
    with _gdelt_lock:
        hit = _cache_get(url, ttl)
        if hit is not None:
            return hit
        problem = ""
        for attempt in range(3):
            _wait_turn()
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            try:
                with urllib.request.urlopen(req, timeout=40) as r:
                    text = r.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as e:
                problem = "HTTP %s" % e.code
                if e.code == 429:                           # too many requests: stop now, cool down
                    break
                if e.code >= 500:                           # server trouble: back off longer each time
                    if attempt < 2:
                        time.sleep(8 * (attempt + 1))
                    continue
                break
            except (urllib.error.URLError, TimeoutError) as e:
                problem = str(e)
                time.sleep(3)
                continue
            if text.lstrip().startswith("{"):
                try:
                    data = json.loads(text)
                except ValueError:
                    data = json.loads(re.sub(r"[\x00-\x1f]", " ", text))
                _cache_put(url, data)
                return data
            if "limit requests" in text:
                problem = "rate limit"
                break
            if not text.strip():
                _cache_put(url, {})
                return {}
            raise RadarError("The news source said: %s" % text.strip()[:200])
        if "429" in problem or "rate limit" in problem:
            _start_cooldown()
        old = _stale(url)                                    # better an older answer than none
        if old is not None:
            return old
        raise RadarError("The news source (GDELT) is busy right now (%s). Wait a minute and press Refresh." % problem)


def _ts(s):
    try:
        return datetime.strptime(s, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


# ============================================================================ topics
STOP = set("""a an the and or of to in on for with by at from as is are was were be been this that these those it its
into over after before about than more most new says say said will would could can may might has have had not no
but if up out amid via vs per their his her they them our we you your who what when where why how all any some
latest news update report reports week today year years day days first one two three time back off near says""".split())


def _tokens(title):
    words = re.findall(r"[a-z0-9؀-ۿ]+", title.lower())
    return {w for w in words if len(w) > 2 and w not in STOP}


ARABIC_PREFIX = r"(?:وال|بال|فال|كال|لل|ال|و|ب|ل|ف)?"


def _matcher(words):
    """Whole words only. Arabic words may carry a joined prefix (ال, و, ب, ل ...), e.g. المطار, والطيران,
    but a word hidden inside another word (مطار inside أمطار = 'rains') does not count."""
    latin = [re.escape(w.lower()) for w in words if not re.search(r"[\u0600-\u06ff]", w)]
    arabic = [re.escape(re.sub(r"^ال", "", w)) for w in words if re.search(r"[\u0600-\u06ff]", w)]
    parts = []
    if latin:
        parts.append(r"(?<![\w])(?:%s)(?![\w])" % "|".join(latin))
    if arabic:
        parts.append(r"(?<![\w])%s(?:%s)(?![\w])" % (ARABIC_PREFIX, "|".join(arabic)))
    return re.compile("|".join(parts) or r"(?!x)x", re.I | re.UNICODE)


SITE_WORDS = re.compile(r"(news|times|daily|post|herald|tribune|observer|gazette|journal|online|today|\.com|\.net|"
                        r"reuters|bloomberg|cnn|bbc|press|media|magazine|tv|radio)", re.I)


def _clean_title(t, domain=""):
    t = re.sub(r"\s+([,.:;!?%])", r"\1", t or "")
    m = re.search(r"\s+[-|]\s+([^-|]{2,40})$", t)        # " - Site Name" at the end, only if it looks like one
    if m:
        tail = m.group(1).strip()
        root = (domain or "").split(".")[-2] if "." in (domain or "") else ""
        if SITE_WORDS.search(tail) or (root and root.lower() in tail.lower().replace(" ", "")):
            t = t[:m.start()]
    t = t.replace(" ' ", "'").replace(" , ", ", ")
    return re.sub(r"\s{2,}", " ", t).strip()


# ============================================================================ RSS feeds (second source)
FEEDS_FILE = os.path.join(HERE, "radar_feeds.json")
FEED_STATUS = os.path.join(CACHE_DIR, "feed_status.json")
DEFAULT_FEEDS = {
    # niche feeds: everything in them is about the niche (no keyword filter needed)
    # checked on Parisa's PC 24 Oct 2026 with 32_check_news_feeds.bat (broken ones removed)
    "niche": {
        "aviation": ["https://simpleflying.com/feed/", "https://www.aerotime.aero/rss", "https://theaviationist.com/feed/",
                     "https://www.flightglobal.com/rss", "https://avitrader.com/feed/", "https://www.aircargonews.net/feed/",
                     "https://worldairlinenews.com/feed/", "https://www.airlinereporter.com/feed/",
                     "https://leehamnews.com/feed/", "https://asianaviation.com/feed/"],
        "travel": ["https://skift.com/feed/", "https://www.travelandtourworld.com/feed/"],
        "landscaping": ["https://www.gardenersworld.com/feed/", "https://www.lawnandlandscape.com/rss/"],
        "food": ["https://www.bonappetit.com/feed/rss"],
        "beauty": ["https://www.allure.com/feed/rss"],
        "fitness": ["https://www.menshealth.com/rss/all.xml/", "https://www.womenshealthmag.com/rss/all.xml/"],
        "real-estate": [],
        "cars": ["https://www.carscoops.com/feed/", "https://www.motor1.com/rss/news/all/"],
        "tech-ai": ["https://techcrunch.com/feed/", "https://www.theverge.com/rss/index.xml"],
    },
    # local news of a country: filtered by the niche's words
    "country": {
        "OM": ["https://alroya.om/rss/category/all"],
        "AE": ["https://www.khaleejtimes.com/stories.rss",
               "https://www.thenationalnews.com/arc/outboundfeeds/rss/?outputType=xml"],
        "SA": ["https://saudigazette.com.sa/rssFeed/74"],
        "QA": ["https://www.thepeninsulaqatar.com/rss"],
    },
    # regional news used for a nearby country: needs the niche's words AND the country's place names
    "regional": {
        "OM": ["https://www.khaleejtimes.com/stories.rss",
               "https://www.thenationalnews.com/arc/outboundfeeds/rss/?outputType=xml",
               "https://saudigazette.com.sa/rssFeed/74"],
        "BH": ["https://www.khaleejtimes.com/stories.rss", "https://saudigazette.com.sa/rssFeed/74"],
        "KW": ["https://www.khaleejtimes.com/stories.rss", "https://saudigazette.com.sa/rssFeed/74"],
    },
}
NS = {"atom": "http://www.w3.org/2005/Atom", "media": "http://search.yahoo.com/mrss/"}


def feeds():
    d = json.loads(json.dumps(DEFAULT_FEEDS))
    try:
        with open(FEEDS_FILE, encoding="utf-8") as f:
            mine = json.load(f)
        for kind in ("niche", "country", "regional"):
            for k, v in (mine.get(kind) or {}).items():
                d[kind][k] = list(dict.fromkeys(d[kind].get(k, []) + v))
        for url in mine.get("disabled") or []:
            for kind in ("niche", "country", "regional"):
                for k in d[kind]:
                    d[kind][k] = [u for u in d[kind][k] if u != url]
    except (OSError, ValueError):
        pass
    return d


def _feed_status():
    try:
        with open(FEED_STATUS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


_status_lock = threading.Lock()


def _set_status(url, ok, items=0, error=""):
    with _status_lock:
        st = _feed_status()
        st[url] = {"ok": ok, "items": items, "error": error[:200], "checked": time.time()}
        _cache_put_path(FEED_STATUS, st)


def _cache_put_path(path, value):
    """Save a cache file. Never fails the caller: a cache that can't be written (OneDrive busy,
    another program reading it) only means the next request asks the source again."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False)
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.2 * (attempt + 1))
        os.remove(tmp)
    except OSError:
        pass


def _parse_date(text):
    from email.utils import parsedate_to_datetime
    text = (text or "").strip()
    if not text:
        return None
    try:
        d = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        try:
            d = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def parse_feed(raw):
    """RSS 2.0 or Atom bytes -> [{title, url, when, image}]"""
    import html as _html
    import xml.etree.ElementTree as ET
    raw = re.sub(rb"^[^<]+", b"", raw.strip())               # stray bytes before <?xml
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        # many news sites publish slightly broken XML: bare "&", HTML entities, control characters
        txt = raw.decode("utf-8", errors="replace")
        txt = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", txt)
        txt = re.sub(r"&(?!(?:#\d+|#x[0-9a-fA-F]+|amp|lt|gt|quot|apos);)", "&amp;", txt)
        try:
            root = ET.fromstring(txt.encode("utf-8"))
        except ET.ParseError:
            return _parse_feed_loose(txt)
    out = []
    for it in root.iter("item"):
        title = _html.unescape(re.sub(r"<[^>]+>", "", it.findtext("title") or "")).strip()
        link = (it.findtext("link") or "").strip() or (it.findtext("guid") or "").strip()
        when = _parse_date(it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date"))
        img = ""
        for tag in ("{http://search.yahoo.com/mrss/}content", "{http://search.yahoo.com/mrss/}thumbnail", "enclosure"):
            e = it.find(tag)
            if e is not None and e.get("url"):
                img = e.get("url")
                break
        out.append({"title": title, "url": link, "when": when, "image": img})
    for it in root.iter("{http://www.w3.org/2005/Atom}entry"):
        title = _html.unescape(re.sub(r"<[^>]+>", "", it.findtext("atom:title", "", NS))).strip()
        link = ""
        for l in it.findall("atom:link", NS):
            if l.get("rel", "alternate") == "alternate":
                link = l.get("href", "")
                break
        when = _parse_date(it.findtext("atom:published", "", NS) or it.findtext("atom:updated", "", NS))
        out.append({"title": title, "url": link, "when": when, "image": ""})
    return [x for x in out if x["title"] and x["url"].startswith("http")]


def _parse_feed_loose(txt):
    """Last resort for badly broken feeds: read <item> blocks with regular expressions."""
    import html as _html
    out = []
    for block in re.findall(r"<item\b.*?</item>", txt, re.S | re.I):
        def tag(name):
            m = re.search(r"<%s\b[^>]*>(.*?)</%s>" % (name, name), block, re.S | re.I)
            v = m.group(1) if m else ""
            v = re.sub(r"^\s*<!\[CDATA\[(.*?)\]\]>\s*$", r"\1", v, flags=re.S)
            return _html.unescape(re.sub(r"<[^>]+>", "", v)).strip()
        out.append({"title": tag("title"), "url": tag("link") or tag("guid"), "when": _parse_date(tag("pubDate")), "image": ""})
    return [x for x in out if x["title"] and x["url"].startswith("http")]


def fetch_feed(url, ttl=1800, use_cache=True):
    if use_cache:
        hit = _cache_get("feed|" + url, ttl)
        if hit is not None:
            return [dict(x, when=_parse_date(x["when"])) for x in hit]
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/126.0 Safari/537.36 ContentRadar/1.0",
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.5"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read(5_000_000)
        items = parse_feed(raw)
        if not items:
            raise ValueError("no news items (the address may be a web page, not a feed)")
    except Exception as e:
        _set_status(url, False, error="%s: %s" % (type(e).__name__, e))
        raise
    _set_status(url, True, items=len(items))
    _cache_put("feed|" + url, [dict(x, when=x["when"].isoformat() if x["when"] else "") for x in items])
    return items


def _rss(niche, ctry):
    """Fetch the niche's feeds and the country's local feeds in parallel. Skips feeds that failed in the last 6 h."""
    from concurrent.futures import ThreadPoolExecutor
    f = feeds()
    jobs = [(u, "niche") for u in f["niche"].get(niche, [])]
    if ctry:
        jobs += [(u, "local") for u in f["country"].get(ctry["code"], [])]
        jobs += [(u, "regional") for u in f["regional"].get(ctry["code"], []) if (u, "local") not in jobs]
    st = _feed_status()
    jobs = [(u, k) for u, k in jobs if st.get(u, {}).get("ok", True) or time.time() - st[u]["checked"] > 6 * 3600]
    results, failed = [], 0

    def one(job):
        try:
            return job, fetch_feed(job[0])
        except Exception:
            return job, None
    with ThreadPoolExecutor(max_workers=6) as ex:
        for (url, kind), items in ex.map(one, jobs):
            if items is None:
                failed += 1
                continue
            dom = urllib.parse.urlparse(url).netloc.replace("www.", "")
            for x in items:
                results.append(dict(x, domain=urllib.parse.urlparse(x["url"]).netloc.replace("www.", "") or dom,
                                    kind=kind, feed=dom))
    return results, len(jobs), failed


NEIGHBOURS = {"OM": ["AE", "SA", "QA"], "AE": ["OM", "SA", "QA"], "SA": ["AE", "QA", "OM"], "QA": ["AE", "SA", "OM"],
              "BH": ["SA", "AE", "QA"], "KW": ["SA", "AE", "QA"]}


def _rss_country(code):
    """Local feeds of one country (used to fill in when a neighbour has few stories)."""
    from concurrent.futures import ThreadPoolExecutor
    urls = feeds()["country"].get(code, [])
    st = _feed_status()
    urls = [u for u in urls if st.get(u, {}).get("ok", True) or time.time() - st[u]["checked"] > 6 * 3600]

    def one(u):
        try:
            return [dict(x, domain=urllib.parse.urlparse(x["url"]).netloc.replace("www.", "")) for x in fetch_feed(u)]
        except Exception:
            return None
    out, failed = [], 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        for items in ex.map(one, urls):
            if items is None:
                failed += 1
            else:
                out += items
    return out, len(urls), failed


def check_feeds():
    """Test every feed now (no cache) and print a table. Run: python radar.py check-feeds"""
    f = feeds()
    rows = [(u, "niche:" + k) for k, us in f["niche"].items() for u in us]
    rows += [(u, "country:" + k) for k, us in f["country"].items() for u in us]
    rows += [(u, "regional:" + k) for k, us in f["regional"].items() for u in us if (u, "country:" + k) not in rows]
    rows = list(dict.fromkeys(rows))
    ok = 0
    for url, label in rows:
        try:
            items = fetch_feed(url, use_cache=False)
            newest = max((x["when"] for x in items if x["when"]), default=None)
            age = "%.0f h old" % ((datetime.now(timezone.utc) - newest).total_seconds() / 3600) if newest else "no dates"
            print("OK    %-16s %3d items, newest %-10s %s" % (label, len(items), age, url))
            ok += 1
        except Exception as e:
            print("FAIL  %-16s %s  (%s)" % (label, url, str(e)[:80]))
    print("\n%d of %d feeds work. Broken ones are skipped automatically and re-tried every 6 hours." % (ok, len(rows)))


# ============================================================================ GDELT: one broad query per niche
def _gdelt_articles(niche, hours):
    n = niches()[niche]
    span = "%dh" % hours if hours < 24 * 7 else "%dd" % (hours // 24)
    data = gdelt({"query": "%s sourcelang:english" % n["gdelt"], "mode": "artlist", "maxrecords": 250,
                  "timespan": span, "sort": "hybridrel"}, ttl=3600)
    return data.get("articles") or [], data.get("_stale_minutes", 0)


def topics(niche="aviation", country_code="OM", hours=72, limit=25):
    """Recent stories for a niche (and country), grouped, with honest growth numbers."""
    if niche not in niches():
        raise RadarError("Unknown niche '%s'." % niche)
    hours = max(24, min(int(hours), 24 * 7))
    ctry = country(country_code)
    key = "topics|%s|%s|%s|v6" % (niche, country_code, hours)
    hit = _cache_get(key, 1800)
    if hit:
        return hit
    match = _matcher(niches()[niche]["words"])
    exclude = _matcher(niches()[niche].get("exclude") or [])
    place = None
    if ctry:
        place = _matcher([ctry["name"]] + [w.strip('"') for w in PLACE_WORDS.get(ctry["code"], [])])
    now = datetime.now(timezone.utc)
    arts, seen, notes = [], set(), []

    left_out = [0]

    def add(title, url, domain, when, src_country, language, image, local, via):
        if not title or not url or url in seen or not when:
            return
        if exclude.search(title):
            seen.add(url)
            left_out[0] += 1
            return
        age = (now - when).total_seconds() / 3600
        if age > hours or age < -1:
            return
        seen.add(url)
        arts.append({"title": title, "url": url, "domain": domain, "country": src_country, "language": language,
                     "image": image, "seen": when.isoformat(), "age_h": round(max(age, 0), 1), "local": local,
                     "via": via, "_tok": _tokens(title)})

    # 1) GDELT: one broad query per niche (shared by all countries, cached 1 h); country filter done here
    gdelt_ok, stale = True, 0
    try:
        found, stale = _gdelt_articles(niche, hours)
    except RadarError as e:
        found, gdelt_ok = [], False
        notes.append("GDELT news monitoring is busy right now, so only the news sites' own feeds are used.")
    for a in found:
        title = _clean_title(a.get("title", ""), a.get("domain", ""))
        if not match.search(title):
            continue                         # GDELT matches whole articles; keep only on-topic headlines
        local = bool(ctry) and (a.get("sourcecountry", "").lower() == ctry["name"].lower() or
                                bool(place and place.search(title)))
        if ctry and not local:
            continue
        add(title, a.get("url"), a.get("domain", ""), _ts(a.get("seendate")), a.get("sourcecountry", ""),
            a.get("language", ""), a.get("socialimage", ""), local, "GDELT")
    if stale:
        notes.append("GDELT result is %d min old (the service was busy)." % stale)

    # 2) RSS feeds of news sites
    items, n_feeds, n_failed = _rss(niche, ctry)
    for x in items:
        title = _clean_title(x["title"], x["domain"])
        if x["kind"] == "niche":
            local = bool(ctry) and bool(place and place.search(title))
            if ctry and not local:
                continue
        elif x["kind"] == "regional":        # neighbour countries' news: niche AND this country's place names
            if not (match.search(title) and place and place.search(title)):
                continue
            local = True
        else:                                # local general news: keep only the niche's stories
            if not match.search(title):
                continue
            local = True
        add(title, x["url"], x["domain"], x["when"], ctry["name"] if (ctry and local) else "", "", x.get("image", ""),
            local, "RSS")
    if n_feeds:
        notes.append("%d of %d news-site feeds answered." % (n_feeds - n_failed, n_feeds))

    # 3) few local stories: add the niche's stories from neighbouring countries' news (clearly labelled)
    if ctry and len(arts) < 5 and NEIGHBOURS.get(ctry["code"]):
        added = 0
        for code in NEIGHBOURS[ctry["code"]]:
            near = country(code)
            items, _, _ = _rss_country(code)
            for x in items:
                title = _clean_title(x["title"], x["domain"])
                if match.search(title):
                    before = len(arts)
                    add(title, x["url"], x["domain"], x["when"], near["name"], "", x.get("image", ""), False, "RSS")
                    if len(arts) > before:
                        arts[-1]["region"] = near["name"]
                        added += 1
        if added:
            notes.append("Few %s stories right now, so %d %s headline%s from neighbouring countries %s included "
                         "(marked 'Gulf')." % (ctry["name"], added, niches()[niche]["label"].lower(),
                                               "" if added == 1 else "s", "is" if added == 1 else "are"))
    if left_out[0]:
        notes.append("%d war/attack headline%s left out by your filter." % (left_out[0], "" if left_out[0] == 1 else "s"))
    if not gdelt_ok and n_feeds - n_failed == 0:
        raise RadarError("No news source answered right now. Wait a minute and press Refresh.")

    clusters = []                            # greedy grouping of headlines about the same story
    for a in sorted(arts, key=lambda x: x["age_h"]):
        best, best_sim = None, 0.0
        for c in clusters:
            inter = len(a["_tok"] & c["tok"])
            sim = inter / max(1, min(len(a["_tok"]), len(c["tok"])))
            if inter >= 3 and sim > best_sim:
                best, best_sim = c, sim
        if best and best_sim >= 0.5:
            best["arts"].append(a)
            best["tok"] |= a["_tok"]
        else:
            clusters.append({"tok": set(a["_tok"]), "arts": [a]})

    out = []
    for c in clusters:
        arts_c = c["arts"]
        recent = [x for x in arts_c if x["age_h"] <= 24]
        before = [x for x in arts_c if 24 < x["age_h"] <= hours]
        outlets = sorted({x["domain"] for x in arts_c if x["domain"]})
        prev_per_day = len(before) / max(1.0, (hours - 24) / 24)
        first_h = max(x["age_h"] for x in arts_c)
        signals = []
        if len(recent) >= 3 and len(recent) >= 2 * max(prev_per_day, 0.5):
            signals.append({"label": "Rising", "detail": "%d articles in the last 24 h vs %.1f per day before" %
                            (len(recent), prev_per_day)})
        if first_h <= 24:
            signals.append({"label": "New", "detail": "first seen %.0f h ago" % first_h})
        if len(outlets) >= 4:
            signals.append({"label": "Wide coverage", "detail": "%d different outlets" % len(outlets)})
        rep = min(arts_c, key=lambda x: (x["language"] != "English", len(x["title"]) < 35, len(x["title"])))
        score = (len(outlets) * 2 + len(recent) * 3 + (5 if any(x["local"] for x in arts_c) else 0)
                 + max(0, 24 - min(x["age_h"] for x in arts_c)) / 6)
        out.append({
            "id": hashlib.sha1(rep["url"].encode()).hexdigest()[:10],
            "title": rep["title"],
            "image": next((x["image"] for x in arts_c if x["image"]), ""),
            "articles": len(arts_c), "outlets": len(outlets), "last_24h": len(recent),
            "per_day_before": round(prev_per_day, 1),
            "newest_h": min(x["age_h"] for x in arts_c), "first_seen_h": first_h,
            "local": any(x["local"] for x in arts_c),
            "region": next((x.get("region") for x in arts_c if x.get("region")), ""),
            "signals": signals, "score": round(score, 1),
            "sources": [{k: x[k] for k in ("title", "url", "domain", "country", "language", "seen", "via")}
                        for x in sorted(arts_c, key=lambda x: x["age_h"])[:8]],
        })
    out.sort(key=lambda t: t["score"], reverse=True)
    result = {"niche": niche, "niche_label": niches()[niche]["label"],
              "country": ctry["code"] if ctry else "WORLD", "country_name": ctry["name"] if ctry else "World",
              "hours": hours, "generated": now.isoformat(), "articles_checked": len(arts),
              "topics": out[:limit],
              "note": "Stories come from GDELT news monitoring and news sites' own feeds. 'Rising' and other labels "
                      "are only shown when the article counts support them."}
    result["sources_note"] = " ".join(notes)
    if stale or not gdelt_ok:
        return result                        # don't keep a partial answer as if it were complete
    _cache_put(key, result)
    return result


# ============================================================================ globe
def globe(niche="aviation"):
    """Share of the niche's news coming from each country, last 24 h vs the 6 days before."""
    key = "globe|%s|v2" % niche
    hit = _cache_get(key, 3600)
    if hit:
        return hit
    n = niches()[niche]
    data = gdelt({"query": n["gdelt"], "mode": "timelinesourcecountry", "timespan": "7d", "timelinesmooth": 0}, ttl=3600)
    by_name = {c["name"].lower(): c["code"] for c in countries()}
    for c in countries():
        for alt in c.get("alt", []):
            by_name[alt.lower()] = c["code"]
    now = datetime.now(timezone.utc)
    out = {}
    for s in data.get("timeline") or []:
        name = s.get("series", "").replace(" Volume Intensity", "").strip().lower()
        code = by_name.get(name)
        if not code:
            continue
        last, prev, n_last, n_prev, busy = 0.0, 0.0, 0, 0, 0
        for p in s.get("data") or []:
            t = _ts(p.get("date"))
            if not t:
                continue
            if (now - t) <= timedelta(hours=24):
                last += float(p.get("value") or 0); n_last += 1
                busy += 1 if float(p.get("value") or 0) > 0 else 0
            else:
                prev += float(p.get("value") or 0); n_prev += 1
        a_last = last / n_last if n_last else 0
        a_prev = prev / n_prev if n_prev else 0
        if a_last == 0 and a_prev == 0:
            continue
        growth = (a_last / a_prev) if a_prev > 0 else None
        out[code] = {"intensity": round(a_last, 4), "before": round(a_prev, 4),
                     "growth": round(growth, 2) if growth else None,
                     "rising": bool(growth and growth >= 1.5 and a_last > 0
                                    and busy >= max(4, 0.25 * n_last))}   # steady news, not one or two articles
    if out:                                   # tiny volumes jump easily: only call it rising with real volume
        vals = sorted(v["intensity"] for v in out.values())
        floor = vals[len(vals) // 2]
        for v in out.values():
            v["rising"] = bool(v["rising"] and v["intensity"] >= floor)
    result = {"niche": niche, "generated": now.isoformat(), "countries": out,
              "note": "Colour = how much of the country's news is about this niche in the last 24 h (GDELT). "
                      "Rising = at least 1.5x the daily average of the 6 days before, among countries with above-median volume."}
    _cache_put(key, result)
    return result


# ============================================================================ YouTube
def youtube(niche="aviation", country_code="OM", days=7, client=None, force=False):
    """Trending Shorts for THIS client: its own search phrases, language and market (content_profile, 1 Nov 2026).
    Videos in other languages or off the client's topics are left out."""
    import trend_history
    import content_profile
    prof = content_profile.get(client)
    topics = prof["trend_topics"][:4]
    if not topics:
        raise RadarError("Set up “My topics” first (one sentence about the business), so I search the right videos.")
    region = prof["market"] if country_code in ("", "WORLD", None) else country_code
    result = trend_history.collect(clients.folder(client), topics, days=days,
                                   region=None if region == "WORLD" else region,
                                   language=prof["content_lang"], force=force)
    vids = result.get("videos") or []
    fit = content_profile.matcher(client)
    lang_drop = [v for v in vids if not content_profile.lang_ok(v.get("title", ""), client)]
    keep = [v for v in vids if v not in lang_drop]
    topic_drop = [v for v in keep if not fit(v.get("title", ""))]
    keep = [v for v in keep if v not in topic_drop]
    notes = []
    if lang_drop:
        notes.append("%d in other languages" % len(lang_drop))
    if topic_drop:
        notes.append("%d off your topics" % len(topic_drop))
    if notes:
        result["note"] = (result.get("note") or "") + " Left out: " + ", ".join(notes) + "."
    result["videos"] = keep
    result["topics"] = topics
    result.update(niche=niche, country=region or "WORLD")
    return result


# ============================================================================ ideas & calendar (per client)
FORMATS = {"reel": "Instagram Reel", "short": "YouTube Short", "carousel": "Instagram carousel", "story": "Instagram story"}
STATUSES = ["idea", "written", "scheduled", "posted", "archived"]
EDITABLE = ["format", "angle", "hook", "second_hook", "script", "caption", "hashtags", "yt_title", "slides",
            "date", "status", "notes", "title", "caption_ar", "caption_fa", "voiceover"]


def _ideas_file(client=None):
    return os.path.join(clients.folder(client), "radar", "ideas.json")


_ideas_lock = threading.Lock()


def ideas(client=None, status=None):
    try:
        with open(_ideas_file(client), encoding="utf-8") as f:
            items = json.load(f)
    except (OSError, ValueError):
        items = []
    if status:
        items = [i for i in items if i.get("status") == status]
    return items


def _save_ideas(items, client=None):
    p = _ideas_file(client)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def get_idea(idea_id, client=None):
    for i in ideas(client):
        if i["id"] == idea_id:
            return i
    raise RadarError("No idea with id %s." % idea_id)


def add_idea(topic, fmt="reel", client=None, angle=""):
    if fmt not in FORMATS:
        raise RadarError("Format must be one of: %s" % ", ".join(FORMATS))
    title = (topic.get("title") or "").strip()
    if not title:
        raise RadarError("The story has no title.")
    sources = [{"title": s.get("title", "")[:200], "url": s.get("url", ""), "domain": s.get("domain", "")}
               for s in (topic.get("sources") or [])[:6] if str(s.get("url", "")).startswith("http")]
    item = {"id": uuid.uuid4().hex[:8], "created": datetime.now().isoformat(timespec="minutes"),
            "status": "idea", "format": fmt, "title": title[:200], "angle": angle[:500],
            "country": topic.get("country", ""), "niche": topic.get("niche", ""),
            "signals": [s.get("label") for s in topic.get("signals") or []][:3],
            "sources": sources, "hook": "", "second_hook": "", "script": "", "caption": "", "hashtags": "",
            "yt_title": "", "slides": "", "date": "", "notes": ""}
    with _ideas_lock:
        items = ideas(client)
        items.insert(0, item)
        _save_ideas(items, client)
    return item


def update_idea(idea_id, fields, client=None):
    with _ideas_lock:
        items = ideas(client)
        for i in items:
            if i["id"] == idea_id:
                for k, v in fields.items():
                    if k not in EDITABLE or v is None:
                        continue
                    v = str(v).strip()
                    if k == "status" and v not in STATUSES:
                        raise RadarError("Status must be one of: %s" % ", ".join(STATUSES))
                    if k == "format" and v not in FORMATS:
                        raise RadarError("Format must be one of: %s" % ", ".join(FORMATS))
                    if k == "date" and v and not re.match(r"^\d{4}-\d{2}-\d{2}( \d{2}:\d{2})?$", v):
                        raise RadarError("Date must look like 2026-10-30 or 2026-10-30 19:30.")
                    if k == "caption" and len(v) > 2200:
                        raise RadarError("Instagram captions can be max 2200 characters.")
                    if k == "yt_title" and len(v) > 100:
                        raise RadarError("YouTube titles can be max 100 characters.")
                    i[k] = v
                if fields.get("date") and i["status"] in ("idea", "written"):
                    i["status"] = "scheduled"
                elif any(fields.get(k) for k in ("hook", "script", "caption")) and i["status"] == "idea":
                    i["status"] = "written"
                i["updated"] = datetime.now().isoformat(timespec="minutes")
                _save_ideas(items, client)
                return i
    raise RadarError("No idea with id %s." % idea_id)



def voice_dir(client=None):
    d = os.path.join(clients.folder(client), "radar", "voice")
    os.makedirs(d, exist_ok=True)
    return d


def voiceover(idea_id, voice="Kore", client=None):
    """Read the idea's script aloud with Gemini text-to-speech (free tier) -> radar/voice/<id>_<time>.wav."""
    import gemini
    idea = get_idea(idea_id, client)
    text = (idea.get("script") or "").strip() or (idea.get("hook", "") + "\n" + idea.get("second_hook", "")).strip()
    if not text:
        raise RadarError("Write the script first, then make the voiceover.")
    text = re.sub(r"\[[^\]]{0,40}\]|\([^)]{0,40}\)", "", text)       # drop stage directions like [cut to plane]
    name = "%s_%s.wav" % (idea_id, datetime.now().strftime("%Y%m%d-%H%M%S"))
    try:
        res = gemini.tts(text, os.path.join(voice_dir(client), name), voice,
                         style="in a clear, energetic, curious voice, like a short-form video narrator")
    except gemini.GeminiError as e:
        raise RadarError(str(e))
    upd = update_idea(idea_id, {"voiceover": name}, client)
    upd["voice_seconds"] = res["seconds"]
    return upd

# ============================================================================ writing
def brief(idea, client=None):
    """Everything a writer (Claude) needs, including the client's own proven rules."""
    info = clients.info(client)
    rules = info.get("content_rules") or []
    lines = [
        "Write social media content for %s (%s niche)." % (info.get("display_name", ""), idea.get("niche") or info.get("niche", "")),
        "Format: %s." % FORMATS.get(idea.get("format"), idea.get("format")),
        "Topic: %s" % idea.get("title"),
    ]
    if info.get("business"):
        lines.insert(1, "About the business: %s" % info["business"])
    if idea.get("angle"):
        lines.append("Angle wanted: %s" % idea["angle"])
    if idea.get("sources"):
        lines.append("Sources (use only facts these support, and name the source when stating news):")
        lines += ["- %s (%s) %s" % (s["title"], s["domain"], s["url"]) for s in idea["sources"]]
    if rules:
        lines.append("This account's proven rules:")
        lines += ["- " + r for r in rules]
    lines += [
        "Deliver: hook (first 3 seconds), second_hook (around second 5), script (30-45 s spoken, short lines),",
        "caption (max 2200 chars, ends with a question), hashtags (8-12), yt_title (max 100 chars),",
        "and for carousels 'slides' (one line per slide).",
        "Be accurate: no invented numbers, quotes or causes. For accidents or emergencies, be respectful and stick "
        "to confirmed facts.",
    ]
    return "\n".join(lines)


def writer_available():
    """'Write with AI' works with the free Gemini key (preferred) or an Anthropic key."""
    try:
        import gemini
        if gemini.available():
            return True
    except Exception:  # noqa
        pass
    return bool(clients.settings().get("anthropic_api_key"))


WRITE_KEYS = ("hook", "second_hook", "script", "caption", "hashtags", "yt_title", "slides")


def _write_gemini(idea, client):
    import gemini
    prompt = brief(idea, client) + ("\nAnswer with JSON only, with exactly these keys: hook, second_hook, script, caption, "
                                    "hashtags, yt_title, slides (all strings; slides = '' unless it's a carousel). "
                                    "Write in English. Hashtags as one line like '#aviation #avgeek'.")
    system = ("You write short-form social media content (Reels, Shorts, carousels) for a real account. Plain, punchy, spoken "
              "English, short lines. Never invent facts, numbers or quotes that the sources don't support.")
    try:
        data = gemini.generate(prompt, system=system, json_mode=True, temperature=0.7)
    except gemini.GeminiError as e:
        raise RadarError(str(e))
    if not isinstance(data, dict):
        raise RadarError("The AI writer didn't return the expected format. Try again.")
    out = {}
    for k in WRITE_KEYS:
        v = data.get(k)
        if isinstance(v, list):
            v = ("\n" if k in ("slides", "script") else " ").join(str(x) for x in v)
        out[k] = v
    if out.get("caption") and len(out["caption"]) > 2200:
        out["caption"] = out["caption"][:2190].rsplit(" ", 1)[0] + "…"
    if out.get("yt_title") and len(out["yt_title"]) > 100:
        out["yt_title"] = out["yt_title"][:99]
    return out


def translate_caption(idea_id, langs=("ar", "fa"), client=None):
    """Translate the idea's caption (and hook) with Gemini into Arabic / Persian - saved as caption_ar / caption_fa."""
    import gemini
    idea = get_idea(idea_id, client)
    cap = (idea.get("caption") or "").strip()
    if not cap:
        raise RadarError("Write the caption first, then translate it.")
    names = {"ar": "Arabic (Modern Standard, natural for the Gulf)", "fa": "Persian (Farsi, natural and friendly)"}
    want = [l for l in langs if l in names]
    prompt = ("Translate this Instagram caption. Keep the meaning, tone, emojis and line breaks; keep hashtags in English "
              "at the end; keep aircraft/airline names as they are. Return JSON with keys %s.\n\nCAPTION:\n%s"
              % (", ".join(want), cap))
    try:
        data = gemini.generate(prompt, json_mode=True, temperature=0.3)
    except gemini.GeminiError as e:
        raise RadarError(str(e))
    fields = {"caption_" + l: (data or {}).get(l) for l in want if isinstance(data, dict) and data.get(l)}
    if not fields:
        raise RadarError("The translation didn't come back - try again.")
    for k, v in fields.items():
        if len(v) > 2200:
            fields[k] = v[:2190] + "…"
    return update_idea(idea_id, fields, client)


def write_with_api(idea_id, client=None):
    """Write hook/script/caption... with AI: free Gemini key first, else the Anthropic API (anthropic_api_key)."""
    s = clients.settings()
    idea = get_idea(idea_id, client)
    try:
        import gemini
        use_gemini = gemini.available() and s.get("writer") != "anthropic"
    except Exception:  # noqa
        use_gemini = False
    if use_gemini:
        return update_idea(idea_id, _write_gemini(idea, client), client)
    key = s.get("anthropic_api_key")
    if not key:
        raise RadarError("No AI key yet. Save a free Gemini key (37_set_gemini_key.bat) or ask Claude in chat to write this idea.")
    prompt = brief(idea, client) + "\nAnswer with JSON only, with exactly these keys: hook, second_hook, script, " \
                                   "caption, hashtags, yt_title, slides."
    body = json.dumps({"model": s.get("anthropic_model", "claude-sonnet-5-5"), "max_tokens": 1500,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, method="POST", headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            res = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise RadarError("The AI writer said HTTP %s: %s" % (e.code, e.read().decode(errors="replace")[:300]))
    text = "".join(b.get("text", "") for b in res.get("content", []) if b.get("type") == "text")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise RadarError("The AI writer didn't return the expected format. Try again.")
    data = json.loads(m.group(0))
    return update_idea(idea_id, {k: data.get(k) for k in ("hook", "second_hook", "script", "caption", "hashtags",
                                                          "yt_title", "slides")}, client)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(sys.argv) > 1 and sys.argv[1] == "check-feeds":
        check_feeds()
    else:
        print("Usage: python radar.py check-feeds")
