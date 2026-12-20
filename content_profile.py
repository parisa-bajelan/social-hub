# -*- coding: utf-8 -*-
"""
Content profile - what each client's searches and ideas are about (added 1 Nov 2026)
------------------------------------------------------------------------------------
Every client (Aviation Daily, a real-estate agency, a cafe...) gets its own topics, so Trending Shorts,
Hashy's morning ideas, the trend finder and "Write with AI" only bring things that fit THAT business.

Stored in clients/<c>/client.json (keys shared with older parts of the app):
  business          one sentence about the business / page
  niche             category id from radar_niches (used by the Niche Finder)
  trend_topics      YouTube search phrases (also used by trend_finder / trend_brain / Pingo chat)
  topic_words       a video is kept only if its title has one of these words (empty = keep all)
  trend_block       words that mark an off-topic video (it is dropped)
  content_lang      en | ar | fa  - videos in other languages are dropped
  market            2-letter YouTube region to search in (US, GB, AE, SA, OM...) or WORLD
  trend_fit_brief   scoring guide for trend_brain's AI fit score (written from `business` when empty)

Standard library only. suggest() uses gemini.py (free key) and falls back to the niche defaults.
"""
import re

import clients

LANGS = {"en": "English", "ar": "Arabic", "fa": "Persian"}
MARKETS = {"US": "United States", "GB": "United Kingdom", "AE": "United Arab Emirates", "SA": "Saudi Arabia",
           "OM": "Oman", "QA": "Qatar", "KW": "Kuwait", "BH": "Bahrain", "IN": "India", "CA": "Canada",
           "AU": "Australia", "WORLD": "Whole world"}
LIST_KEYS = ("trend_topics", "topic_words", "trend_block")
MAX = {"trend_topics": 8, "topic_words": 60, "trend_block": 40}


def _niche_defaults(niche):
    try:
        import radar
        n = radar.niches().get(niche) or {}
    except Exception:  # noqa
        n = {}
    return {"trend_topics": list(n.get("youtube") or []), "topic_words": list(n.get("words") or []),
            "trend_block": []}


def _clean_list(v, limit):
    if isinstance(v, str):
        v = re.split(r"[\n,]+", v)
    out, seen = [], set()
    for x in v or []:
        x = re.sub(r"\s+", " ", str(x)).strip().strip("#").strip()
        if x and x.lower() not in seen and len(x) <= 80:
            seen.add(x.lower())
            out.append(x)
    return out[:limit]


def get(client=None):
    """The client's profile, with niche defaults filled in for anything not set yet."""
    info = clients.info(client)
    niche = info.get("niche") or ""                 # a new client has no niche until its topics are set up
    d = _niche_defaults(niche) if niche else {"trend_topics": [], "topic_words": [], "trend_block": []}
    p = {
        "business": info.get("business", ""),
        "niche": niche,
        "trend_topics": info.get("trend_topics") or d["trend_topics"],
        "topic_words": info["topic_words"] if "topic_words" in info else d["topic_words"],
        "trend_block": info.get("trend_block") or [],
        "content_lang": info.get("content_lang") or "en",
        "market": info.get("market") or "US",
        "trend_fit_brief": info.get("trend_fit_brief", ""),
    }
    p["is_default"] = not p["trend_topics"] or ("topic_words" not in info and not info.get("business"))
    return p


def save(data, client=None):
    """Validates and saves the profile into client.json. Returns the saved profile."""
    info = clients.info(client)
    if "business" in data:
        info["business"] = re.sub(r"\s+", " ", str(data.get("business") or "")).strip()[:300]
    if data.get("niche"):
        try:
            import radar
            if data["niche"] in radar.niches():
                info["niche"] = data["niche"]
        except Exception:  # noqa
            pass
    for k in LIST_KEYS:
        if k in data:
            info[k] = _clean_list(data[k], MAX[k])
    if data.get("content_lang") in LANGS:
        info["content_lang"] = data["content_lang"]
    if str(data.get("market", "")).upper() in MARKETS:
        info["market"] = str(data["market"]).upper()
    if "trend_fit_brief" in data:
        info["trend_fit_brief"] = str(data.get("trend_fit_brief") or "").strip()[:2000]
    if not info.get("trend_fit_brief") and info.get("business") and (info.get("niche") or ("aviation" if info.get("name") == "aviationdaily" else "")) != "aviation":
        info["trend_fit_brief"] = _brief_from(info)
    clients.save_info(info, client)
    return get(client)


def _brief_from(info):
    words = ", ".join((info.get("topic_words") or [])[:15])
    return ("Our page: %s. Score 9-10 for videos whose idea fits this business and could be remade as our own "
            "short video; 5-8 for related topics; 0-3 for news, vlogs, politics, other languages or anything off-topic. "
            "On-topic words: %s." % (info.get("business") or info.get("niche", "general"), words))


# ---------------------------------------------------------------- filters
def _rx(words):
    words = [w for w in words or [] if w.strip()]
    if not words:
        return None
    parts = []
    for w in sorted(words, key=len, reverse=True):
        e = re.escape(w.lower()).replace(r"\ ", r"\s+")
        if re.search(r"[؀-ۿ]", w):
            parts.append(r"(?:ال|و|ب|ل|ف)?" + e)            # Arabic/Persian: allow a joined prefix
        else:
            parts.append(e + r"(?:s|es)?")                    # simple plural
    return re.compile(r"(?<![\w])(?:%s)(?![\w])" % "|".join(parts), re.I | re.UNICODE)


def matcher(client=None):
    """fit(title, extra="") -> True when the video is about this client's topics and not blocked."""
    p = get(client)
    need, block = _rx(p["topic_words"]), _rx(p["trend_block"])

    def fit(title, extra=""):
        t = "%s %s" % (title or "", extra or "")
        if block and block.search(t):
            return False
        return bool(need.search(t)) if need else True
    return fit


def lang_ok(title, client=None, audio=""):
    """Strict language check (same rule as the Niche Finder)."""
    lang = get(client)["content_lang"]
    try:
        import niche_finder
        return niche_finder.lang_ok(lang, audio, title)
    except Exception:  # noqa
        return True


# ---------------------------------------------------------------- AI suggestion
def suggest(business, lang="en", market="US"):
    """Gemini suggests search phrases, topic words, block words and a category from one sentence."""
    business = re.sub(r"\s+", " ", str(business or "")).strip()[:300]
    if len(business) < 5:
        raise ValueError("Write one sentence about the business first.")
    try:
        import radar
        cats = {k: v["label"] for k, v in radar.niches().items()}
    except Exception:  # noqa
        cats = {}
    import gemini
    if not gemini.available():
        raise ValueError("Add a free Gemini key to get suggestions (button 37).")
    language = LANGS.get(lang, "English")
    prompt = (
        "A social media manager runs short videos (YouTube Shorts / Instagram Reels) for this business:\n"
        "\"%s\"\nVideo language: %s. Audience market: %s.\n\n"
        "Return JSON with exactly these keys:\n"
        "- category: the best fitting id from %s, or \"other\"\n"
        "- search: 6-8 YouTube search phrases (2-4 words each, in %s) that find popular Shorts this business could "
        "remake in its own style - what viewers type, not brand names\n"
        "- must: 20-40 single words or 2-word terms (in %s, lowercase, singular) - a video title must contain at least one "
        "to be on-topic for this business\n"
        "- avoid: 5-15 words that usually mean an off-topic video for this business (e.g. game, minecraft, cartoon)\n"
        "- brief: 3-4 sentences describing the page and a 0-10 scoring guide for how well a trending video fits it\n"
        % (business, language, MARKETS.get(market, market), list(cats) or ["other"], language, language))
    j = gemini.generate(prompt, system="You are a careful social media strategist. Answer with JSON only.",
                        json_mode=True, temperature=0.3, max_tokens=2048, timeout=90)
    if not isinstance(j, dict):
        raise ValueError("The AI answer was not readable. Try again.")
    cat = j.get("category") if j.get("category") in cats else None
    return {"business": business, "niche": cat, "trend_topics": _clean_list(j.get("search"), MAX["trend_topics"]),
            "topic_words": _clean_list(j.get("must"), MAX["topic_words"]),
            "trend_block": _clean_list(j.get("avoid"), MAX["trend_block"]),
            "trend_fit_brief": str(j.get("brief") or "").strip()[:2000],
            "content_lang": lang if lang in LANGS else "en", "market": market if market in MARKETS else "US"}


# ---------------------------------------------------------------- new clients
def setup_new(client, business, lang="en", market="US"):
    """Used when a client is added: one sentence about the business -> the AI fills the rest (searches,
    topic words, block words, category, scoring guide). Without Gemini only the sentence/language/market are
    saved and the client finishes 'My topics' on the Content Studio page. Returns (profile, note)."""
    base = {"business": business, "content_lang": lang, "market": market}
    if not str(business or "").strip():
        return save({"content_lang": lang, "market": market}, client), "No business sentence - set up 'My topics' in Content Studio."
    try:
        s = suggest(business, lang, market)
        base.update({k: v for k, v in s.items() if v})
        return save(base, client), "Topics suggested by AI - check them in Content Studio > My topics."
    except Exception as e:  # noqa - no key, Gemini busy, network
        return save(base, client), "AI couldn't suggest topics (%s). Finish 'My topics' in Content Studio." % str(e)[:100]
