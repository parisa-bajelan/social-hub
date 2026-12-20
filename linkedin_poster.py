"""LinkedIn posting for Social Hub (personal LinkedIn profiles). Standard library only. Built 22 Nov 2026.

ONE LinkedIn developer app for the whole Social Hub, its keys in app_settings.json:
    li_client_id, li_client_secret          (52_set_linkedin_app.bat - never paste them in chat)
Products on that app: "Share on LinkedIn" + "Sign In with LinkedIn using OpenID Connect".
Redirect URLs on that app (Auth tab), both:
    http://localhost:8080/linkedin/callback          (Social Hub on the PC)
    https://<server>/linkedin/callback               (online version, = public_url in app_settings.json)
Each client connects their OWN LinkedIn once:  clients/<client>/linkedin_token.json  (~60 days, then reconnect)
Queue for automatic posting: clients/<client>/ready_linkedin/
    name.txt               -> text post
    name.jpg/.png + name.txt  -> photo post with that text
Posted items move to clients/<client>/posted/. History: clients/<client>/linkedin_posts.json

Command line:
    python linkedin_poster.py set-app       save the app's Client ID + Client Secret
    python linkedin_poster.py connect       sign in with the active client's LinkedIn
    python linkedin_poster.py status
    python linkedin_poster.py post-next     post the first item in ready_linkedin
Company Pages (posting as a business) need LinkedIn's Community Management API review - later.
"""
import getpass, json, mimetypes, os, re, secrets, shutil, sys, threading, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone

import clients

ROOT = os.path.dirname(os.path.abspath(__file__))
STATES = os.path.join(ROOT, "linkedin_states.json")
AUTH = "https://www.linkedin.com/oauth/v2/authorization"
TOKEN = "https://www.linkedin.com/oauth/v2/accessToken"
API = "https://api.linkedin.com"
SCOPES = "openid profile email w_member_social"
LOCAL_BASE = "http://localhost:8080"
IMG = (".jpg", ".jpeg", ".png", ".gif")
MAX_TEXT = 3000
MAX_IMAGE = 8 * 1024 * 1024
_lock = threading.Lock()


class LinkedInError(RuntimeError):
    pass


# ---------------------------------------------------------------- settings / files
def app_keys():
    s = clients.settings()
    return (s.get("li_client_id") or "").strip(), (s.get("li_client_secret") or "").strip()


def app_ready():
    a, b = app_keys()
    return bool(a and b)


def save_app(client_id, client_secret):
    s = clients.settings()
    s["li_client_id"], s["li_client_secret"] = client_id.strip(), client_secret.strip()
    clients.save_settings(s)


def token_file(name=None):
    return os.path.join(clients.folder(name), "linkedin_token.json")


def load_token(name=None):
    try:
        with open(token_file(name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def queue_dir(name=None):
    d = os.path.join(clients.folder(name), "ready_linkedin")
    os.makedirs(d, exist_ok=True)
    return d


def history_file(name=None):
    return os.path.join(clients.folder(name), "linkedin_posts.json")


def history(name=None):
    try:
        with open(history_file(name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _add_history(name, item):
    h = [item] + history(name)
    with open(history_file(name), "w", encoding="utf-8") as f:
        json.dump(h[:60], f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- http
def _req(method, url, body=None, headers=None, form=None, raw=None, timeout=60):
    h = dict(headers or {})
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        h["Content-Type"] = "application/json"
    elif raw is not None:
        data = raw
    r = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            txt = resp.read().decode("utf-8", "replace")
            return resp.status, dict(resp.headers), (json.loads(txt) if txt.strip().startswith(("{", "[")) else txt)
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace")
        try:
            j = json.loads(txt)
        except ValueError:
            j = {"message": txt[:400]}
        return e.code, dict(e.headers or {}), j


def _msg(j):
    if isinstance(j, dict):
        return j.get("message") or j.get("error_description") or j.get("error") or json.dumps(j)[:300]
    return str(j)[:300]


def _versions():
    """LinkedIn-Version header values to try, newest first (they retire ~1 year after release)."""
    pinned = (clients.settings().get("li_api_version") or "").strip()
    now = datetime.now(timezone.utc)
    y, m = now.year, now.month
    out = [pinned] if pinned else []
    for _ in range(10):
        out.append("%d%02d" % (y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def _rest(method, path, token, body=None):
    """Call the versioned REST API, stepping back through versions if LinkedIn says one doesn't exist."""
    last = None
    for v in _versions():
        code, hdr, j = _req(method, API + path, body=body, headers={
            "Authorization": "Bearer " + token, "LinkedIn-Version": v, "X-Restli-Protocol-Version": "2.0.0"})
        last = (code, hdr, j)
        if code == 426 or (code == 400 and "version" in _msg(j).lower()):
            continue
        if v and not clients.settings().get("li_api_version") and code < 300:
            s = clients.settings(); s["li_api_version"] = v; clients.save_settings(s)
        return last
    return last


# ---------------------------------------------------------------- sign in
def redirect_uri(base):
    return base.rstrip("/") + "/linkedin/callback"


def base_for_host(host):
    """localhost / 127.0.0.1 -> the PC address registered on the LinkedIn app, otherwise the server's address."""
    h = (host or "").split(":")[0].lower()
    if h in ("", "localhost", "127.0.0.1"):
        return LOCAL_BASE
    pub = (clients.settings().get("public_url") or "").rstrip("/")
    return pub or ("https://" + host)


def _states():
    try:
        with open(STATES, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    now = time.time()
    return {k: v for k, v in d.items() if now - v.get("t", 0) < 900}


def start_url(client, base):
    cid, _ = app_keys()
    if not cid:
        raise LinkedInError("The LinkedIn app isn't set up yet. Run 52_set_linkedin_app.bat on the PC first.")
    state = secrets.token_urlsafe(18)
    with _lock:
        d = _states()
        d[state] = {"client": client, "redirect": redirect_uri(base), "t": time.time()}
        with open(STATES, "w", encoding="utf-8") as f:
            json.dump(d, f)
    return AUTH + "?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": cid, "redirect_uri": redirect_uri(base),
        "state": state, "scope": SCOPES})


def finish(code, state):
    """Called by the callback page. Returns the client name. Saves clients/<client>/linkedin_token.json."""
    with _lock:
        d = _states()
        st = d.pop(state, None)
        with open(STATES, "w", encoding="utf-8") as f:
            json.dump(d, f)
    if not st:
        raise LinkedInError("This sign-in link expired. Press Connect LinkedIn again.")
    cid, secret = app_keys()
    c, _, tok = _req("POST", TOKEN, form={"grant_type": "authorization_code", "code": code,
                                          "redirect_uri": st["redirect"], "client_id": cid, "client_secret": secret})
    if c >= 300 or not isinstance(tok, dict) or "access_token" not in tok:
        raise LinkedInError("LinkedIn didn't give a token: " + _msg(tok))
    access = tok["access_token"]
    c, _, me = _req("GET", API + "/v2/userinfo", headers={"Authorization": "Bearer " + access})
    if c >= 300 or not isinstance(me, dict) or not me.get("sub"):
        raise LinkedInError("Connected, but LinkedIn didn't say who you are: " + _msg(me) +
                            " - check that 'Sign In with LinkedIn using OpenID Connect' is added to the app.")
    data = {"access_token": access, "expires_at": int(time.time()) + int(tok.get("expires_in") or 0),
            "refresh_token": tok.get("refresh_token"), "scope": tok.get("scope", SCOPES),
            "person_urn": "urn:li:person:" + me["sub"], "name": me.get("name") or "",
            "picture": me.get("picture") or "", "email": me.get("email") or "", "saved_at": int(time.time())}
    with open(token_file(st["client"]), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return st["client"]


def disconnect(name=None):
    p = token_file(name)
    if os.path.exists(p):
        os.replace(p, p + ".old")


def status(name=None):
    t = load_token(name)
    out = {"app_ready": app_ready(), "connected": False, "queue": queue_list(name)}
    if t:
        left = (t.get("expires_at") or 0) - time.time()
        out.update({"connected": left > 0, "expired": left <= 0, "name": t.get("name"), "picture": t.get("picture"),
                    "days_left": max(0, int(left // 86400))})
    return out


def _token_or_fail(name=None):
    t = load_token(name)
    if not t:
        raise LinkedInError("LinkedIn is not connected for this client yet. Press Connect LinkedIn.")
    if (t.get("expires_at") or 0) < time.time():
        raise LinkedInError("The LinkedIn sign-in has expired (it lasts ~60 days). Press Connect LinkedIn again.")
    return t


# ---------------------------------------------------------------- posting
_RESERVED = re.compile(r"([\\|{}@\[\]()<>#*_~])")
_ESCAPED = re.compile(r"\\([\\|{}@\[\]()<>#*_~])")
_TEMPLATE = re.compile(r"\{hashtag\|\\?#\|([^{}|]*)\}")
# a hashtag is # + letters/digits/_ (any language) with at least one letter: #AI, #Oman, #عمان - but not #1 or #21
_HASHTAG = re.compile(r"(?<![\w&])#((?=\w*[^\W\d_])\w+)")


def plain_text(text):
    """Undo LinkedIn 'little text' formatting if the text already has it (e.g. written by an AI or escaped once
    before), so it is never escaped twice. Repeats until nothing changes (handles double-escaped text too)."""
    for _ in range(4):
        old = text
        text = _ESCAPED.sub(r"\1", text)
        text = _TEMPLATE.sub(lambda m: "#" + m.group(1), text)
        if text == old:
            break
    return text


def little_text(text):
    """Turn normal text into LinkedIn's 'little text' (used ONLY by /rest/posts 'commentary'), exactly once:
    reserved characters get one backslash, #words become real clickable hashtags, #1 / #21 stay plain text."""
    text = plain_text(text or "")
    out, last = [], 0
    for m in _HASHTAG.finditer(text):
        out.append(_RESERVED.sub(r"\\\1", text[last:m.start()]))
        out.append("{hashtag|\\#|%s}" % _RESERVED.sub(r"\\\1", m.group(1)))
        last = m.end()
    out.append(_RESERVED.sub(r"\\\1", text[last:]))
    return "".join(out)


def _upload_image(t, data, fname):
    owner = t["person_urn"]
    tok = t["access_token"]
    ctype = mimetypes.guess_type(fname)[0] or "image/jpeg"
    c, _, j = _rest("POST", "/rest/images?action=initializeUpload", tok, {"initializeUploadRequest": {"owner": owner}})
    if c < 300 and isinstance(j, dict) and j.get("value", {}).get("uploadUrl"):
        v = j["value"]
        c2, _, j2 = _req("PUT", v["uploadUrl"], raw=data, headers={"Authorization": "Bearer " + tok, "Content-Type": ctype}, timeout=180)
        if c2 >= 300:
            raise LinkedInError("Photo upload failed: " + _msg(j2))
        return "rest", v["image"]
    # older route used by many 'Share on LinkedIn' apps
    c, _, j = _req("POST", API + "/v2/assets?action=registerUpload", headers={"Authorization": "Bearer " + tok}, body={
        "registerUploadRequest": {"recipes": ["urn:li:digitalmediaRecipe:feedshare-image"], "owner": owner,
                                  "serviceRelationships": [{"relationshipType": "OWNER", "identifier": "urn:li:userGeneratedContent"}]}})
    if c >= 300 or not isinstance(j, dict):
        raise LinkedInError("LinkedIn refused the photo: " + _msg(j))
    v = j["value"]
    up = v["uploadMechanism"]["com.linkedin.digitalmedia.uploading.MediaUploadHttpRequest"]["uploadUrl"]
    c2, _, j2 = _req("PUT", up, raw=data, headers={"Authorization": "Bearer " + tok, "Content-Type": ctype}, timeout=180)
    if c2 >= 300:
        raise LinkedInError("Photo upload failed: " + _msg(j2))
    return "v2", v["asset"]


def post(text, image_bytes=None, image_name="photo.jpg", name=None, source="app"):
    """Publish now on the client's personal LinkedIn. Returns {"urn", "url"}."""
    name = name or clients.current()
    text = plain_text((text or "").strip())  # normal text; escaping happens once, only for /rest/posts
    if not text and not image_bytes:
        raise LinkedInError("Write something to post.")
    if len(text) > MAX_TEXT:
        raise LinkedInError("LinkedIn allows up to %d characters - this text has %d." % (MAX_TEXT, len(text)))
    if image_bytes and len(image_bytes) > MAX_IMAGE:
        raise LinkedInError("The photo is bigger than 8 MB - please use a smaller one.")
    t = _token_or_fail(name)
    tok, owner = t["access_token"], t["person_urn"]
    kind, media = _upload_image(t, image_bytes, image_name) if image_bytes else (None, None)

    urn = None
    if kind in (None, "rest"):
        body = {"author": owner, "commentary": little_text(text), "visibility": "PUBLIC",
                "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
                "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}
        if media:
            body["content"] = {"media": {"id": media, "altText": text[:120]}}
        c, hdr, j = _rest("POST", "/rest/posts", tok, body)
        if c < 300:
            urn = {k.lower(): v for k, v in hdr.items()}.get("x-restli-id") or (j.get("id") if isinstance(j, dict) else None)
        elif media:
            raise LinkedInError("LinkedIn refused the post (%s): %s" % (c, _msg(j)))
    if not urn:  # older ugcPosts route
        share = {"shareCommentary": {"text": text}, "shareMediaCategory": "IMAGE" if media else "NONE"}
        if media:
            share["media"] = [{"status": "READY", "media": media}]
        c, hdr, j = _req("POST", API + "/v2/ugcPosts", headers={"Authorization": "Bearer " + tok, "X-Restli-Protocol-Version": "2.0.0"},
                         body={"author": owner, "lifecycleState": "PUBLISHED",
                               "specificContent": {"com.linkedin.ugc.ShareContent": share},
                               "visibility": {"com.linkedin.ugc.MemberNetworkVisibility": "PUBLIC"}})
        if c >= 300:
            if c == 401:
                raise LinkedInError("LinkedIn says the sign-in is no longer valid. Press Connect LinkedIn again.")
            raise LinkedInError("LinkedIn refused the post (%s): %s" % (c, _msg(j)))
        urn = {k.lower(): v for k, v in hdr.items()}.get("x-restli-id") or (j.get("id") if isinstance(j, dict) else "")
    url = "https://www.linkedin.com/feed/update/%s/" % urn if urn else "https://www.linkedin.com/in/me/recent-activity/all/"
    _add_history(name, {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "text": text[:300],
                        "photo": bool(media), "urn": urn, "url": url, "source": source})
    return {"urn": urn, "url": url}


# ---------------------------------------------------------------- queue
def _read(p):
    try:
        with open(p, encoding="utf-8-sig") as f:
            return f.read().strip()
    except OSError:
        return ""


def queue_list(name=None):
    d = queue_dir(name)
    files = sorted(os.listdir(d))
    out, used = [], set()
    for f in files:
        stem, ext = os.path.splitext(f)
        if ext.lower() in IMG:
            out.append({"item": f, "photo": True, "text": _read(os.path.join(d, stem + ".txt"))[:200]})
            used.add(stem + ".txt")
    for f in files:
        if f.lower().endswith(".txt") and f not in used:
            out.append({"item": f, "photo": False, "text": _read(os.path.join(d, f))[:200]})
    return sorted(out, key=lambda x: x["item"])


def add_to_queue(text, image_bytes=None, image_name="", name=None):
    d = queue_dir(name)
    stem = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(2)
    with open(os.path.join(d, stem + ".txt"), "w", encoding="utf-8") as f:
        f.write(plain_text((text or "").strip()))
    if image_bytes:
        ext = os.path.splitext(image_name or "")[1].lower()
        with open(os.path.join(d, stem + (ext if ext in IMG else ".jpg")), "wb") as f:
            f.write(image_bytes)
    return stem


def remove_from_queue(item, name=None):
    d = queue_dir(name)
    stem = os.path.splitext(os.path.basename(item))[0]
    gone = os.path.join(clients.folder(name), "posted", "removed_linkedin")
    os.makedirs(gone, exist_ok=True)
    n = 0
    for f in os.listdir(d):
        if os.path.splitext(f)[0] == stem:
            shutil.move(os.path.join(d, f), os.path.join(gone, f)); n += 1
    return n


def post_next(name=None):
    name = name or clients.current()
    q = queue_list(name)
    if not q:
        return "Nothing waiting in ready_linkedin."
    it = q[0]
    d = queue_dir(name)
    stem = os.path.splitext(it["item"])[0]
    text = _read(os.path.join(d, stem + ".txt"))
    img = None
    if it["photo"]:
        with open(os.path.join(d, it["item"]), "rb") as f:
            img = f.read()
    r = post(text, img, it["item"], name=name, source="queue")
    dest = os.path.join(clients.folder(name), "posted", "linkedin")
    os.makedirs(dest, exist_ok=True)
    for f in os.listdir(d):
        if os.path.splitext(f)[0] == stem:
            shutil.move(os.path.join(d, f), os.path.join(dest, f))
    return "Posted on LinkedIn: %s" % r["url"]


# ---------------------------------------------------------------- command line
def _connect_cli():
    if not app_ready():
        print("First run 52_set_linkedin_app.bat to save the LinkedIn app's keys."); return
    import upload_server, webbrowser
    name = clients.current()
    link = "%s/linkedin/%s/%s" % (LOCAL_BASE, name, upload_server.upload_key(name))
    try:
        urllib.request.urlopen(LOCAL_BASE + "/", timeout=3)
        running = True
    except Exception:
        running = False
    if not running:
        print("Starting the Social Hub web server on this PC (keep this window open while you connect)...")
        srv = upload_server.ThreadingHTTPServer(("127.0.0.1", 8080), upload_server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("Opening the LinkedIn page for client", name, "-> press 'Connect LinkedIn' there.")
    webbrowser.open(link)
    if not running:
        end = time.time() + 600
        while time.time() < end:
            s = status(name)
            if s.get("connected"):
                print("Connected as", s.get("name")); time.sleep(3); return
            time.sleep(2)
        print("Timed out after 10 minutes.")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    print("Client:", clients.current())
    try:
        if cmd == "set-app":
            print("LinkedIn app keys (linkedin.com/developers > your app > Auth tab).")
            print("Type or paste (Ctrl+V or right-click), then press Enter. Never send these in chat.")
            old_id, _ = app_keys()
            cid = input("Client ID%s: " % (" (Enter = keep %s)" % old_id if old_id else "")).strip() or old_id
            sec = input("Client Secret: ").strip()
            if cid and sec:
                save_app(cid, sec)
                print("\nSaved in app_settings.json on this PC (Client ID %s, secret %d characters)." % (cid, len(sec)))
                print("You can close this window now - the secret is not shown again.")
            else:
                print("\nNothing saved - %s was empty. Run this button again." % ("the Client ID" if not cid else "the Client Secret"))
        elif cmd == "connect":
            _connect_cli()
        elif cmd == "post-next":
            print(post_next())
        else:
            print(json.dumps(status(), indent=2, ensure_ascii=False))
    except LinkedInError as e:
        print("LinkedIn:", e)
