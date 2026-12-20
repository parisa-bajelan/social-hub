# Aviation Daily - YouTube uploader (free, uses YouTube Data API v3 with OAuth)
# Only uses Python's standard library - nothing to install.
#
#   python youtube_poster.py login      -> one-time sign-in with your Google account
#   python youtube_poster.py check      -> shows which channel is connected
#   python youtube_poster.py upload     -> uploads the first video in ready_youtube
#   python youtube_poster.py list       -> shows what is waiting in ready_youtube
#   python youtube_poster.py cover LINK IMAGE -> sets a custom cover (thumbnail) on a video
#   python youtube_poster.py analytics 28  -> watch time, retention, traffic sources (last 28 days)
import json, os, sys, time, shutil, base64, hashlib, secrets, threading, webbrowser
import urllib.request, urllib.parse, urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients
try:
    import yt_quota  # noqa: F401  (logs every YouTube API call - 2 Nov 2026)
except Exception:
    pass
CLIENT_FILE = os.path.join(HERE, "client_secret.json")  # shared Google app for all clients
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".webm")
CHUNK = 16 * 1024 * 1024

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",      # comments, edit videos
    "https://www.googleapis.com/auth/yt-analytics.readonly",  # stats
]
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3/videos"

# YouTube category IDs: 19 = Travel & Events, 28 = Science & Technology, 22 = People & Blogs
DEFAULT_CATEGORY = "19"


def _set_paths(base, info=None):
    """Token, queue and log of the active client (see clients.py)."""
    global TOKEN_FILE, READY, POSTED, LOG, THUMBS, DEFAULT_CATEGORY
    TOKEN_FILE = os.path.join(base, "youtube_token.json")
    READY = os.path.join(base, "ready_youtube")
    POSTED = os.path.join(base, "posted", "youtube")
    LOG = os.path.join(base, "post_log.txt")
    THUMBS = os.path.join(base, "posted", "youtube", "thumbnails")
    DEFAULT_CATEGORY = str((info or {}).get("youtube_category") or "19")


clients.register(sys.modules[__name__])


class YTError(RuntimeError):
    pass


def log(msg):
    print(msg)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(datetime.now().strftime("%Y-%m-%d %H:%M") + "  [YouTube] " + msg + "\n")


# ---------------------------------------------------------------- HTTP helper
def http(method, url, params=None, data=None, json_body=None, headers=None, body=None,
         timeout=120, raw=False):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    headers = dict(headers or {})
    if data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=UTF-8"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        if raw:
            return r
        with r:
            txt = r.read().decode("utf-8")
            return json.loads(txt) if txt else {}
    except urllib.error.HTTPError as e:
        if raw:
            raise
        txt = e.read().decode("utf-8", errors="replace")
        try:
            j = json.loads(txt)
            err = j.get("error")
            if isinstance(err, dict):
                reasons = [x.get("reason", "") for x in err.get("errors", [])]
                msg = "%s (%s)" % (err.get("message", ""), ", ".join(r for r in reasons if r))
            else:
                msg = "%s: %s" % (err, j.get("error_description", ""))
        except Exception:
            msg = txt[:300]
        raise YTError("HTTP %s - %s" % (e.code, msg))


# ---------------------------------------------------------------- sign-in
def load_client():
    if not os.path.exists(CLIENT_FILE):
        raise YTError("client_secret.json is missing from the AVIATIONDAILY_POSTER folder.")
    with open(CLIENT_FILE, encoding="utf-8") as f:
        d = json.load(f)
    return d.get("installed") or d.get("web")


def load_token():
    if not os.path.exists(TOKEN_FILE):
        raise YTError("YouTube is not connected yet for client '%s'. Double-click 15_connect_youtube.bat first." % clients.current())
    with open(TOKEN_FILE, encoding="utf-8") as f:
        return json.load(f)


def save_token(tok):
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        json.dump(tok, f, indent=2)


def login():
    c = load_client()
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" not in q and "error" not in q:
                self.send_response(204); self.end_headers(); return
            result.update({k: v[0] for k, v in q.items()})
            ok = "code" in q and q.get("state", [""])[0] == state
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = ("<h2>Google connected &#9989;</h2><p>You can close this tab and go back to the black window.</p>"
                   if ok else "<h2>Sign-in did not finish</h2><p>Go back to the black window.</p>")
            self.wfile.write(("<html><body style='font-family:sans-serif;padding:40px'>%s</body></html>" % msg).encode())

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    redirect = "http://127.0.0.1:%d" % server.server_port
    url = c["auth_uri"] + "?" + urllib.parse.urlencode({
        "client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
    })
    print("A browser window will open. Sign in with the Google account that owns the YouTube channel.")
    print("If you see 'Google hasn't verified this app': click Advanced > Go to AviationDaily Poster (unsafe).")
    print("Tick ALL the boxes on the permissions page, then click Continue.\n")
    print("If the browser does not open, copy this link into it:\n" + url + "\n")
    webbrowser.open(url)
    t = threading.Thread(target=lambda: [server.handle_request() for _ in range(5) if not result])
    t.daemon = True
    t.start()
    t.join(300)
    server.server_close()
    if not result:
        raise YTError("No answer from the browser after 5 minutes. Run it again.")
    if "error" in result:
        raise YTError("Google said: %s" % result["error"])
    if result.get("state") != state:
        raise YTError("Security check failed (state mismatch). Run it again.")
    tok = http("POST", c["token_uri"], data={
        "code": result["code"], "client_id": c["client_id"], "client_secret": c["client_secret"],
        "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier,
    })
    if "refresh_token" not in tok:
        raise YTError("Google did not give a refresh token. Run it again.")
    tok["expires_at"] = int(time.time()) + int(tok.get("expires_in", 3600)) - 60
    tok["connected_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    granted = tok.get("scope", "")
    save_token(tok)
    missing = [s.rsplit("/", 1)[1] for s in SCOPES if s not in granted]
    if missing:
        print("Note: these permissions were not ticked: %s" % ", ".join(missing))
    check()


def access_token():
    tok = load_token()
    if tok.get("access_token") and tok.get("expires_at", 0) > time.time():
        return tok["access_token"]
    c = load_client()
    try:
        new = http("POST", c["token_uri"], data={
            "client_id": c["client_id"], "client_secret": c["client_secret"],
            "refresh_token": tok["refresh_token"], "grant_type": "refresh_token",
        })
    except YTError as e:
        if "invalid_grant" in str(e):
            raise YTError("The YouTube sign-in has expired (in Testing mode Google ends it every 7 days). "
                          "Double-click 15_connect_youtube.bat to sign in again.")
        raise
    tok["access_token"] = new["access_token"]
    tok["expires_at"] = int(time.time()) + int(new.get("expires_in", 3600)) - 60
    save_token(tok)
    return tok["access_token"]


def api(method, path, params=None, json_body=None):
    return http(method, API + path, params=params, json_body=json_body,
                headers={"Authorization": "Bearer " + access_token()})


# ---------------------------------------------------------------- channel
def check():
    r = api("GET", "/channels", {"part": "snippet,statistics", "mine": "true"})
    items = r.get("items", [])
    if not items:
        print("Signed in, but this Google account has no YouTube channel. Sign in with the channel's account.")
        return
    ch = items[0]
    st = ch.get("statistics", {})
    tok = load_token()
    print("Connected to YouTube channel: %s" % ch["snippet"]["title"])
    print("Subscribers: %s | Videos: %s | Views: %s" % (
        st.get("subscriberCount", "hidden"), st.get("videoCount", "?"), st.get("viewCount", "?")))
    print("Signed in on: %s" % tok.get("connected_at", "?"))


# ---------------------------------------------------------------- queue
def list_ready():
    if not os.path.isdir(READY):
        os.makedirs(READY)
    return sorted(f for f in os.listdir(READY) if f.lower().endswith(VIDEO_EXT))


def show_queue():
    vids = list_ready()
    if not vids:
        print("ready_youtube is empty.")
    for v in vids:
        meta = read_meta(v)
        cover = _ready_thumb(os.path.splitext(v)[0])
        print("- %s  ->  title: %s%s" % (v, meta["title"], "  (+ cover %s)" % os.path.basename(cover) if cover else ""))


def read_meta(video_name):
    """Same-name .txt next to the video:
         line 1            = title (max 100 characters)
         tags: a, b, c     = tags (optional, any line)
         privacy: public   = public / unlisted / private (optional)
         category: 28      = YouTube category number (optional)
         ai: no            = the video is NOT AI-made (default: yes, AI-made)
         everything else   = description
    """
    base = os.path.splitext(video_name)[0]
    meta = {"title": base.replace("_", " ").strip(), "description": "", "tags": [],
            "privacy": "public", "category": DEFAULT_CATEGORY, "ai": True}
    txt = os.path.join(READY, base + ".txt")
    if not os.path.exists(txt):
        return meta
    with open(txt, encoding="utf-8-sig") as f:
        lines = f.read().splitlines()
    desc, title_done = [], False
    for line in lines:
        low = line.strip().lower()
        if low.startswith("tags:"):
            meta["tags"] = [t.strip().lstrip("#") for t in line.split(":", 1)[1].split(",") if t.strip()]
        elif low.startswith("privacy:"):
            meta["privacy"] = line.split(":", 1)[1].strip().lower() or "public"
        elif low.startswith("category:"):
            meta["category"] = line.split(":", 1)[1].strip() or DEFAULT_CATEGORY
        elif low.startswith("ai:"):
            meta["ai"] = line.split(":", 1)[1].strip().lower() not in ("no", "false", "0")
        elif not title_done and line.strip():
            meta["title"] = line.strip()
            title_done = True
        elif title_done:
            desc.append(line)
    meta["description"] = "\n".join(desc).strip()
    return meta


def clean_title(t):
    t = t.replace("<", "").replace(">", "").strip()
    return t[:100]


# ---------------------------------------------------------------- upload
def upload(video_name=None):
    vids = list_ready()
    if not vids:
        print("Nothing to upload: put a video (and a same-name .txt) in the ready_youtube folder.")
        return None
    if video_name:
        if video_name not in vids:
            raise YTError("%s is not in ready_youtube." % video_name)
    else:
        video_name = vids[0]
    path = os.path.join(READY, video_name)
    meta = read_meta(video_name)
    size = os.path.getsize(path)
    desc = meta["description"]
    if "#shorts" not in desc.lower():
        desc = (desc + "\n\n#Shorts").strip()
    body = {
        "snippet": {
            "title": clean_title(meta["title"]),
            "description": desc[:5000],
            "tags": meta["tags"][:30],
            "categoryId": meta["category"],
            "defaultLanguage": "en",
        },
        "status": {
            "privacyStatus": meta["privacy"] if meta["privacy"] in ("public", "unlisted", "private") else "public",
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": bool(meta["ai"]),
        },
    }
    print("Uploading %s (%.1f MB)..." % (video_name, size / 1048576))
    print("Title: %s" % body["snippet"]["title"])
    ext = os.path.splitext(video_name)[1].lower().lstrip(".")
    ctype = {"mov": "video/quicktime", "webm": "video/webm"}.get(ext, "video/mp4")

    # 1) start a resumable upload session
    r = http("POST", UPLOAD_API, params={"uploadType": "resumable", "part": "snippet,status"},
             json_body=body, raw=True, headers={
                 "Authorization": "Bearer " + access_token(),
                 "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": ctype})
    session = r.headers.get("Location")
    r.close()
    if not session:
        raise YTError("YouTube did not open an upload session.")

    # 2) send the file in pieces
    result, sent, tries = None, 0, 0
    with open(path, "rb") as f:
        while result is None:
            f.seek(sent)
            chunk = f.read(CHUNK)
            end = sent + len(chunk) - 1
            req = urllib.request.Request(session, data=chunk, method="PUT", headers={
                "Authorization": "Bearer " + access_token(),
                "Content-Type": ctype,
                "Content-Range": "bytes %d-%d/%d" % (sent, end, size)})
            try:
                with urllib.request.urlopen(req, timeout=600) as resp:
                    result = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 308:  # piece received, send the next one
                    rng = e.headers.get("Range")
                    sent = int(rng.split("-")[1]) + 1 if rng else 0
                    print("  %d%%" % (sent * 100 // size))
                    tries = 0
                    continue
                txt = e.read().decode("utf-8", errors="replace")
                if e.code in (500, 502, 503, 504) and tries < 5:
                    tries += 1
                    time.sleep(2 ** tries)
                    sent = _uploaded_so_far(session, size, ctype)
                    continue
                raise YTError("Upload failed: HTTP %s %s" % (e.code, txt[:300]))
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if tries < 5:
                    tries += 1
                    print("  connection problem, retrying (%s)..." % e)
                    time.sleep(2 ** tries)
                    sent = _uploaded_so_far(session, size, ctype)
                    continue
                raise

    vid = result["id"]
    link = "https://youtube.com/shorts/%s" % vid
    log("Uploaded %s -> %s" % (video_name, link))
    status = result.get("status", {})
    if body["status"]["privacyStatus"] == "public" and status.get("privacyStatus") != "public":
        print("Note: YouTube set it to '%s'." % status.get("privacyStatus"))
    print("Note: until Google audits our app, YouTube may keep API uploads Private. "
          "If so, open YouTube Studio > Content and check the video.")
    # 3) same-name cover image in ready_youtube (e.g. window_triangle.jpg) -> set it automatically
    base = os.path.splitext(video_name)[0]
    thumb = _ready_thumb(base)
    if thumb:
        try:
            set_thumbnail(vid, thumb)
        except YTError as e:
            print("Cover not set: %s" % e)
    # 4) move the video + its .txt + cover to posted/youtube
    os.makedirs(POSTED, exist_ok=True)
    for name in (video_name, base + ".txt") + tuple(base + x for x in THUMB_EXT):
        src = os.path.join(READY, name)
        if os.path.exists(src):
            shutil.move(src, os.path.join(POSTED, name))
    return link


def _uploaded_so_far(session, size, ctype):
    req = urllib.request.Request(session, data=b"", method="PUT", headers={
        "Authorization": "Bearer " + access_token(), "Content-Range": "bytes */%d" % size})
    try:
        urllib.request.urlopen(req, timeout=60).close()
        return size
    except urllib.error.HTTPError as e:
        if e.code == 308:
            rng = e.headers.get("Range")
            return int(rng.split("-")[1]) + 1 if rng else 0
        raise



# ---------------------------------------------------------------- cover (thumbnail)
THUMB_EXT = (".jpg", ".jpeg", ".png")
THUMB_API = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"


def video_id(x):
    """Accepts a video ID or any YouTube link (shorts/watch/youtu.be)."""
    x = (x or "").strip()
    if "/" not in x and "?" not in x:
        return x
    u = urllib.parse.urlparse(x if "://" in x else "https://" + x)
    q = urllib.parse.parse_qs(u.query)
    if "v" in q:
        return q["v"][0]
    parts = [p for p in u.path.split("/") if p]
    return parts[-1] if parts else ""


def _find_image(image):
    """image = a link (http...), a file name in ready_youtube / posted/youtube, or a full path."""
    image = (image or "").strip().strip('"')
    if image.lower().startswith("http"):
        os.makedirs(THUMBS, exist_ok=True)
        name = os.path.basename(urllib.parse.urlparse(image).path) or "cover.jpg"
        if not name.lower().endswith(THUMB_EXT):
            name += ".jpg"
        dest = os.path.join(THUMBS, name)
        req = urllib.request.Request(image, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as fh:
            fh.write(r.read())
        return dest
    for folder in ("", READY, POSTED, THUMBS):
        p = os.path.join(folder, image) if folder else image
        if os.path.isfile(p):
            return p
    raise YTError("Cover image not found: %s (put it in ready_youtube or give a link)." % image)


def set_thumbnail(video, image):
    """Set a custom cover on a video that is already on YouTube (50 quota units).
    Needs a phone-verified channel; for Shorts YouTube may still refuse (403) until
    custom Shorts covers are open to this channel."""
    vid = video_id(video)
    if not vid:
        raise YTError("Give the video link or ID.")
    path = _find_image(image)
    size = os.path.getsize(path)
    if size > 2 * 1024 * 1024:
        raise YTError("The cover is %.1f MB - YouTube allows max 2 MB. Save it as a smaller JPG." % (size / 1048576))
    ctype = "image/png" if path.lower().endswith(".png") else "image/jpeg"
    with open(path, "rb") as f:
        data = f.read()
    try:
        http("POST", THUMB_API, params={"videoId": vid, "uploadType": "media"}, body=data,
             headers={"Authorization": "Bearer " + access_token(), "Content-Type": ctype})
    except YTError as e:
        if "403" in str(e):
            raise YTError("YouTube refused the cover (403). Usually this means custom covers for Shorts "
                          "are not open to this channel yet (YouTube is rolling them out to Partner Program "
                          "channels first), or the channel is not phone-verified. Details: %s" % e)
        raise
    log("COVER set on https://youtube.com/shorts/%s (%s)" % (vid, os.path.basename(path)))
    print("Cover set on https://youtube.com/shorts/%s - it can take a few minutes to show." % vid)
    return vid


def _ready_thumb(base):
    for ext in THUMB_EXT:
        p = os.path.join(READY, base + ext)
        if os.path.exists(p):
            return p
    return None


# ---------------------------------------------------------------- stats & comments
def _channel():
    r = api("GET", "/channels", {"part": "snippet,contentDetails,statistics", "mine": "true"})
    if not r.get("items"):
        raise YTError("This Google account has no YouTube channel.")
    return r["items"][0]


def recent_videos(limit=10):
    """Latest uploads with views, likes, comments and privacy (about 3 quota units)."""
    ch = _channel()
    st = ch.get("statistics", {})
    print("%s | subscribers %s | videos %s | total views %s\n" % (
        ch["snippet"]["title"], st.get("subscriberCount", "hidden"), st.get("videoCount"), st.get("viewCount")))
    uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
    items = api("GET", "/playlistItems", {"part": "contentDetails", "playlistId": uploads,
                                          "maxResults": max(1, min(int(limit), 50))}).get("items", [])
    ids = [i["contentDetails"]["videoId"] for i in items]
    if not ids:
        print("No videos yet.")
        return
    vids = api("GET", "/videos", {"part": "snippet,statistics,status", "id": ",".join(ids)}).get("items", [])
    for v in vids:
        s = v.get("statistics", {})
        print("%s | %s | %s views | %s likes | %s comments | %s\n   %s  https://youtube.com/shorts/%s" % (
            v["snippet"]["publishedAt"][:10], v["status"].get("privacyStatus"), s.get("viewCount", "0"),
            s.get("likeCount", "-"), s.get("commentCount", "0"), v["id"], v["snippet"]["title"][:80], v["id"]))


# ---------------------------------------------------------------- analytics (YouTube Analytics API)
ANALYTICS_API = "https://youtubeanalytics.googleapis.com/v2/reports"

TRAFFIC_NAMES = {
    "SHORTS": "Shorts feed", "YT_SEARCH": "YouTube search", "SUBSCRIBER": "Subscribers",
    "RELATED_VIDEO": "Suggested videos", "BROWSE": "Home / browse", "EXT_URL": "Outside websites",
    "NO_LINK_OTHER": "Direct / unknown", "PLAYLIST": "Playlists", "YT_CHANNEL": "Channel page",
    "NOTIFICATION": "Notifications", "YT_OTHER_PAGE": "Other YouTube pages", "HASHTAGS": "Hashtags",
    "SOUND_PAGE": "Sound pages", "END_SCREEN": "End screens", "ANNOTATION": "Cards",
}


def _report(start, end, metrics, dimensions=None, sort=None, max_results=None, filters=None):
    params = {"ids": "channel==MINE", "startDate": start, "endDate": end, "metrics": metrics}
    if dimensions:
        params["dimensions"] = dimensions
    if sort:
        params["sort"] = sort
    if max_results:
        params["maxResults"] = max_results
    if filters:
        params["filters"] = filters
    try:
        r = http("GET", ANALYTICS_API, params=params,
                 headers={"Authorization": "Bearer " + access_token()})
    except YTError as e:
        t = str(e)
        if "accessNotConfigured" in t or "has not been used" in t or "disabled" in t:
            raise YTError("YouTube Analytics API is not turned on. In Google Cloud Console open "
                          "APIs & Services -> Library, search 'YouTube Analytics API' and click Enable, "
                          "wait 2 minutes, then try again.\n(Google said: %s)" % t[:400])
        if "insufficient" in t.lower() or "scope" in t.lower():
            raise YTError("The YouTube sign-in has no analytics permission. "
                          "Double-click 15_connect_youtube.bat to sign in again.")
        raise
    cols = [h["name"] for h in r.get("columnHeaders", [])]
    return [dict(zip(cols, row)) for row in r.get("rows", []) or []]


def _mmss(sec):
    sec = int(round(float(sec or 0)))
    return "%d:%02d" % (sec // 60, sec % 60)


def analytics(days=28):
    """Deep channel analytics for the last N days: watch time, retention, subscribers,
    top videos, traffic sources, countries. YouTube data runs about 2 days behind."""
    from datetime import date, timedelta
    days = max(1, min(int(days), 365))
    end = date.today()
    start = end - timedelta(days=days)
    s, e = start.isoformat(), end.isoformat()
    print("YouTube Analytics | %s to %s (last %d days; the newest 1-2 days may still be empty)\n" % (s, e, days))

    tot = _report(s, e, "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
                        "subscribersGained,subscribersLost,likes,comments,shares")
    if not tot or not tot[0].get("views"):
        print("No views recorded in this period yet.")
    else:
        t = tot[0]
        print("TOTALS")
        print("  Views: %s | Watch time: %.1f hours" % (t["views"], float(t["estimatedMinutesWatched"]) / 60))
        print("  Average view: %s (%.0f%% of the video watched)" % (
            _mmss(t["averageViewDuration"]), float(t["averageViewPercentage"])))
        print("  Subscribers: +%s / -%s (net %+d)" % (
            t["subscribersGained"], t["subscribersLost"], int(t["subscribersGained"]) - int(t["subscribersLost"])))
        print("  Likes %s | Comments %s | Shares %s\n" % (t["likes"], t["comments"], t["shares"]))

    top = _report(s, e, "views,averageViewDuration,averageViewPercentage,likes,subscribersGained",
                  dimensions="video", sort="-views", max_results=10)
    if top:
        ids = [r["video"] for r in top]
        titles = {}
        try:
            for v in api("GET", "/videos", {"part": "snippet", "id": ",".join(ids)}).get("items", []):
                titles[v["id"]] = v["snippet"]["title"]
        except YTError:
            pass
        print("TOP VIDEOS (by views)")
        for i, r in enumerate(top, 1):
            print("  %d. %s views | avg %s | %.0f%% watched | %s likes | +%s subs\n     %s  https://youtube.com/shorts/%s" % (
                i, r["views"], _mmss(r["averageViewDuration"]), float(r["averageViewPercentage"]),
                r["likes"], r["subscribersGained"], titles.get(r["video"], "?")[:70], r["video"]))
        print()

    try:
        src = _report(s, e, "views", dimensions="insightTrafficSourceType", sort="-views")
        if src:
            total = sum(int(r["views"]) for r in src) or 1
            print("WHERE VIEWERS FOUND YOU")
            for r in src[:8]:
                k = r["insightTrafficSourceType"]
                print("  %-22s %6s views (%.0f%%)" % (TRAFFIC_NAMES.get(k, k.title()), r["views"],
                                                     100.0 * int(r["views"]) / total))
            print()
    except YTError as ex:
        print("(traffic sources not available: %s)\n" % ex)

    try:
        ctry = _report(s, e, "views", dimensions="country", sort="-views", max_results=8)
        if ctry:
            print("TOP COUNTRIES")
            print("  " + " | ".join("%s %s" % (r["country"], r["views"]) for r in ctry))
            print()
    except YTError as ex:
        print("(countries not available: %s)\n" % ex)

    try:
        demo = _report(s, e, "viewerPercentage", dimensions="ageGroup,gender", sort="-viewerPercentage")
        if demo:
            print("AUDIENCE (age / gender, % of viewers)")
            print("  " + " | ".join("%s %s %.0f%%" % (r["ageGroup"].replace("age", ""), r["gender"][0].upper(),
                                                       float(r["viewerPercentage"])) for r in demo[:6]))
    except YTError:
        pass  # YouTube hides demographics for small channels


def unanswered_comments(limit=20):
    """Top-level comments on the channel that the channel hasn't replied to (1 quota unit)."""
    ch = _channel()
    me = ch["id"]
    r = api("GET", "/commentThreads", {"part": "snippet,replies", "allThreadsRelatedToChannelId": me,
                                       "maxResults": 50, "order": "time"})
    out = []
    for t in r.get("items", []):
        top = t["snippet"]["topLevelComment"]
        sn = top["snippet"]
        if sn.get("authorChannelId", {}).get("value") == me:
            continue
        replies = t.get("replies", {}).get("comments", [])
        if any(c["snippet"].get("authorChannelId", {}).get("value") == me for c in replies):
            continue
        out.append("comment_id: %s\n  video: https://youtube.com/shorts/%s\n  %s (%s): %s" % (
            top["id"], t["snippet"].get("videoId", "?"), sn.get("authorDisplayName", "?"),
            sn.get("publishedAt", "")[:16].replace("T", " "), sn.get("textOriginal", "")))
        if len(out) >= limit:
            break
    print("\n\n".join(out) if out else "No unanswered comments.")


def reply_comment(comment_id, text):
    """Public reply to a comment (50 quota units)."""
    api("POST", "/comments?part=snippet", json_body={"snippet": {"parentId": comment_id, "textOriginal": text}})
    log("REPLIED to comment %s: %s" % (comment_id, text[:60]))
    print("Reply posted.")


def delete_video(video, confirm=False):
    """Show a video, and delete it from YouTube only when confirm=True (can't be undone)."""
    vid = video_id(video)
    if not vid:
        print("Give a YouTube link or video ID."); return
    items = api("GET", "/videos", {"part": "snippet,statistics,status", "id": vid}).get("items", [])
    if not items:
        print("No video %s on this channel (maybe already deleted)." % vid); return
    v = items[0]; sn, st = v["snippet"], v.get("statistics", {})
    print("Video:   %s" % sn.get("title", ""))
    print("Link:    https://youtube.com/shorts/%s" % vid)
    print("Posted:  %s | privacy: %s" % (sn.get("publishedAt", "")[:10], v.get("status", {}).get("privacyStatus", "?")))
    print("Views:   %s | likes: %s | comments: %s" % (st.get("viewCount", "?"), st.get("likeCount", "?"), st.get("commentCount", "?")))
    if not confirm:
        print("\nNOT deleted yet. Deleting can't be undone - ask Parisa, then call again with confirm=True.")
        return
    api("DELETE", "/videos", {"id": vid})
    log("DELETED video %s (%s)" % (vid, sn.get("title", "")[:60]))
    print("\nDeleted from YouTube.")


def save_details(video_name, title, description="", tags="", privacy="public", ai=True):
    """Write the same-name .txt for a video in ready_youtube."""
    if video_name not in list_ready():
        raise YTError("%s is not in ready_youtube." % video_name)
    title = clean_title(title)
    if not title:
        raise YTError("A title is needed.")
    lines = [title]
    if tags:
        lines.append("tags: " + ", ".join(t.strip().lstrip("#") for t in tags.split(",") if t.strip()))
    lines.append("privacy: " + (privacy or "public"))
    if not ai:
        lines.append("ai: no")
    lines += ["", description.strip()]
    path = os.path.join(READY, os.path.splitext(video_name)[0] + ".txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).strip() + "\n")
    print("Saved %s" % os.path.relpath(path, HERE))

# ---------------------------------------------------------------- main
def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    try:
        if cmd == "login":
            login()
        elif cmd == "check":
            check()
        elif cmd == "upload":
            upload(sys.argv[2] if len(sys.argv) > 2 else None)
        elif cmd == "list":
            show_queue()
        elif cmd == "stats":
            recent_videos(int(sys.argv[2]) if len(sys.argv) > 2 else 10)
        elif cmd == "cover":
            set_thumbnail(sys.argv[2], sys.argv[3])
        elif cmd == "comments":
            unanswered_comments()
        elif cmd == "analytics":
            analytics(int(sys.argv[2]) if len(sys.argv) > 2 else 28)
        else:
            print(__doc__ or "Commands: login, check, upload, list")
    except YTError as e:
        print("\nPROBLEM: %s" % e)
        sys.exit(1)


if __name__ == "__main__":
    clients.banner()
    main()
