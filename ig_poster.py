# Aviation Daily - Instagram Reels poster (free, uses Instagram API with Instagram Login)
# Only uses Python's standard library - nothing to install.
import json, os, re, sys, time, shutil, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

API_VERSION = "v23.0"
IG_BASE = "https://graph.instagram.com/" + API_VERSION
FB_BASE = "https://graph.facebook.com/" + API_VERSION
BASE = IG_BASE


def _use_api(cfg):
    """Instagram-Login tokens (IGAA...) use graph.instagram.com; Facebook-Login tokens (EAA...) use graph.facebook.com."""
    global BASE, IG_UID
    BASE = FB_BASE if cfg.get("api") == "facebook" else IG_BASE
    IG_UID = cfg.get("user_id") if cfg.get("api") == "facebook" else None
    return cfg


IG_UID = None


def _me(path):
    """With a Facebook-Login / system-user token 'me' is the Facebook user, not Instagram:
    swap 'me' for the Instagram account id so every 'me/...' call keeps working."""
    if IG_UID and (path == "me" or path.startswith("me/")):
        return IG_UID + path[2:]
    return path
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients


def _set_paths(base, info=None):
    """All files of the active client live in clients/<name>/ (see clients.py)."""
    global CONFIG, READY, POSTED, LOG, STORY_DIR, CAROUSEL_DIR
    CONFIG = os.path.join(base, "config.json")
    READY = os.path.join(base, "ready")
    POSTED = os.path.join(base, "posted")
    LOG = os.path.join(base, "post_log.txt")
    STORY_DIR = os.path.join(base, "ready_story")
    CAROUSEL_DIR = os.path.join(base, "ready_carousel")


clients.register(sys.modules[__name__])
VIDEO_EXT = (".mp4", ".mov")
DAY = 86400


def now():
    return int(time.time())


def log(msg):
    line = datetime.now().strftime("%Y-%m-%d %H:%M") + "  " + msg
    print(msg)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_config():
    if not os.path.exists(CONFIG):
        print("No Instagram token saved yet for client '%s'. Run 1_set_token.bat first." % clients.current())
        sys.exit(1)
    with open(CONFIG, encoding="utf-8") as f:
        return _use_api(json.load(f))


def save_config(cfg):
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def http(method, url, params=None, data=None, headers=None, body=None, timeout=60):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = dict(headers or {})
    if data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            err = json.loads(raw).get("error", {})
            raw = "%s (code %s)" % (err.get("message", raw), err.get("code"))
        except Exception:
            pass
        raise RuntimeError("Instagram said: " + raw)


# ---------- token ----------
def set_token():
    print("Paste your new Instagram access token, then press Enter:")
    token = input("> ").strip().strip('"')
    if len(token) < 50:
        print("That doesn't look like a full token. Nothing saved.")
        return
    if token.startswith("EAA"):
        return _set_facebook_token(token)
    me = http("GET", IG_BASE + "/me", {"fields": "user_id,username", "access_token": token})
    cfg = {
        "access_token": token,
        "user_id": me["user_id"],
        "username": me["username"],
        "saved_at": now(),
        "refreshed_at": now(),
        "expires_at": now() + 60 * DAY,
    }
    if os.path.exists(CONFIG):
        try:
            prev = load_config().get("username")
        except Exception:
            prev = None
        if prev and prev != me["username"]:
            ok = input("This client was @%s, the new token is @%s. Replace? (y/n): " % (prev, me["username"]))
            if ok.strip().lower() != "y":
                print("Nothing saved.")
                return
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    save_config(cfg)
    print("Token saved for @%s (client: %s). You're connected!" % (me["username"], clients.current()))


def _app_settings():
    try:
        with open(os.path.join(HERE, "app_settings.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _set_facebook_token(token):
    """Token from Graph API Explorer (Facebook Login, app Social Hub). Made long-lived (~60 days)
    and linked to the Instagram account of this client's Facebook Page."""
    s = _app_settings()
    expires = 0
    never = False
    if s.get("fb_app_secret"):
        try:
            d = http("GET", FB_BASE + "/debug_token", {"input_token": token, "access_token": "%s|%s" % (
                s.get("fb_app_id", "1246770448034079"), s["fb_app_secret"])}).get("data", {})
            never = d.get("type") == "SYSTEM_USER" or (d.get("is_valid") and not d.get("expires_at"))
        except RuntimeError:
            pass
    if never:
        print("System-user token found - it never expires.")
    elif s.get("fb_app_secret"):
        try:
            r = http("GET", FB_BASE + "/oauth/access_token", {
                "grant_type": "fb_exchange_token", "client_id": s.get("fb_app_id", "1246770448034079"),
                "client_secret": s["fb_app_secret"], "fb_exchange_token": token})
            token = r.get("access_token", token)
            expires = int(r.get("expires_in") or 0)
        except RuntimeError as e:
            print("Could not make the token long-lived (it will still work for a few hours): %s" % e)
    acc = http("GET", FB_BASE + "/me/accounts", {
        "fields": "name,instagram_business_account{id,username}", "access_token": token})
    found = [(p.get("name"), p["instagram_business_account"]) for p in acc.get("data", [])
             if p.get("instagram_business_account")]
    if not found:
        print("No Instagram account came back with this token. Nothing saved.")
        return
    prev = None
    if os.path.exists(CONFIG):
        try:
            with open(CONFIG, encoding="utf-8") as f:
                prev = json.load(f).get("username")
        except Exception:
            pass
    pick = [f for f in found if f[1].get("username") == prev]
    if not pick:
        print("Instagram accounts on this token:")
        for i, (page, ig) in enumerate(found, 1):
            print("  %d. @%s  (page: %s)" % (i, ig.get("username"), page))
        n = input("Which one is client '%s'? Type the number: " % clients.current()).strip()
        try:
            pick = [found[int(n) - 1]]
        except (ValueError, IndexError):
            print("Nothing saved.")
            return
    page, ig = pick[0]
    cfg = {"api": "facebook", "access_token": token, "user_id": ig["id"], "username": ig.get("username"),
           "page_name": page, "saved_at": now(), "refreshed_at": now(),
           "expires_at": now() + (expires or 60 * DAY), "never_expires": never}
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    save_config(cfg)
    _use_api(cfg)
    days = (expires // DAY) if expires else 0
    print("Token saved for @%s (client: %s, Facebook login%s). You're connected!" % (
        ig.get("username"), clients.current(), (", valid ~%d days" % days) if days else ""))


def refresh_token(cfg, force=False):
    _use_api(cfg)
    if cfg.get("api") == "facebook":
        if cfg.get("never_expires"):
            return cfg
        left = (cfg.get("expires_at", 0) - now()) // DAY
        if left < 7:
            print("Facebook token ends in about %d days - make a new one in Graph API Explorer and run 1_set_token.bat." % max(left, 0))
        return cfg
    age = now() - cfg.get("refreshed_at", 0)
    if not force and age < 3 * DAY:
        return cfg
    try:
        r = http("GET", "https://graph.instagram.com/refresh_access_token",
                 {"grant_type": "ig_refresh_token", "access_token": cfg["access_token"]})
        cfg["access_token"] = r["access_token"]
        cfg["refreshed_at"] = now()
        cfg["expires_at"] = now() + int(r.get("expires_in", 60 * DAY))
        save_config(cfg)
        print("Token renewed automatically (good for another %d days)." % (int(r.get("expires_in", 0)) // DAY))
    except RuntimeError as e:
        # Instagram only allows a refresh once the token is at least 24 hours old
        if force:
            print("Could not renew the token yet: %s" % e)
    return cfg


def check():
    cfg = refresh_token(load_config())
    if cfg.get("api") == "facebook":
        me = http("GET", "%s/%s" % (BASE, cfg["user_id"]), {"fields": "username,media_count",
                                                             "access_token": cfg["access_token"]})
        me["account_type"] = "Business, via Facebook"
    else:
        me = http("GET", BASE + "/me", {"fields": "user_id,username,account_type,media_count",
                                        "access_token": cfg["access_token"]})
    days = (cfg.get("expires_at", 0) - now()) // DAY
    print("Connected to @%s (%s account, %s posts)." % (me["username"], me.get("account_type"), me.get("media_count")))
    if cfg.get("never_expires"):
        print("System-user token: it never expires and is not affected by password changes.")
    elif cfg.get("api") == "facebook":
        print("Token valid for about %d more days (you'll get a warning 7 days before it ends)." % days)
    else:
        print("Token valid for about %d more days (it renews itself whenever you use this program)." % days)
    vids = list_ready()
    print("Videos waiting in the 'ready' folder: %d" % len(vids))



# ---------- temporary free hosting ----------
# Instagram Login apps must give Instagram a public link to the video.
# We put the file on Litterbox (free, no account) for 1 hour; it deletes itself.
def multipart(fields, file_field, file_path):
    boundary = "----AviationDaily" + str(now())
    parts = []
    for k, v in fields.items():
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, v)).encode())
    name = os.path.basename(file_path)
    import mimetypes
    mtype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n" % (boundary, file_field, name, mtype)).encode())
    with open(file_path, "rb") as f:
        parts.append(f.read())
    parts.append(("\r\n--%s--\r\n" % boundary).encode())
    return b"".join(parts), "multipart/form-data; boundary=" + boundary


def _upload(url, fields, file_field, path):
    body, ctype = multipart(fields, file_field, path)
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": ctype, "User-Agent": "Mozilla/5.0 AviationDailyPoster"})
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            return r.read().decode("utf-8", errors="replace").strip()
    except urllib.error.HTTPError as e:
        raise RuntimeError("HTTP %s" % e.code)


def _litterbox(path):
    return _upload("https://litterbox.catbox.moe/resources/internals/api.php",
                   {"reqtype": "fileupload", "time": "1h"}, "fileToUpload", path)


def _tmpfiles(path):
    r = json.loads(_upload("https://tmpfiles.org/api/v1/upload", {}, "file", path))
    url = r["data"]["url"].replace("http://", "https://")
    return url.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1)


def _uguu(path):
    r = json.loads(_upload("https://uguu.se/upload", {}, "files[]", path))
    return r["files"][0]["url"]


def _catbox(path):
    return _upload("https://catbox.moe/user/api.php", {"reqtype": "fileupload"}, "fileToUpload", path)


def _own_server(path):
    """Online version: the upload server itself gives Instagram the file (no outside hosting needed)."""
    base = (clients.settings().get("public_url") or "").rstrip("/")
    if not base:
        return None
    import secrets
    mid = secrets.token_urlsafe(12)
    folder = os.path.join(HERE, "public_media", mid)
    os.makedirs(folder, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(path))
    shutil.copy2(path, os.path.join(folder, name))
    return "%s/media/%s/%s" % (base, mid, name)


def host_video(path):
    errors = []
    try:
        url = _own_server(path)
        if url:
            print("    hosted on our own server")
            return url
    except Exception as e:
        errors.append("own server: %s" % str(e)[:80])
    for name, fn in (("Uguu", _uguu), ("Litterbox", _litterbox), ("Catbox", _catbox), ("tmpfiles", _tmpfiles)):
        try:
            url = fn(path)
            if url.startswith("https://"):
                print("    hosted on %s" % name)
                return url
            errors.append("%s: %s" % (name, url[:80]))
        except Exception as e:
            errors.append("%s: %s" % (name, str(e)[:80]))
        print("    %s didn't work (%s), trying the next one..." % (name, errors[-1].split(": ", 1)[-1]))
    raise RuntimeError("All free hosting services failed: " + " | ".join(errors))


# ---------- posting ----------
def list_ready():
    if not os.path.isdir(READY):
        return []
    return sorted(f for f in os.listdir(READY) if f.lower().endswith(VIDEO_EXT))


def read_caption(video_name):
    stem = os.path.splitext(video_name)[0]
    path = os.path.join(READY, stem + ".txt")
    if not os.path.exists(path):
        return None, None
    with open(path, encoding="utf-8-sig") as f:
        return f.read().strip(), path


def post_one(cfg, video_name):
    # a song chosen with ig_music.py (saved as <name>.audio.json) -> post through the Facebook connection
    if os.path.exists(os.path.join(READY, os.path.splitext(video_name)[0] + ".audio.json")):
        import ig_music
        return ig_music.post_one(video_name)
    video_path = os.path.join(READY, video_name)
    caption, caption_path = read_caption(video_name)
    if caption is None:
        print("SKIPPED %s - no caption file. Add %s.txt next to it." % (video_name, os.path.splitext(video_name)[0]))
        return False
    token, uid = cfg["access_token"], cfg["user_id"]
    size = os.path.getsize(video_path)
    print("\nPosting %s (%.1f MB)..." % (video_name, size / 1e6))

    # 1. put the video on free temporary hosting (deletes itself after 1 hour)
    print("  Uploading video to temporary hosting...")
    video_url = host_video(video_path)

    # 2. tell Instagram to fetch it and create the Reel
    print("  Sending it to Instagram...")
    c = http("POST", "%s/%s/media" % (BASE, uid), data={
        "media_type": "REELS", "video_url": video_url, "caption": caption,
        "share_to_feed": "true", "access_token": token})
    cid = c["id"]

    # 3. wait for Instagram to process it
    print("  Instagram is processing the video", end="", flush=True)
    for _ in range(90):  # up to ~15 minutes
        s = http("GET", "%s/%s" % (BASE, cid), {"fields": "status_code,status", "access_token": token})
        code = s.get("status_code")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError("Processing failed: %s | video link: %s" % (s, video_url))
        print(".", end="", flush=True)
        time.sleep(10)
    else:
        raise RuntimeError("Instagram took too long to process the video. Try again later.")
    print(" done")

    # 4. publish
    p = http("POST", "%s/%s/media_publish" % (BASE, uid), data={"creation_id": cid, "access_token": token})
    media_id = p["id"]
    link = ""
    try:
        link = http("GET", "%s/%s" % (BASE, media_id), {"fields": "permalink", "access_token": token}).get("permalink", "")
    except RuntimeError:
        pass

    # 5. move the files to 'posted' so they never get posted twice
    os.makedirs(POSTED, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_")
    shutil.move(video_path, os.path.join(POSTED, stamp + video_name))
    shutil.move(caption_path, os.path.join(POSTED, stamp + os.path.basename(caption_path)))
    log("POSTED %s  %s" % (video_name, link))
    return True


def post(all_videos=False):
    cfg = refresh_token(load_config())
    vids = list_ready()
    if not vids:
        print("The 'ready' folder is empty. Put a video + its caption .txt in it first.")
        return
    for v in (vids if all_videos else vids[:1]):
        try:
            post_one(cfg, v)
        except RuntimeError as e:
            log("FAILED %s - %s" % (v, e))
    left = len(list_ready())
    print("\nVideos still waiting in 'ready': %d" % left)


# ---------- stats ----------
def _get(path, params, token):
    params = dict(params); params["access_token"] = token
    return http("GET", "%s/%s" % (BASE, _me(path)), params)


def stats(limit=10):
    cfg = refresh_token(load_config())
    t = cfg["access_token"]
    me = _get("me", {"fields": "username,followers_count,follows_count,media_count"}, t)
    print("@%s  |  followers: %s  |  posts: %s\n" % (me["username"], me.get("followers_count", "?"), me.get("media_count", "?")))
    media = _get("me/media", {"fields": "id,caption,media_type,media_product_type,permalink,timestamp,like_count,comments_count",
                              "limit": limit}, t).get("data", [])
    print("%-11s %7s %7s %6s %6s %6s %6s  %s" % ("DATE", "VIEWS", "REACH", "LIKES", "COMM", "SHARE", "SAVED", "CAPTION"))
    for m in media:
        row = {}
        try:
            ins = _get(m["id"] + "/insights", {"metric": "views,reach,shares,saved"}, t).get("data", [])
            row = {i["name"]: i["values"][0]["value"] for i in ins}
        except RuntimeError as e:
            if "permission" in str(e).lower():
                print("(Views/reach need the 'instagram_business_manage_insights' permission on your token.)")
                return
        cap = (m.get("caption") or "").split("\n")[0][:40]
        print("%-11s %7s %7s %6s %6s %6s %6s  %s" % (m["timestamp"][:10], row.get("views", "-"), row.get("reach", "-"),
              m.get("like_count", "-"), m.get("comments_count", "-"), row.get("shares", "-"), row.get("saved", "-"), cap))


# ---------- comments ----------
def comments(limit=10):
    cfg = refresh_token(load_config())
    t = cfg["access_token"]
    media = _get("me/media", {"fields": "id,caption,comments_count", "limit": limit}, t).get("data", [])
    found = False
    for m in media:
        if not m.get("comments_count"):
            continue
        cs = _get(m["id"] + "/comments", {"fields": "id,text,username,timestamp,replies{username}"}, t).get("data", [])
        for c in cs:
            if any(r.get("username") == cfg["username"] for r in c.get("replies", {}).get("data", [])):
                continue  # already answered
            found = True
            print("\nPost: %s" % (m.get("caption") or "").split("\n")[0][:60])
            print("  @%s: %s" % (c.get("username", "?"), c.get("text", "")))
            ans = input("  Your reply (Enter = skip): ").strip()
            if ans:
                http("POST", "%s/%s/replies" % (BASE, c["id"]), data={"message": ans, "access_token": t})
                print("  Reply sent.")
    if not found:
        print("No unanswered comments on your last %d posts." % limit)


# ---------- stories & carousels ----------
IMG_EXT = (".jpg", ".jpeg")


def is_video(p):
    return p.lower().endswith(VIDEO_EXT)


def make_container(uid, token, fields):
    fields = dict(fields); fields["access_token"] = token
    return http("POST", "%s/%s/media" % (BASE, uid), data=fields)["id"]


def wait_ready(cid, token):
    for _ in range(90):
        s = http("GET", "%s/%s" % (BASE, cid), {"fields": "status_code,status", "access_token": token})
        if s.get("status_code") == "FINISHED":
            return
        if s.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError("Processing failed: %s" % s)
        print(".", end="", flush=True)
        time.sleep(5)
    raise RuntimeError("Instagram took too long to process the file.")


def publish(uid, token, cid):
    mid = http("POST", "%s/%s/media_publish" % (BASE, uid), data={"creation_id": cid, "access_token": token})["id"]
    try:
        return http("GET", "%s/%s" % (BASE, mid), {"fields": "permalink", "access_token": token}).get("permalink", "")
    except RuntimeError:
        return ""


def move_done(paths):
    os.makedirs(POSTED, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_")
    for p in paths:
        shutil.move(p, os.path.join(POSTED, stamp + os.path.basename(p)))


def story(name=None):
    cfg = refresh_token(load_config()); t, uid = cfg["access_token"], cfg["user_id"]
    os.makedirs(STORY_DIR, exist_ok=True)
    files = sorted(f for f in os.listdir(STORY_DIR) if f.lower().endswith(VIDEO_EXT + IMG_EXT))
    if not files:
        print("The 'ready_story' folder is empty. Put a .jpg photo or .mp4 video (vertical 9:16) in it.")
        return
    if name and name not in files:
        raise RuntimeError("'%s' is not in the 'ready_story' folder." % name)
    name = name or files[0]; path = os.path.join(STORY_DIR, name)
    print("Posting story %s..." % name)
    url = host_video(path)
    key = "video_url" if is_video(name) else "image_url"
    cid = make_container(uid, t, {"media_type": "STORIES", key: url})
    print("  Instagram is processing", end="", flush=True); wait_ready(cid, t); print(" done")
    publish(uid, t, cid)
    move_done([path])
    log("STORY POSTED %s" % name)
    print("Stories still waiting: %d" % (len(files) - 1))


def carousel(name=None):
    cfg = refresh_token(load_config()); t, uid = cfg["access_token"], cfg["user_id"]
    os.makedirs(CAROUSEL_DIR, exist_ok=True)
    albums = sorted(d for d in os.listdir(CAROUSEL_DIR) if os.path.isdir(os.path.join(CAROUSEL_DIR, d)))
    if not albums:
        print("No carousel found. Make a folder inside 'ready_carousel' with 2-10 .jpg/.mp4 files and caption.txt")
        return
    if name:
        if name not in albums:
            raise RuntimeError("'%s' is not a folder in 'ready_carousel'." % name)
        albums = [name]
    album = os.path.join(CAROUSEL_DIR, albums[0])
    items = sorted(f for f in os.listdir(album) if f.lower().endswith(VIDEO_EXT + IMG_EXT))
    cap_path = os.path.join(album, "caption.txt")
    if not 2 <= len(items) <= 10:
        print("A carousel needs 2 to 10 photos/videos. '%s' has %d." % (albums[0], len(items))); return
    if not os.path.exists(cap_path):
        print("Add caption.txt inside the '%s' folder." % albums[0]); return
    with open(cap_path, encoding="utf-8-sig") as f:
        caption = f.read().strip()
    print("Posting carousel '%s' (%d slides)..." % (albums[0], len(items)))
    children = []
    for i, it in enumerate(items, 1):
        print("  slide %d: %s" % (i, it))
        url = host_video(os.path.join(album, it))
        fields = {"is_carousel_item": "true"}
        if is_video(it):
            fields.update({"media_type": "VIDEO", "video_url": url})
        else:
            fields["image_url"] = url
        cid = make_container(uid, t, fields)
        if is_video(it):
            print("    processing", end="", flush=True); wait_ready(cid, t); print(" done")
        children.append(cid)
    parent = make_container(uid, t, {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption})
    print("  Instagram is processing the carousel", end="", flush=True); wait_ready(parent, t); print(" done")
    link = publish(uid, t, parent)
    os.makedirs(POSTED, exist_ok=True)
    shutil.move(album, os.path.join(POSTED, datetime.now().strftime("%Y-%m-%d_") + albums[0]))
    log("CAROUSEL POSTED %s  %s" % (albums[0], link))


# ---------- direct messages ----------
def _get_all_conversations(t, want=10, max_pages=15):
    r = _get("me/conversations", {"platform": "instagram", "fields": "id,updated_time"}, t)
    out = list(r.get("data", []))
    pages = 0
    while len(out) < want and pages < max_pages and r.get("paging", {}).get("next"):
        r = http("GET", r["paging"]["next"])
        out += r.get("data", [])
        pages += 1
    return out[:want]


def inbox(limit=10):
    cfg = refresh_token(load_config()); t = cfg["access_token"]; me_id = cfg["user_id"]
    convs = _get_all_conversations(t, want=limit)
    if not convs:
        print("No conversations found.")
        print("(Check: Instagram app > Settings > Messages and story replies > Message controls >")
        print(" Connected tools > 'Allow access to messages' must be ON.)")
        return
    for c in convs:
        msgs = _get(c["id"], {"fields": "messages.limit(3){id,created_time,from,message}"}, t).get("messages", {}).get("data", [])
        if not msgs:
            continue
        last = msgs[0]
        sender = last.get("from", {})
        if str(sender.get("id")) == str(me_id):
            continue  # last message was ours - already answered
        print("\n@%s  (%s)" % (sender.get("username", "?"), last.get("created_time", "")[:16].replace("T", " ")))
        for m in reversed(msgs):
            who = "You" if str(m.get("from", {}).get("id")) == str(me_id) else "@" + m.get("from", {}).get("username", "?")
            print("   %s: %s" % (who, m.get("message") or "[photo/video/sticker]"))
        ans = input("  Your reply (Enter = skip): ").strip()
        if ans:
            try:
                http("POST", "%s/me/messages" % BASE, body=json.dumps({"recipient": {"id": sender["id"]}, "message": {"text": ans}}).encode(),
                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + t})
                print("  Sent.")
            except RuntimeError as e:
                print("  Not sent: %s" % e)
                print("  (Instagram only allows replies within 24 hours of their last message.)")
    print("\nDone - no more unanswered messages.")


def dm_debug():
    cfg = refresh_token(load_config()); t = cfg["access_token"]; uid = cfg["user_id"]
    tests = [
        ("me/conversations platform=instagram", "me/conversations", {"platform": "instagram"}),
        ("uid/conversations platform=instagram", "%s/conversations" % uid, {"platform": "instagram"}),
        ("me/conversations (no platform)", "me/conversations", {}),
        ("me/conversations folder=other", "me/conversations", {"platform": "instagram", "folder": "other"}),
    ]
    found = _get_all_conversations(t, want=10)
    print("After following all pages: %d conversation(s) found" % len(found))
    for label, path, p in tests[:0]:
        try:
            r = _get(path, p, t)
            print("[%s] -> %s" % (label, json.dumps(r)[:300]))
        except RuntimeError as e:
            print("[%s] -> ERROR %s" % (label, str(e)[:300]))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    clients.banner()
    try:
        if cmd == "set-token":
            set_token()
        elif cmd == "check":
            check()
        elif cmd == "refresh":
            refresh_token(load_config(), force=True)
        elif cmd == "story":
            story()
        elif cmd == "carousel":
            carousel()
        elif cmd == "dm-debug":
            dm_debug()
        elif cmd == "inbox":
            inbox()
        elif cmd == "stats":
            stats()
        elif cmd == "comments":
            comments()
        elif cmd == "post":
            post(all_videos="--all" in sys.argv)
        else:
            print("Commands: set-token | check | refresh | post [--all]")
    except RuntimeError as e:
        print("\nPROBLEM: %s" % e)
    except urllib.error.URLError as e:
        print("\nNo internet connection to Instagram: %s" % e)
