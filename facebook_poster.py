"""Facebook Page posting for Social Hub. Standard library only. Built 22 Nov 2026.

Uses the same Meta app as facebook_connect.py ("parisa", app id + secret in app_settings.json: fb_app_id, fb_app_secret)
and its own Facebook Login for Business configuration for Page posting:  app_settings.json  fb_pages_config_id
(permissions in that configuration: pages_show_list, pages_read_engagement, pages_manage_posts, pages_manage_engagement,
 read_insights, business_management).
Valid OAuth redirect URIs on the Meta app (Facebook Login for Business > Settings):
    http://localhost:8080/facebook/callback   and   https://<server>/facebook/callback
Each client connects once: clients/<client>/facebook_pages.json  (page tokens from a 60-day user token do not expire)
Queue: clients/<client>/ready_facebook/  name.txt  or  name.jpg/.png + name.txt   -> posted/facebook
History: clients/<client>/facebook_posts.json
Without App Review this works for people who have a role on the Meta app (Parisa). Clients need Advanced Access
(Business Verification + App Review for pages_manage_posts).
"""
import json, mimetypes, os, secrets, shutil, threading, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime

import clients

ROOT = os.path.dirname(os.path.abspath(__file__))
STATES = os.path.join(ROOT, "facebook_states.json")
GRAPH = "https://graph.facebook.com/v26.0"
DIALOG = "https://www.facebook.com/v26.0/dialog/oauth"
LOCAL_BASE = "http://localhost:8080"
IMG = (".jpg", ".jpeg", ".png", ".gif")
MAX_TEXT = 60000
MAX_IMAGE = 10 * 1024 * 1024
_lock = threading.Lock()


class FacebookError(RuntimeError):
    pass


# ---------------------------------------------------------------- settings / files
def app_keys():
    s = clients.settings()
    return (s.get("fb_app_id") or "").strip(), (s.get("fb_app_secret") or "").strip(), (s.get("fb_pages_config_id") or "").strip()


def app_ready():
    a, b, c = app_keys()
    return bool(a and b and c)


def token_file(name=None):
    return os.path.join(clients.folder(name), "facebook_pages.json")


def load(name=None):
    try:
        with open(token_file(name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save(d, name=None):
    with open(token_file(name), "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)


def queue_dir(name=None):
    d = os.path.join(clients.folder(name), "ready_facebook")
    os.makedirs(d, exist_ok=True)
    return d


def history(name=None):
    try:
        with open(os.path.join(clients.folder(name), "facebook_posts.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _add_history(name, item):
    h = [item] + history(name)
    with open(os.path.join(clients.folder(name), "facebook_posts.json"), "w", encoding="utf-8") as f:
        json.dump(h[:60], f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- http
def _req(method, url, params=None, data=None, headers=None, timeout=120):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    r = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return {"error": {"message": str(e)}}


def _err(j):
    e = (j or {}).get("error") or {}
    return e.get("error_user_msg") or e.get("message") or json.dumps(j)[:300]


def _graph(method, path, **params):
    if method == "GET":
        return _req("GET", GRAPH + "/" + path.lstrip("/"), params)
    return _req("POST", GRAPH + "/" + path.lstrip("/"), data=urllib.parse.urlencode(params).encode())


# ---------------------------------------------------------------- sign in
def redirect_uri(base):
    return base.rstrip("/") + "/facebook/callback"


def base_for_host(host):
    h = (host or "").split(":")[0].lower()
    if h in ("", "localhost", "127.0.0.1"):
        return LOCAL_BASE
    return (clients.settings().get("public_url") or "").rstrip("/") or ("https://" + host)


def _states():
    try:
        with open(STATES, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    return {k: v for k, v in d.items() if time.time() - v.get("t", 0) < 900}


def start_url(client, base):
    app_id, _, cfg = app_keys()
    if not (app_id and cfg):
        raise FacebookError("Facebook Page posting isn't set up yet (fb_pages_config_id missing in app_settings.json).")
    state = secrets.token_urlsafe(18)
    with _lock:
        d = _states(); d[state] = {"client": client, "redirect": redirect_uri(base), "t": time.time()}
        with open(STATES, "w", encoding="utf-8") as f:
            json.dump(d, f)
    return DIALOG + "?" + urllib.parse.urlencode({"client_id": app_id, "config_id": cfg, "redirect_uri": redirect_uri(base),
                                                  "response_type": "code", "override_default_response_type": "true", "state": state})


def finish(code, state):
    with _lock:
        d = _states(); st = d.pop(state, None)
        with open(STATES, "w", encoding="utf-8") as f:
            json.dump(d, f)
    if not st:
        raise FacebookError("This sign-in link expired. Press Connect Facebook again.")
    app_id, secret, _ = app_keys()
    tok = _graph("GET", "oauth/access_token", client_id=app_id, client_secret=secret, redirect_uri=st["redirect"], code=code)
    if "access_token" not in tok:
        raise FacebookError("Facebook didn't give a token: " + _err(tok))
    long_ = _graph("GET", "oauth/access_token", grant_type="fb_exchange_token", client_id=app_id,
                   client_secret=secret, fb_exchange_token=tok["access_token"])
    user_token = long_.get("access_token", tok["access_token"])
    expires_in = int(long_.get("expires_in") or tok.get("expires_in") or 0)
    perms = [p["permission"] for p in _graph("GET", "me/permissions", access_token=user_token).get("data", []) if p.get("status") == "granted"]
    me = _graph("GET", "me", fields="name", access_token=user_token)
    acc = _graph("GET", "me/accounts", fields="id,name,access_token,picture{url},tasks", limit=100, access_token=user_token)
    pages = [{"id": p["id"], "name": p.get("name", ""), "access_token": p.get("access_token", ""),
              "picture": ((p.get("picture") or {}).get("data") or {}).get("url", ""), "tasks": p.get("tasks", [])}
             for p in acc.get("data", [])]
    if not pages:
        raise FacebookError("Connected, but no Facebook Page came back. Make sure you choose your Page(s) in the Facebook window. %s" % (_err(acc) if "error" in acc else ""))
    old = load(st["client"]) or {}
    sel = old.get("page_id") if any(p["id"] == old.get("page_id") for p in pages) else pages[0]["id"]
    _save({"user_token": user_token, "user_name": me.get("name", ""), "permissions": perms, "saved_at": int(time.time()),
           "expires_at": int(time.time()) + expires_in if expires_in else 0, "pages": pages, "page_id": sel}, st["client"])
    return st["client"]


def disconnect(name=None):
    p = token_file(name)
    if os.path.exists(p):
        os.replace(p, p + ".old")


def choose_page(page_id, name=None):
    d = load(name)
    if not d or not any(p["id"] == page_id for p in d["pages"]):
        raise FacebookError("That Page isn't connected.")
    d["page_id"] = page_id
    _save(d, name)


def _page(name=None):
    d = load(name)
    if not d:
        raise FacebookError("Facebook isn't connected for this client yet. Press Connect Facebook.")
    for p in d["pages"]:
        if p["id"] == d.get("page_id"):
            return p, d
    raise FacebookError("Choose a Page first.")


def status(name=None):
    d = load(name)
    out = {"app_ready": app_ready(), "connected": False, "queue": queue_list(name)}
    if d:
        p = next((x for x in d["pages"] if x["id"] == d.get("page_id")), None)
        out.update({"connected": bool(p), "user_name": d.get("user_name"), "page_id": d.get("page_id"),
                    "page_name": p and p["name"], "picture": p and p.get("picture"),
                    "pages": [{"id": x["id"], "name": x["name"]} for x in d["pages"]],
                    "can_post": "pages_manage_posts" in d.get("permissions", [])})
    return out


# ---------------------------------------------------------------- posting
def _multipart(fields, file_field, fname, data):
    b = "----SocialHub" + secrets.token_hex(8)
    out = []
    for k, v in fields.items():
        out.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (b, k, v)).encode("utf-8"))
    ctype = mimetypes.guess_type(fname)[0] or "image/jpeg"
    out.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n"
                % (b, file_field, os.path.basename(fname), ctype)).encode("utf-8") + data + b"\r\n")
    out.append(("--%s--\r\n" % b).encode())
    return b"".join(out), "multipart/form-data; boundary=" + b


def post(text, image_bytes=None, image_name="photo.jpg", link="", name=None, source="app"):
    """Publish now on the client's chosen Facebook Page. Returns {"id", "url"}."""
    name = name or clients.current()
    text = (text or "").strip()
    if not text and not image_bytes:
        raise FacebookError("Write something to post.")
    if image_bytes and len(image_bytes) > MAX_IMAGE:
        raise FacebookError("The photo is bigger than 10 MB - please use a smaller one.")
    p, _ = _page(name)
    tok = p["access_token"]
    if image_bytes:
        body, ctype = _multipart({"caption": text, "published": "true", "access_token": tok}, "source", image_name, image_bytes)
        j = _req("POST", "%s/%s/photos" % (GRAPH, p["id"]), data=body, headers={"Content-Type": ctype}, timeout=300)
        pid = j.get("post_id") or (("%s_%s" % (p["id"], j["id"])) if j.get("id") else None)
    else:
        params = {"message": text, "access_token": tok}
        if link:
            params["link"] = link
        j = _graph("POST", "%s/feed" % p["id"], **params)
        pid = j.get("id")
    if not pid:
        msg = _err(j)
        if "permission" in msg.lower() or "pages_manage_posts" in msg:
            msg += " - reconnect Facebook and allow 'Create content on your Page' (pages_manage_posts)."
        raise FacebookError("Facebook refused the post: " + msg)
    url = "https://www.facebook.com/" + pid
    _add_history(name, {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "page": p["name"], "text": text[:300],
                        "photo": bool(image_bytes), "id": pid, "url": url, "source": source})
    return {"id": pid, "url": url}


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
            out.append({"item": f, "photo": True, "text": _read(os.path.join(d, stem + ".txt"))[:200]}); used.add(stem + ".txt")
    for f in files:
        if f.lower().endswith(".txt") and f not in used:
            out.append({"item": f, "photo": False, "text": _read(os.path.join(d, f))[:200]})
    return sorted(out, key=lambda x: x["item"])


def add_to_queue(text, image_bytes=None, image_name="", name=None):
    d = queue_dir(name)
    stem = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(2)
    with open(os.path.join(d, stem + ".txt"), "w", encoding="utf-8") as f:
        f.write((text or "").strip())
    if image_bytes:
        ext = os.path.splitext(image_name or "")[1].lower()
        with open(os.path.join(d, stem + (ext if ext in IMG else ".jpg")), "wb") as f:
            f.write(image_bytes)
    return stem


def remove_from_queue(item, name=None):
    d = queue_dir(name)
    stem = os.path.splitext(os.path.basename(item))[0]
    gone = os.path.join(clients.folder(name), "posted", "removed_facebook")
    os.makedirs(gone, exist_ok=True)
    for f in os.listdir(d):
        if os.path.splitext(f)[0] == stem:
            shutil.move(os.path.join(d, f), os.path.join(gone, f))


def post_next(name=None):
    name = name or clients.current()
    q = queue_list(name)
    if not q:
        return "Nothing waiting in ready_facebook."
    it = q[0]
    d = queue_dir(name)
    stem = os.path.splitext(it["item"])[0]
    img = None
    if it["photo"]:
        with open(os.path.join(d, it["item"]), "rb") as f:
            img = f.read()
    r = post(_read(os.path.join(d, stem + ".txt")), img, it["item"], name=name, source="queue")
    dest = os.path.join(clients.folder(name), "posted", "facebook")
    os.makedirs(dest, exist_ok=True)
    for f in os.listdir(d):
        if os.path.splitext(f)[0] == stem:
            shutil.move(os.path.join(d, f), os.path.join(dest, f))
    return "Posted on Facebook: %s" % r["url"]


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    print("Client:", clients.current())
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "post-next":
            print(post_next())
        else:
            print(json.dumps(status(), indent=2, ensure_ascii=False))
    except FacebookError as e:
        print("Facebook:", e)
