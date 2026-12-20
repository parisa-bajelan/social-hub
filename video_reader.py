"""Video Reader (ویدیوخوان) - read and understand any PUBLIC YouTube video with Google Gemini.

Official route, no scraping: the YouTube link is handed to Google's own Gemini API, which watches
and listens to the video and returns the full transcript + an analysis (topic, hook, structure,
why it works, ideas for our page). Key: free from https://aistudio.google.com/apikey, saved as
`gemini_api_key` in app_settings.json (37_set_gemini_key.bat). No billing needed.

Results per client: clients/<c>/video_reader/<id>.json (+ <id>.txt = plain transcript).

CLI:
  python video_reader.py --set-key KEY
  python video_reader.py read <youtube link> [--lang en|fa]
  python video_reader.py list
  python video_reader.py pdf <id>          (PDF report of a saved reading)
"""
import html as _html, json, os, re, shutil, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from datetime import datetime

import clients

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE_FILE = os.path.join(HERE, "reader_page.html")
API = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
DEFAULT_MODELS = ["gemini-flash-latest", "gemini-2.5-flash", "gemini-flash-lite-latest"]
OUT_DIR = None


class ReaderError(RuntimeError):
    pass


def _set_paths(base, info=None):
    global OUT_DIR
    OUT_DIR = os.path.join(base, "video_reader")


clients.register(sys.modules[__name__])


def _dir(client=None):
    d = os.path.join(clients.folder(client), "video_reader") if client else OUT_DIR
    os.makedirs(d, exist_ok=True)
    return d


# ---------------------------------------------------------------- settings
def save_key(key):
    key = (key or "").strip().strip('"')
    if not key:
        raise SystemExit("No key given.")
    s = clients.settings()
    s["gemini_api_key"] = key
    clients.save_settings(s)
    print("Gemini API key saved in app_settings.json")


def has_key():
    return bool(clients.settings().get("gemini_api_key"))


def _models():
    m = clients.settings().get("gemini_model")
    return ([m] if m else []) + [x for x in DEFAULT_MODELS if x != m]


# ---------------------------------------------------------------- links
_ID = re.compile(r"(?:[?&]v=|youtu\.be/|/shorts/|/embed/|/live/)([A-Za-z0-9_-]{11})")


def video_id(url):
    u = (url or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", u):
        return u
    if "instagram.com" in u:
        raise ReaderError("Instagram links can't be read yet - only YouTube links (Shorts or normal videos).")
    m = _ID.search(u)
    if not m or "youtu" not in u:
        raise ReaderError("That doesn't look like a YouTube link. Paste a link like https://youtube.com/shorts/... "
                          "or https://www.youtube.com/watch?v=...")
    return m.group(1)


def _dur(iso):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def meta(vid):
    """Title, channel, views... from the YouTube Data API (1 unit). Optional - {} on any problem."""
    try:
        import trend_finder as tf
        key = tf.load_config().get("youtube_api_key")
        if not key:
            return {}
        r = tf.api_get("videos", {"part": "snippet,contentDetails,statistics", "id": vid, "key": key})
        it = (r.get("items") or [None])[0]
        if not it:
            return {"missing": True}
        sn, st = it.get("snippet", {}), it.get("statistics", {})
        th = sn.get("thumbnails", {})
        return {"title": sn.get("title", ""), "channel": sn.get("channelTitle", ""),
                "channel_id": sn.get("channelId", ""), "published": sn.get("publishedAt", "")[:10],
                "views": int(st.get("viewCount", 0) or 0), "likes": int(st.get("likeCount", 0) or 0),
                "comments": int(st.get("commentCount", 0) or 0),
                "duration_s": _dur(it.get("contentDetails", {}).get("duration")),
                "thumb": (th.get("high") or th.get("medium") or th.get("default") or {}).get("url", "")}
    except Exception:  # noqa - metadata is a nice extra, never a blocker
        return {}


# ---------------------------------------------------------------- Gemini
def _prompt(out_lang, info, thumb=False):
    out = "Persian (Farsi)" if out_lang == "fa" else "English"
    niche = info.get("niche") or "general"
    page = info.get("display_name") or info.get("name") or "our page"
    rules = "; ".join((info.get("content_rules") or [])[:3])
    THUMB_KEY = (',\n "thumbnail": {"shows": "what the thumbnail/cover image shows", "text": "text written on it", '
                 '"why_click": "why someone would tap it", "for_us": "one idea for our own covers"}') if thumb else ""
    THUMB_RULE = "The image after the video is its thumbnail (cover) - analyse it in 'thumbnail'.\n" if thumb else ""
    return f"""You are a short-form video analyst for a social media team. Watch AND listen to this whole YouTube video carefully.
Return ONLY one JSON object with exactly these keys. Write every analysis field in {out}. Transcript and on-screen text stay in the video's ORIGINAL language.
{{
 "video_language": "language spoken in the video, e.g. English",
 "topic": "one line: what the video is about",
 "summary": "3-5 sentences",
 "hook": {{"said": "exact words spoken in the first ~3 seconds (original language, '' if none)", "shown": "what we SEE in the first ~3 seconds", "why": "why it grabs attention"}},
 "transcript": [{{"t": "m:ss", "text": "exact spoken words, about one sentence per item"}}],
 "on_screen_text": [{{"t": "m:ss", "text": "text overlays / burned-in captions as shown"}}],
 "structure": [{{"t": "m:ss", "part": "hook / setup / reveal / payoff / cta ...", "what": "what happens"}}],
 "why_it_works": ["3-5 short points"],
 "style": {{"format": "talking head / voiceover + b-roll / text only / skit ...", "voice": "real person / AI voice / none", "music": "type of music or none", "pace": "editing pace", "length": "how long it feels and why"}},
 "cta": "what viewers are asked to do, '' if nothing",
 "ideas_for_us": [{{"title": "...", "hook": "first line we would say", "angle": "what makes ours different"}}],
 "facts_to_check": ["claims in the video we must verify before using them"]{THUMB_KEY}
}}
{THUMB_RULE}Rules:
- The transcript must be COMPLETE: every spoken line from start to end, word for word. Never summarise it. If nobody speaks, use [].
- Never invent words. If a word is unclear write [unclear]. Timestamps count from the start of the video.
- LANGUAGE: topic, summary, hook.shown, hook.why, structure.what, why_it_works, style, cta, ideas_for_us and facts_to_check MUST be written in {out}{" (Persian script, e.g. 'این ویدیو درباره‌ی ...')" if out_lang == "fa" else ""}. Only transcript, on_screen_text and hook.said stay in the original language.
- ideas_for_us: 3 ORIGINAL ideas for "{page}" (niche: {niche}) that borrow the format/hook pattern, not copies of this video.{(" Our proven rules: " + rules) if rules else ""}
"""


def _post(model, key, body, timeout=420):
    req = urllib.request.Request(API % model, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "x-goog-api-key": key})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _post_retry(model, key, body, say=None, waits=(4, 10)):
    """Busy servers (500/502/503/504) usually recover in seconds: try again twice before giving up."""
    for i in range(len(waits) + 1):
        try:
            return _post(model, key, body)
        except urllib.error.HTTPError as e:
            if e.code not in (500, 502, 503, 504) or i == len(waits):
                raise
            e.read()
            if say:
                say("watch")
            time.sleep(waits[i])


def _gerr(e):
    raw = e.read().decode("utf-8", "replace")
    try:
        msg = json.loads(raw).get("error", {}).get("message", "") or raw[:300]
    except ValueError:
        msg = raw[:300]
    return e.code, msg


def _friendly(code, msg):
    low = msg.lower()
    if "api key not valid" in low or "api_key_invalid" in low:
        return "The Gemini key is not valid. Make a new one at aistudio.google.com/apikey and save it with 37_set_gemini_key.bat."
    if code in (500, 502, 503, 504):
        return "Google's Gemini servers are busy right now - please try again in a few minutes. Google said: " + msg[:200]
    if code == 429:
        return "Gemini's free limit is used up for now. Try again in a few minutes (or tomorrow for the daily limit). Google said: " + msg[:200]
    if code == 403:
        return ("Google refused (403). If it says the API is disabled, open console.cloud.google.com > APIs > "
                "'Generative Language API' > Enable, in the same project as the key. Google said: " + msg[:200])
    if "private" in low or "not available" in low or "cannot be accessed" in low or "unlisted" in low:
        return "Gemini can't open this video (private, age-restricted or blocked). Only public videos work. Google said: " + msg[:200]
    return "Gemini error %s: %s" % (code, msg[:300])


def _parse(text):
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except ValueError:
        a, b = t.find("{"), t.rfind("}")
        if a >= 0 and b > a:
            try:
                return json.loads(t[a:b + 1])
            except ValueError:
                pass
    return None


def read(url, lang="en", client=None, progress=None):
    """Read one YouTube video. Returns the saved record (dict). Raises ReaderError with a friendly message."""
    key = clients.settings().get("gemini_api_key")
    if not key:
        raise ReaderError("No Gemini key yet. Make a free key at aistudio.google.com/apikey, then run 37_set_gemini_key.bat.")
    lang = "fa" if lang == "fa" else "en"
    vid = video_id(url)
    say = progress or (lambda s: None)
    say("meta")
    m = meta(vid)
    if m.get("missing"):
        raise ReaderError("YouTube says this video doesn't exist or isn't public.")
    info = clients.info(client)
    gen = {"temperature": 0.2, "responseMimeType": "application/json", "maxOutputTokens": 32768}
    if (m.get("duration_s") or 0) > 240:      # long video: fewer frames per second = fits the free limits
        gen["mediaResolution"] = "MEDIA_RESOLUTION_LOW"
    vparts = [{"fileData": {"fileUri": "https://www.youtube.com/watch?v=" + vid}}]
    if m.get("thumb"):
        try:
            import gemini as _g
            vparts.append(_g.image_part_from_url(m["thumb"]))
        except Exception:  # noqa - thumbnail is optional
            pass
    body = {"contents": [{"role": "user", "parts": vparts + [{"text": _prompt(lang, info, thumb=len(vparts) > 1)}]}],
        "systemInstruction": {"parts": [{"text": "Write every analysis field in %s. Keep the transcript in the video's original language." % ("Persian (Farsi)" if lang == "fa" else "English")}]},
        "generationConfig": gen}
    say("watch")
    resp, used, last = None, None, ""
    t0 = time.time()
    busy = None
    for model in _models():
        try:
            resp, used = _post_retry(model, key, body, say), model
            break
        except urllib.error.HTTPError as e:
            code, msg = _gerr(e)
            if code == 404 or ("not found" in msg.lower() and "model" in msg.lower()):
                last = msg
                continue                         # model name retired -> try the next one
            if code in (500, 502, 503, 504):     # Google overloaded even after retries -> next model
                busy = msg
                continue
            if code == 400 and "mediaresolution" in msg.lower() and "mediaResolution" in gen:
                gen.pop("mediaResolution")
                try:
                    resp, used = _post(model, key, body), model
                    break
                except urllib.error.HTTPError as e2:
                    code, msg = _gerr(e2)
            raise ReaderError(_friendly(code, msg))
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ReaderError("Couldn't reach Google (%s). Check the internet and try again." % e)
    if resp is None and busy:
        raise ReaderError("Google's Gemini servers are very busy right now (all models tried). "
                          "Please try again in a few minutes. Google said: " + busy[:150])
    if resp is None:
        raise ReaderError("No Gemini model answered (%s). Set another model name as gemini_model in app_settings.json."
                          % last[:150])
    say("write")
    cand = (resp.get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought"))
    result = _parse(text)
    if result is None:
        fr = cand.get("finishReason", "")
        if not text:
            br = (resp.get("promptFeedback") or {}).get("blockReason") or fr
            raise ReaderError("Gemini returned nothing (%s). Try again, or try another video." % (br or "no reason given"))
        result = {"summary": "", "raw": text[:20000],
                  "note": "The answer was cut or not in the expected shape (%s). Raw text kept below." % (fr or "?")}
    now = datetime.now()
    rec = {"id": now.strftime("%Y%m%d-%H%M%S") + "_" + vid, "video_id": vid,
           "url": "https://www.youtube.com/watch?v=" + vid, "created": now.isoformat(timespec="seconds"),
           "lang": lang, "model": used, "seconds": round(time.time() - t0, 1),
           "tokens": (resp.get("usageMetadata") or {}).get("totalTokenCount"),
           "meta": m, "result": result, "cut": cand.get("finishReason") == "MAX_TOKENS"}
    d = _dir(client)
    with open(os.path.join(d, rec["id"] + ".json"), "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=2)
    with open(os.path.join(d, rec["id"] + ".txt"), "w", encoding="utf-8") as f:
        f.write(transcript_text(rec))
    return rec


# ---------------------------------------------------------------- saved results
def history(client=None, n=30):
    d = _dir(client)
    out = []
    for name in sorted((x for x in os.listdir(d) if x.endswith(".json")), reverse=True)[:n]:
        try:
            with open(os.path.join(d, name), encoding="utf-8") as f:
                r = json.load(f)
        except (OSError, ValueError):
            continue
        out.append({"id": r["id"], "video_id": r["video_id"], "created": r["created"], "lang": r.get("lang"), "kind": r.get("kind", "youtube"),
                    "score": (r.get("result") or {}).get("score") if r.get("kind") == "check" else None,
                    "title": (r.get("meta") or {}).get("title", ""), "channel": (r.get("meta") or {}).get("channel", ""),
                    "thumb": (r.get("meta") or {}).get("thumb", ""), "topic": (r.get("result") or {}).get("topic", "")})
    return out


def get(item_id, client=None):
    name = os.path.basename(item_id or "")
    p = os.path.join(_dir(client), name + ".json")
    if not re.fullmatch(r"[\w-]+", name) or not os.path.isfile(p):
        raise ReaderError("No saved reading with id %s" % item_id)
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def transcript_text(rec):
    r = rec.get("result") or {}
    m = rec.get("meta") or {}
    lines = [m.get("title") or rec.get("url", ""), rec.get("url", ""), ""]
    for x in r.get("transcript") or []:
        lines.append("[%s] %s" % (x.get("t", ""), x.get("text", "")))
    if not r.get("transcript"):
        lines.append("(no speech found)" if "transcript" in r else (r.get("raw") or ""))
    return "\n".join(lines) + "\n"


def check_report(rec):
    r = rec.get("result") or {}
    L = ["🎬 Pre-post check: %s" % rec.get("file", ""), "VERDICT: %s · score %s/10" % (
        "READY ✅" if r.get("verdict") == "ready" else "FIX FIRST ⚠️", r.get("score", "?"))]
    if r.get("summary"):
        L.append(r["summary"])
    h = r.get("hook") or {}
    if h:
        L.append("\nHOOK (%s/10): said: %s | shown: %s\n  %s" % (h.get("score", "?"), h.get("said", ""), h.get("shown", ""), h.get("why", "")))
        if h.get("better"):
            L.append("  Stronger openings:\n" + "\n".join("   - " + _txt(x) for x in h["better"]))
    sh = r.get("second_hook") or {}
    if sh:
        L.append("SECOND HOOK (~5 s): %s %s %s" % ("yes" if sh.get("present") else "NO", sh.get("t", ""), sh.get("note", "")))
    if r.get("duration_s"):
        L.append("LENGTH: %s s" % r["duration_s"])
    if r.get("first_12s"):
        L.append("FIRST 12 s: " + _txt(r["first_12s"]))
    if r.get("rules_check"):
        L.append("\nYOUR RULES:\n" + "\n".join("%s %s - %s" % ("✅" if x.get("ok") else "❌", x.get("rule", ""), x.get("note", "")) for x in r["rules_check"]))
    if r.get("issues"):
        L.append("\nFIX:\n" + "\n".join("[%s] %s → %s" % (x.get("t", ""), x.get("problem", ""), x.get("fix", "")) for x in r["issues"]))
    if r.get("good"):
        L.append("\nALREADY GOOD:\n" + "\n".join("- " + _txt(x) for x in r["good"]))
    if r.get("title_ideas"):
        L.append("\nTITLE IDEAS:\n" + "\n".join("- " + _txt(x) for x in r["title_ideas"]))
    if r.get("caption_ideas"):
        L.append("CAPTION FIRST LINES:\n" + "\n".join("- " + _txt(x) for x in r["caption_ideas"]))
    if r.get("facts_to_check"):
        L.append("\nCHECK BEFORE POSTING:\n" + "\n".join("- " + _txt(x) for x in r["facts_to_check"]))
    L.append("\nTRANSCRIPT:\n" + transcript_text(rec).split("\n", 3)[-1].rstrip())
    L.append("\n(saved: %s)" % rec["id"])
    return "\n".join(L)


def _txt(x):
    """Gemini sometimes answers a list item as {"point": "..."} instead of a plain string (13 Nov 2026)."""
    if isinstance(x, dict):
        vals = [str(v) for v in x.values() if v not in (None, "")]
        return vals[0] if len(vals) == 1 else " | ".join(vals)
    if isinstance(x, (list, tuple)):
        return "; ".join(_txt(i) for i in x)
    return "" if x is None else str(x)


def report(rec):
    """Readable text version (CLI + connector)."""
    if rec.get("kind") == "check":
        return check_report(rec)
    r, m = rec.get("result") or {}, rec.get("meta") or {}
    L = []
    if m.get("title"):
        L.append("🎬 %s - %s (%s views, %s)" % (m["title"], m.get("channel", ""), "{:,}".format(m.get("views", 0)),
                                              m.get("published", "")))
    L.append(rec["url"])
    if r.get("note"):
        L.append("⚠️ " + _txt(r["note"]))
    if r.get("topic"):
        L.append("\nTOPIC: " + _txt(r["topic"]))
    if r.get("summary"):
        L.append("SUMMARY: " + _txt(r["summary"]))
    h = r.get("hook") or {}
    if h:
        L.append("\nHOOK (first 3 s): said: %s | shown: %s | why: %s" % (h.get("said", ""), h.get("shown", ""), h.get("why", "")))
    if r.get("why_it_works"):
        L.append("\nWHY IT WORKS:\n" + "\n".join("- " + _txt(x) for x in r["why_it_works"]))
    if r.get("structure"):
        L.append("\nSTRUCTURE:\n" + "\n".join("[%s] %s: %s" % (s.get("t", ""), s.get("part", ""), s.get("what", ""))
                                              for s in r["structure"]))
    st = r.get("style") or {}
    if st:
        L.append("\nSTYLE: " + " | ".join("%s: %s" % (k, v) for k, v in st.items() if v))
    if r.get("cta"):
        L.append("CTA: " + _txt(r["cta"]))
    if r.get("ideas_for_us"):
        L.append("\nIDEAS FOR US:\n" + "\n".join("- %s (hook: %s) %s" % (i.get("title", ""), i.get("hook", ""), i.get("angle", ""))
                                                 for i in r["ideas_for_us"]))
    th = r.get("thumbnail") or {}
    if th:
        L.append("\nTHUMBNAIL: shows %s | text: %s | why click: %s | for us: %s" % (th.get("shows", ""), th.get("text", ""), th.get("why_click", ""), th.get("for_us", "")))
    if r.get("facts_to_check"):
        L.append("\nCHECK BEFORE USING:\n" + "\n".join("- " + _txt(x) for x in r["facts_to_check"]))
    if r.get("on_screen_text"):
        L.append("\nON-SCREEN TEXT:\n" + "\n".join("[%s] %s" % (x.get("t", ""), x.get("text", "")) for x in r["on_screen_text"]))
    L.append("\nTRANSCRIPT (%s):" % r.get("video_language", "?"))
    L.append(transcript_text(rec).split("\n", 3)[-1].rstrip())
    if rec.get("cut"):
        L.append("\n⚠️ The answer hit the length limit - the end of the transcript may be missing.")
    L.append("\n(saved: %s, model %s, %ss)" % (rec["id"], rec.get("model"), rec.get("seconds")))
    return "\n".join(L)


def save_idea(item_id, idx, client=None):
    rec = get(item_id, client)
    ideas = (rec.get("result") or {}).get("ideas_for_us") or []
    if not 0 <= idx < len(ideas):
        raise ReaderError("No idea number %s" % (idx + 1))
    i = ideas[idx]
    import radar
    m = rec.get("meta") or {}
    topic = {"title": i.get("title", ""), "niche": clients.info(client).get("niche", ""),
             "sources": [{"title": "Inspired by: " + (m.get("title") or rec["url"]), "url": rec["url"], "domain": "youtube.com"}]}
    angle = ("Hook: %s\n%s" % (i.get("hook", ""), i.get("angle", ""))).strip()
    return radar.add_idea(topic, "reel", client, angle)


# ---------------------------------------------------------------- PDF report
_PDF_T = {
 "en": {"thumb": "Thumbnail (cover)", "th_shows": "Shows", "th_text": "Text on it", "th_why": "Why people click", "th_us": "Idea for our covers",
        "precheck": "Pre-post check", "verdict": "Verdict", "ready": "Ready to post ✅", "fix_first": "Fix first ⚠️",
        "score": "Score", "better": "Stronger openings", "second_hook": "Second hook (~5 s)", "yes": "yes", "no": "no",
        "first12": "First 12 seconds", "rules": "Your proven rules", "issues": "What to fix", "good": "Already good",
        "titles": "YouTube title ideas", "captions": "Caption first lines", "length_s": "Length",
        "report": "Video Reader report", "topic": "Topic", "summary": "Summary", "hook": "The 3-second hook", "said": "Said",
        "shown": "Shown", "why": "Why it works", "works": "Why it worked", "ideas": "Ideas for our page", "structure": "Structure",
        "style": "Style", "format": "Format", "voice": "Voice", "music": "Music", "pace": "Editing pace", "length": "Length",
        "cta": "Call to action", "check": "Check before using", "osd": "On-screen text", "transcript": "Full transcript",
        "views": "views", "likes": "likes", "nosp": "Nobody speaks in this video.", "made": "Made with Social Hub · Video Reader (Google Gemini)",
        "note": "The transcript is written by AI from the video's sound - check names and numbers before using them. Use other people's videos only for ideas, never re-upload them.",
        "cut": "The answer hit the length limit - the end of the transcript may be missing."},
 "fa": {"thumb": "تامبنیل (کاور)", "th_shows": "چه نشان می‌دهد", "th_text": "متن روی آن", "th_why": "چرا کلیک می‌کنند", "th_us": "ایده برای کاور ما",
        "precheck": "بررسی قبل از انتشار", "verdict": "نتیجه", "ready": "آماده‌ی انتشار ✅", "fix_first": "اول اصلاح کن ⚠️",
        "score": "امتیاز", "better": "شروع‌های قوی‌تر", "second_hook": "هوک دوم (~۵ ثانیه)", "yes": "دارد", "no": "ندارد",
        "first12": "۱۲ ثانیه‌ی اول", "rules": "قوانین موفق پیج", "issues": "چه چیزی را درست کنیم", "good": "نقاط قوت",
        "titles": "ایده‌ی عنوان یوتیوب", "captions": "خط اول کپشن", "length_s": "طول",
        "report": "گزارش ویدیوخوان", "topic": "موضوع", "summary": "خلاصه", "hook": "هوک ۳ ثانیه‌ی اول", "said": "گفته می‌شود",
        "shown": "دیده می‌شود", "why": "چرا جواب می‌دهد", "works": "چرا گرفته", "ideas": "ایده برای پیج ما", "structure": "ساختار ویدیو",
        "style": "سبک", "format": "فرمت", "voice": "صدا", "music": "موزیک", "pace": "ریتم تدوین", "length": "طول",
        "cta": "دعوت به اقدام", "check": "قبل از استفاده چک کن", "osd": "متن روی تصویر", "transcript": "متن کامل",
        "views": "بازدید", "likes": "لایک", "nosp": "کسی در این ویدیو حرف نمی‌زند.", "made": "ساخته شده با Social Hub · ویدیوخوان (Google Gemini)",
        "note": "متن را هوش مصنوعی از صدای ویدیو نوشته - اسم‌ها و عددها را قبل از استفاده چک کن. ویدیوی دیگران فقط برای ایده است، دوباره آپلود نکن.",
        "cut": "جواب به سقف طول رسید - ممکن است انتهای متن ناقص باشد."},
}


def report_html(rec, auto_print=False):
    """A clean, printable (white) HTML version of one reading - used for the PDF."""
    lang = "fa" if rec.get("lang") == "fa" else "en"
    T = _PDF_T[lang]
    e = lambda x: _html.escape(str(x if x is not None else ""))
    r, m = rec.get("result") or {}, rec.get("meta") or {}
    url = rec.get("url", "")

    def ts(t):
        try:
            sec = sum(int(p) * 60 ** i for i, p in enumerate(reversed(str(t).split(":"))))
        except ValueError:
            sec = 0
        return '<a class="ts" href="%s&t=%ss">%s</a>' % (e(url), sec, e(t))

    def sec(title, body):
        return '<section><h2>%s</h2>%s</section>' % (e(title), body)

    def ul(items):
        return "<ul>%s</ul>" % "".join("<li>%s</li>" % e(_txt(x)) for x in items)

    H = []
    nums = []
    if m.get("views") is not None:
        nums.append("{:,} {}".format(m["views"], T["views"]))
    if m.get("likes"):
        nums.append("{:,} {}".format(m["likes"], T["likes"]))
    if m.get("duration_s"):
        d = m["duration_s"]
        nums.append("%d:%02d" % (d // 60, d % 60))
    if r.get("video_language"):
        nums.append(r["video_language"])
    import pdf_print
    H.append('<header>' + pdf_print.logo_html(dark=False) + '<div class="kicker">%s · %s</div><h1>%s</h1><div class="sub">%s%s</div>'
             '<div class="nums">%s</div><div class="url"><a href="%s">%s</a></div></header>'
             % (e(T["precheck"] if rec.get("kind") == "check" else T["report"]), e(rec.get("created", "")[:16].replace("T", " ")), e(m.get("title") or url),
                e(m.get("channel", "")), (" · " + e(m["published"])) if m.get("published") else "",
                "".join('<span>%s</span>' % e(n) for n in nums), e(url), e(url)))
    if m.get("thumb"):
        H.append('<img class="thumb" src="%s" alt="">' % e(m["thumb"]))
    if r.get("note"):
        H.append('<p class="warn">%s</p><pre>%s</pre>' % (e(r["note"]), e(r.get("raw", ""))))
    if rec.get("kind") == "check":
        H.append(sec(T["verdict"], '<p class="topic">%s · %s %s/10</p><p>%s</p>' % (
            e(T["ready"] if r.get("verdict") == "ready" else T["fix_first"]), e(T["score"]), e(r.get("score", "?")), e(r.get("summary", "")))))
        hk0 = r.get("hook") or {}
        if hk0:
            H.append(sec("%s (%s/10)" % (T["hook"], hk0.get("score", "?")),
                         '<table class="kv"><tr><th>%s</th><td dir="auto">%s</td></tr><tr><th>%s</th><td>%s</td></tr><tr><th>%s</th><td>%s</td></tr></table>%s'
                         % (e(T["said"]), e(hk0.get("said", "")), e(T["shown"]), e(hk0.get("shown", "")), e(T["why"]), e(hk0.get("why", "")),
                            ("<h3>%s</h3>%s" % (e(T["better"]), ul(hk0["better"]))) if hk0.get("better") else "")))
        sh = r.get("second_hook") or {}
        rows = []
        if sh:
            rows.append((T["second_hook"], "%s %s %s" % (T["yes"] if sh.get("present") else T["no"], sh.get("t", ""), sh.get("note", ""))))
        if r.get("duration_s"):
            rows.append((T["length_s"], "%s s" % r["duration_s"]))
        if r.get("first_12s"):
            rows.append((T["first12"], r["first_12s"]))
        if rows:
            H.append(sec(T["structure"], '<table class="kv">%s</table>' % "".join("<tr><th>%s</th><td>%s</td></tr>" % (e(a), e(b)) for a, b in rows)))
        if r.get("rules_check"):
            H.append(sec(T["rules"], ul(["%s %s - %s" % ("✅" if x.get("ok") else "❌", x.get("rule", ""), x.get("note", "")) for x in r["rules_check"]])))
        if r.get("issues"):
            H.append(sec(T["issues"], '<table class="tl">%s</table>' % "".join(
                '<tr><td>%s</td><td><b>%s</b><br>→ %s</td></tr>' % (e(x.get("t", "")), e(x.get("problem", "")), e(x.get("fix", ""))) for x in r["issues"])))
        if r.get("good"):
            H.append(sec(T["good"], ul(r["good"])))
        if r.get("title_ideas"):
            H.append(sec(T["titles"], ul(r["title_ideas"])))
        if r.get("caption_ideas"):
            H.append(sec(T["captions"], ul(r["caption_ideas"])))
    if rec.get("kind") != "check" and (r.get("topic") or r.get("summary")):
        H.append(sec(T["topic"], '<p class="topic">%s</p><p>%s</p>' % (e(r.get("topic", "")), e(r.get("summary", "")))))
    hk = (r.get("hook") or {}) if rec.get("kind") != "check" else {}
    if hk:
        H.append(sec(T["hook"], '<table class="kv"><tr><th>%s</th><td dir="auto">%s</td></tr><tr><th>%s</th><td>%s</td></tr><tr><th>%s</th><td>%s</td></tr></table>'
                     % (e(T["said"]), e(hk.get("said", "")), e(T["shown"]), e(hk.get("shown", "")), e(T["why"]), e(hk.get("why", "")))))
    if r.get("why_it_works"):
        H.append(sec(T["works"], ul(r["why_it_works"])))
    if r.get("ideas_for_us"):
        H.append(sec(T["ideas"], "".join('<div class="idea"><b>%d. %s</b><div>🪝 %s</div><div class="dim">%s</div></div>'
                                          % (n + 1, e(i.get("title", "")), e(i.get("hook", "")), e(i.get("angle", "")))
                                          for n, i in enumerate(r["ideas_for_us"]))))
    if r.get("structure"):
        H.append(sec(T["structure"], '<table class="tl">%s</table>' % "".join(
            '<tr><td>%s</td><td class="part">%s</td><td>%s</td></tr>' % (ts(x.get("t", "")), e(x.get("part", "")), e(x.get("what", "")))
            for x in r["structure"])))
    st = r.get("style") or {}
    rows = [(T[k], st[k]) for k in ("format", "voice", "music", "pace", "length") if st.get(k)]
    if r.get("cta"):
        rows.append((T["cta"], r["cta"]))
    if rows:
        H.append(sec(T["style"], '<table class="kv">%s</table>' % "".join("<tr><th>%s</th><td>%s</td></tr>" % (e(a), e(b)) for a, b in rows)))
    th = r.get("thumbnail") or {}
    if th:
        H.append(sec(T["thumb"], '<table class="kv">%s</table>' % "".join("<tr><th>%s</th><td>%s</td></tr>" % (e(T[a]), e(th.get(b, "")))
                                                                      for a, b in (("th_shows", "shows"), ("th_text", "text"), ("th_why", "why_click"), ("th_us", "for_us")) if th.get(b))))
    if r.get("facts_to_check"):
        H.append(sec(T["check"], ul(r["facts_to_check"])))
    if r.get("on_screen_text"):
        H.append(sec(T["osd"], '<table class="tl">%s</table>' % "".join(
            '<tr><td>%s</td><td dir="auto">%s</td></tr>' % (ts(x.get("t", "")), e(x.get("text", ""))) for x in r["on_screen_text"])))
    if "transcript" in r:
        body = ('<table class="tl tr">%s</table>' % "".join(
            '<tr><td>%s</td><td dir="auto">%s</td></tr>' % (ts(x.get("t", "")), e(x.get("text", ""))) for x in r["transcript"])
            if r["transcript"] else "<p>%s</p>" % e(T["nosp"]))
        if rec.get("cut"):
            body += '<p class="warn">%s</p>' % e(T["cut"])
        H.append(sec(T["transcript"], body))
    H.append('<footer>%s<br>%s</footer>' % (e(T["note"]), e(T["made"])))
    css = """
@page{size:A4;margin:16mm 14mm}
*{box-sizing:border-box}
body{font-family:"Segoe UI",Vazirmatn,Tahoma,Arial,sans-serif;color:#1B1F3B;font-size:11.5pt;line-height:1.6;margin:0;background:#fff}
.page{max-width:820px;margin:0 auto;padding:24px}
header{border-bottom:3px solid #1FC2B5;padding-bottom:10px;margin-bottom:12px}
.kicker{color:#14A39A;font-weight:700;font-size:9.5pt;text-transform:uppercase;letter-spacing:.5px}
h1{font-size:19pt;margin:4px 0 2px;line-height:1.3}
.sub{color:#5A6185;font-weight:600}
.nums span{display:inline-block;background:#EEF1FF;border-radius:999px;padding:1px 9px;margin:4px 4px 0 0;font-size:9.5pt;font-weight:700}
.url{font-size:9pt;margin-top:4px;direction:ltr;text-align:left}
a{color:#2A64C8;text-decoration:none}
.thumb{width:260px;border-radius:10px;margin:4px 0 8px}
section{margin:14px 0;page-break-inside:avoid}
section:last-of-type{page-break-inside:auto}
h2{font-size:12.5pt;margin:0 0 6px;color:#7B5CFF;border-bottom:1px solid #E3E6F5;padding-bottom:3px}
.topic{font-weight:800;font-size:13pt;margin:0 0 4px}
p{margin:0 0 6px}
ul{margin:0;padding-inline-start:20px}
table{border-collapse:collapse;width:100%}
td,th{vertical-align:top;padding:3px 6px;border-bottom:1px solid #EEF0F7;text-align:start}
.kv th{width:150px;color:#5A6185;font-weight:700}
.tl td:first-child{width:52px;white-space:nowrap}
.ts{font-weight:800;direction:ltr;unicode-bidi:isolate}
.part{color:#B07A00;font-weight:800;width:110px}
.tr td{font-size:11pt}
.idea{border:1px solid #BDEDE8;background:#F2FCFB;border-radius:10px;padding:8px 10px;margin:6px 0;page-break-inside:avoid}
.dim{color:#5A6185}
.warn{color:#9A6400;font-weight:700}
pre{white-space:pre-wrap;font-size:9pt}
footer{margin-top:18px;border-top:1px solid #E3E6F5;padding-top:8px;color:#7680B0;font-size:9pt}
@media print{.page{padding:0}}
"""
    js = '<script>window.onload=function(){setTimeout(function(){window.print()},400)}</script>' if auto_print else ""
    return ('<!doctype html><html lang="%s" dir="%s"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>%s</title><style>%s</style></head><body><div class="page">%s</div>%s</body></html>'
            % (lang, "rtl" if lang == "fa" else "ltr", e((m.get("title") or "Video Reader")[:80]), css, "\n".join(H), js))


def _browser():
    """Edge (on every Windows PC) or Chrome/Chromium - used headless to print the report to PDF."""
    c = []
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            c += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                  os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    c += [shutil.which(x) for x in ("msedge", "google-chrome", "chromium", "chromium-browser", "chrome")]
    for p in c:
        if p and os.path.isfile(p):
            return p
    return None


def pdf_name(rec):
    t = re.sub(r"[^\w\- ]+", "", (rec.get("meta") or {}).get("title") or rec["video_id"]).strip()[:60] or rec["video_id"]
    return "Video Reader - %s.pdf" % t


def make_pdf(item_id, client=None):
    """Writes <id>.html and <id>.pdf next to the reading. Returns the PDF path, or the HTML path if no
    Edge/Chrome was found (open it and use Print > Save as PDF)."""
    rec = get(item_id, client)
    d = _dir(client)
    hp, pp = os.path.join(d, rec["id"] + ".html"), os.path.join(d, rec["id"] + ".pdf")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(report_html(rec))
    import pdf_print                      # shared printer: Edge/Chrome on the PC, Chromium on the server
    return pdf_print.html_to_pdf(hp, pp, wait_ms=6000) or hp


# ---------------------------------------------------------------- web job (one reading at a time)
_LOCK = threading.Lock()
JOB = {"running": False, "step": "", "error": None, "id": None, "client": None, "started": None}


def page_html():
    with open(PAGE_FILE, encoding="utf-8") as f:
        return f.read()


def state(client):
    try:
        q = queue_videos(client)
    except Exception:  # noqa
        q = []
    return {"key": has_key(), "history": history(client), "job": dict(JOB), "queue": q}


def start(client, body):
    body = body or {}
    url = str(body.get("url") or "")[:400]
    try:
        video_id(url)
    except ReaderError as e:
        return {"error": str(e)}
    if not has_key():
        return {"error": "No Gemini key yet - run 37_set_gemini_key.bat on the computer first."}
    with _LOCK:
        if JOB["running"]:
            return {"error": "Hashy is already reading a video - wait for it to finish."}
        JOB.update(running=True, step="meta", error=None, id=None, client=client, started=time.time())

    def work():
        try:
            rec = read(url, body.get("lang") or "en", client, progress=lambda s: JOB.update(step=s))
            JOB["id"] = rec["id"]
        except ReaderError as e:
            JOB["error"] = str(e)
        except Exception as e:  # noqa
            JOB["error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
        finally:
            JOB["running"] = False

    threading.Thread(target=work, daemon=True, name="video-reader").start()
    return {"ok": True}


def job():
    j = dict(JOB)
    if j.get("started"):
        j["elapsed"] = int(time.time() - j["started"])
    return j


# ---------------------------------------------------------------- video FILES (own video check / screen-recorded Reels)
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".webm")


def _check_prompt(out_lang, info, filename):
    out = "Persian (Farsi)" if out_lang == "fa" else "English"
    rules = "\n".join("- " + r for r in (info.get("content_rules") or [])) or "- (no saved rules yet)"
    return f"""You are a strict but kind short-form video coach. This is OUR OWN video for the page "{info.get('display_name') or info.get('name')}" (niche: {info.get('niche') or 'general'}), file "{filename}", BEFORE it is posted as a Reel / YouTube Short.
Watch AND listen to the whole video. Judge it against general short-form best practice AND these proven rules from this page's own data:
{rules}
Return ONLY one JSON object, analysis fields written in {out} (transcript and quoted words stay in the original language):
{{
 "verdict": "ready" or "fix_first",
 "score": 1-10 (overall, be honest),
 "summary": "2-3 sentences: what the video is and the main thing to change",
 "duration_s": seconds (your best measurement),
 "hook": {{"said": "words in the first ~3 s", "shown": "what we see in the first ~3 s", "score": 1-10, "why": "why it works or not", "better": ["3 stronger alternative opening lines"]}},
 "second_hook": {{"present": true/false, "t": "m:ss or ''", "note": "is there a new reason to keep watching around second 5?"}},
 "first_12s": "are the first 12 seconds tight? what slows them down?",
 "rules_check": [{{"rule": "short name of the rule", "ok": true/false, "note": "..."}}],
 "issues": [{{"t": "m:ss", "problem": "...", "fix": "concrete fix"}}],
 "good": ["what already works"],
 "on_screen_text": [{{"t": "m:ss", "text": "text overlays as shown"}}],
 "transcript": [{{"t": "m:ss", "text": "exact spoken words, complete"}}],
 "caption_ideas": ["2 caption first lines that would make people tap 'more'"],
 "title_ideas": ["3 YouTube Shorts titles, max 70 characters"],
 "facts_to_check": ["claims in the video that must be verified before posting"]
}}
Rules: never invent words that aren't spoken; [unclear] if unsure; timestamps from the start; issues sorted by importance (max 8)."""


def read_file(path, lang="en", client=None, mode="read", label=None, progress=None, delete_after=False):
    """mode 'read' = same report as a YouTube link (for screen-recorded Reels etc.),
    mode 'check' = pre-post check of OUR video against the page's proven rules."""
    import gemini
    say = progress or (lambda s: None)
    if not gemini.available():
        raise ReaderError("No Gemini key yet - run 37_set_gemini_key.bat.")
    if not os.path.isfile(path):
        raise ReaderError("Video file not found.")
    if not path.lower().endswith(VIDEO_EXT):
        raise ReaderError("Please use a video file (.mp4, .mov, .m4v or .webm).")
    lang = "fa" if lang == "fa" else "en"
    info = clients.info(client)
    name = label or os.path.basename(path)
    say("upload")
    try:
        f = gemini.upload_file(path, display_name=name)
    except gemini.GeminiError as e:
        raise ReaderError(str(e))
    say("watch")
    t0 = time.time()
    prompt = _check_prompt(lang, info, name) if mode == "check" else _prompt(lang, info)
    sysi = "Write every analysis field in %s. Keep transcripts in the video's original language." % ("Persian (Farsi)" if lang == "fa" else "English")
    try:
        result = gemini.generate(prompt, system=sysi, json_mode=True, parts=[gemini.file_part(f)],
                                 temperature=0.2, max_tokens=32768, timeout=420)
    except gemini.GeminiError as e:
        raise ReaderError(str(e))
    finally:
        gemini.delete_file(f.get("name", ""))        # don't leave our video on Google's side
    say("write")
    if not isinstance(result, dict):
        result = {"summary": "", "note": "The answer was not in the expected shape.", "raw": json.dumps(result)[:5000]}
    now = datetime.now()
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", os.path.splitext(name)[0])[:40].strip("-") or "video"
    rec = {"id": now.strftime("%Y%m%d-%H%M%S") + "_file-" + slug, "video_id": "", "kind": "check" if mode == "check" else "file",
           "url": "", "file": name, "created": now.isoformat(timespec="seconds"), "lang": lang, "model": "gemini",
           "seconds": round(time.time() - t0, 1), "meta": {"title": name, "channel": "Your video" if mode == "check" else "Uploaded video",
                                                         "duration_s": result.get("duration_s") if isinstance(result.get("duration_s"), (int, float)) else None},
           "result": result, "cut": False}
    d = _dir(client)
    with open(os.path.join(d, rec["id"] + ".json"), "w", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False, indent=2)
    with open(os.path.join(d, rec["id"] + ".txt"), "w", encoding="utf-8") as fh:
        fh.write(transcript_text(rec))
    if delete_after:
        try:
            os.remove(path)
        except OSError:
            pass
    return rec


def queue_videos(client=None):
    """Videos waiting in the posting queues - can be checked before they go out."""
    import upload_server as us
    out = []
    for q in us.queue(client or clients.current()):
        if q["kind"] in ("reel", "youtube", "story") and q["item"].lower().endswith(VIDEO_EXT):
            out.append({"kind": q["kind"], "item": q["item"], "text": q.get("text", "")})
    return out


def _queue_path(client, kind, item):
    import upload_server as us
    if kind not in ("reel", "youtube", "story"):
        raise ReaderError("Unknown queue.")
    item = os.path.basename(item or "")
    p = os.path.join(clients.folder(client), us.KINDS[kind][0], item)
    if not item or not os.path.isfile(p):
        raise ReaderError("That video is no longer in the queue.")
    return p


def _start(client, fn):
    with _LOCK:
        if JOB["running"]:
            return {"error": "Hashy is already reading a video - wait for it to finish."}
        JOB.update(running=True, step="upload", error=None, id=None, client=client, started=time.time())

    def work():
        try:
            rec = fn(lambda s: JOB.update(step=s))
            JOB["id"] = rec["id"]
        except ReaderError as e:
            JOB["error"] = str(e)
        except Exception as e:  # noqa
            JOB["error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
        finally:
            JOB["running"] = False

    threading.Thread(target=work, daemon=True, name="video-reader-file").start()
    return {"ok": True}


def start_queue_check(client, body):
    body = body or {}
    try:
        p = _queue_path(client, body.get("kind"), body.get("item"))
    except ReaderError as e:
        return {"error": str(e)}
    mode = "read" if body.get("mode") == "read" else "check"
    return _start(client, lambda prog: read_file(p, body.get("lang") or "en", client, mode, progress=prog))


MAX_UPLOAD = 1024 * 1024 * 1024        # 1 GB from the page


def save_upload(client, rfile, length, filename):
    """Stream an uploaded video from the page to clients/<c>/video_reader/_incoming/."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in VIDEO_EXT:
        raise ReaderError("Please upload a video file (.mp4, .mov, .m4v or .webm).")
    if not 0 < length <= MAX_UPLOAD:
        raise ReaderError("The video must be smaller than 1 GB.")
    d = os.path.join(_dir(client), "_incoming")
    os.makedirs(d, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", os.path.basename(filename))[-60:]
    p = os.path.join(d, datetime.now().strftime("%Y%m%d-%H%M%S_") + safe)
    left = length
    with open(p, "wb") as f:
        while left > 0:
            chunk = rfile.read(min(1024 * 1024, left))
            if not chunk:
                break
            f.write(chunk)
            left -= len(chunk)
    if left:
        try:
            os.remove(p)
        except OSError:
            pass
        raise ReaderError("The upload was cut off - try again.")
    return p


def start_upload(client, path, filename, mode="check", lang="en"):
    mode = "read" if mode == "read" else "check"
    return _start(client, lambda prog: read_file(path, lang, client, mode, label=filename, progress=prog, delete_after=True))


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["--set-key"]:
        save_key(a[1] if len(a) > 1 else input("Paste your Gemini API key and press Enter: "))
    elif a[:1] == ["read"]:
        link = a[1] if len(a) > 1 else input("YouTube link: ")
        lng = a[a.index("--lang") + 1] if "--lang" in a else "en"
        print("Reading... (a Short takes ~20-60 s, a long video a few minutes)")
        try:
            rec = read(link, lng)
            print(report(rec))
            print("\nMaking the PDF report...")
            out = make_pdf(rec["id"])
            print(("PDF saved: " if out.endswith(".pdf") else "Report saved (open it and use Print > Save as PDF): ") + out)
            if os.name == "nt":
                os.startfile(out)
        except ReaderError as e:
            print("PROBLEM:", e)
    elif a[:1] == ["pdf"] and len(a) > 1:
        print(make_pdf(a[1]))
    elif a[:1] == ["list"]:
        for h in history():
            print(h["id"], "|", h["title"] or h["video_id"], "|", h["topic"])
    else:
        print(__doc__)
