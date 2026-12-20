# Upload page + media links for the online version (also runs on your PC for testing).
#   python upload_server.py                      -> http://127.0.0.1:8080 (test on this PC)
#   python upload_server.py --host 0.0.0.0 --port 8080   (on the server, behind Caddy/HTTPS)
# Each client gets a private link: /u/<client>/<upload_key>  (key is in clients/<client>/client.json)
# Parisa's page with all links: /admin/<admin_key>  (key is in app_settings.json)
# /media/<id>/<file> serves videos/photos to Instagram while it publishes (see ig_poster.host_video).
# Only Python's standard library is used.
import argparse, json, os, re, secrets, shutil, sys, threading, time, urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients
try:
    import radar_web          # Content Radar (optional part of the same server)
except Exception as _e:       # keep the upload page working even if the radar files are missing
    radar_web = None
    sys.stderr.write("Content Radar not loaded: %s\n" % _e)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

MEDIA = os.path.join(HERE, "public_media")
MAX_FILE = 1024 * 1024 * 1024          # 1 GB per file
CHUNK = 1024 * 1024
VIDEO = (".mp4", ".mov")
YT_VIDEO = (".mp4", ".mov", ".m4v", ".webm")
JPG = (".jpg", ".jpeg")
KINDS = {
    "reel": ("ready", VIDEO, "Reel"),
    "story": ("ready_story", VIDEO + JPG, "Story"),
    "carousel": ("ready_carousel", VIDEO + JPG, "Carousel"),
    "youtube": ("ready_youtube", YT_VIDEO + (".png",) + JPG, "YouTube Short"),
}
_lock = threading.Lock()


# ---------------------------------------------------------------- keys
def admin_key():
    s = clients.settings()
    if not s.get("admin_key"):
        s["admin_key"] = secrets.token_urlsafe(18)
        clients.save_settings(s)
    return s["admin_key"]


def upload_key(name):
    d = clients.info(name)
    if not d.get("upload_key"):
        d["upload_key"] = secrets.token_urlsafe(18)
        clients.save_info(d, name)
    return d["upload_key"]


def public_url():
    return (clients.settings().get("public_url") or "").rstrip("/")


def link_for(name, base=""):
    return "%s/u/%s/%s" % (base or public_url(), name, upload_key(name))


def check_client(name, key):
    if not clients.exists(name):
        return False
    real = clients.info(name).get("upload_key") or ""
    return bool(real) and secrets.compare_digest(real, key or "")


# ---------------------------------------------------------------- helpers
def safe(s, n=40):
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", (s or "").strip()).strip("_")
    return s[:n] or "post"


def cdir(name, sub):
    return os.path.join(clients.folder(name), sub)


def first_line(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return f.read().strip().split("\n")[0][:90]
    except OSError:
        return ""


def queue(name):
    out = []
    d = cdir(name, "ready")
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.lower().endswith(VIDEO):
            out.append({"kind": "reel", "item": f, "text": first_line(os.path.join(d, os.path.splitext(f)[0] + ".txt"))})
    d = cdir(name, "ready_story")
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.lower().endswith(VIDEO + JPG):
            out.append({"kind": "story", "item": f, "text": ""})
    d = cdir(name, "ready_carousel")
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        p = os.path.join(d, f)
        if os.path.isdir(p):
            n = len([x for x in os.listdir(p) if x.lower().endswith(VIDEO + JPG)])
            out.append({"kind": "carousel", "item": f, "text": "%d slides - %s" % (n, first_line(os.path.join(p, "caption.txt")))})
    d = cdir(name, "ready_youtube")
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.lower().endswith(YT_VIDEO):
            out.append({"kind": "youtube", "item": f, "text": first_line(os.path.join(d, os.path.splitext(f)[0] + ".txt"))})
    return out


def finish(name, data):
    """Move a finished upload from _uploading/ into the right ready folder, with its caption/details."""
    kind, item = data.get("kind"), safe(data.get("item"), 80)
    if kind not in KINDS:
        raise ValueError("Unknown type.")
    stage = os.path.join(cdir(name, "_uploading"), item)
    if not os.path.isdir(stage):
        raise ValueError("Upload not found. Please try again.")
    files = sorted(os.listdir(stage))
    caption = (data.get("caption") or "").strip()
    dest_dir = cdir(name, KINDS[kind][0])
    os.makedirs(dest_dir, exist_ok=True)
    vids = [f for f in files if f.lower().endswith(KINDS[kind][1]) and not f.lower().endswith((".png",) + JPG)]

    if kind == "reel":
        if len(vids) != 1:
            raise ValueError("A Reel needs exactly one video.")
        if not caption:
            raise ValueError("Please write a caption.")
        if len(caption) > 2200:
            raise ValueError("Instagram captions can be max 2200 characters.")
        ext = os.path.splitext(vids[0])[1].lower()
        shutil.move(os.path.join(stage, vids[0]), os.path.join(dest_dir, item + ext))
        with open(os.path.join(dest_dir, item + ".txt"), "w", encoding="utf-8") as f:
            f.write(caption + "\n")
    elif kind == "story":
        if len(files) != 1:
            raise ValueError("A story is one photo (.jpg) or one video.")
        ext = os.path.splitext(files[0])[1].lower()
        shutil.move(os.path.join(stage, files[0]), os.path.join(dest_dir, item + ext))
    elif kind == "carousel":
        if not 2 <= len(files) <= 10:
            raise ValueError("A carousel needs 2 to 10 photos/videos.")
        if not caption:
            raise ValueError("Please write a caption.")
        with open(os.path.join(stage, "caption.txt"), "w", encoding="utf-8") as f:
            f.write(caption + "\n")
        shutil.move(stage, os.path.join(dest_dir, item))
    elif kind == "youtube":
        if len(vids) != 1:
            raise ValueError("A YouTube Short needs exactly one video.")
        title = re.sub(r"[<>]", "", (data.get("title") or "").strip())[:100]
        if not title:
            raise ValueError("Please write a title.")
        ext = os.path.splitext(vids[0])[1].lower()
        shutil.move(os.path.join(stage, vids[0]), os.path.join(dest_dir, item + ext))
        covers = [f for f in files if f.lower().endswith((".png",) + JPG)]
        if covers:
            shutil.move(os.path.join(stage, covers[0]), os.path.join(dest_dir, item + os.path.splitext(covers[0])[1].lower()))
        lines = [title]
        tags = ", ".join(t.strip().lstrip("#") for t in (data.get("tags") or "").split(",") if t.strip())
        if tags:
            lines.append("tags: " + tags)
        lines.append("privacy: " + (data.get("privacy") if data.get("privacy") in ("public", "unlisted", "private") else "public"))
        if not data.get("ai"):
            lines.append("ai: no")
        lines += ["", (data.get("description") or "").strip()]
        with open(os.path.join(dest_dir, item + ".txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines).strip() + "\n")
    if os.path.isdir(stage):
        shutil.rmtree(stage, ignore_errors=True)
    with open(os.path.join(clients.folder(name), "post_log.txt"), "a", encoding="utf-8") as f:
        f.write("%s  [Upload page] ADDED %s %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M"), kind, item))
    return "Added to the %s queue." % KINDS[kind][2]


def remove(name, data):
    kind, item = data.get("kind"), os.path.basename(data.get("item") or "")
    if kind not in KINDS or not item:
        raise ValueError("Unknown item.")
    d = cdir(name, KINDS[kind][0])
    trash = os.path.join(cdir(name, "_removed"), datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(trash, exist_ok=True)
    stem = os.path.splitext(item)[0]
    moved = 0
    for f in os.listdir(d) if os.path.isdir(d) else []:
        if f == item or (kind in ("reel", "youtube") and os.path.splitext(f)[0] == stem):
            shutil.move(os.path.join(d, f), os.path.join(trash, f))
            moved += 1
    if not moved:
        raise ValueError("Not found (maybe it was already posted).")
    return "Removed from the queue."


def cleanup_media(max_age=2 * 86400):
    if not os.path.isdir(MEDIA):
        return
    for d in os.listdir(MEDIA):
        p = os.path.join(MEDIA, d)
        if time.time() - os.path.getmtime(p) > max_age:
            shutil.rmtree(p, ignore_errors=True)


# ---------------------------------------------------------------- web
class Handler(BaseHTTPRequestHandler):
    server_version = "AviationDailyUpload/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s  %s\n" % (datetime.now().strftime("%H:%M:%S"), fmt % args))

    def send(self, code, body, ctype="text/html; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex")
        self.end_headers()
        self.wfile.write(body)

    def js(self, code, obj):
        self.send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def parts(self):
        p = urllib.parse.urlparse(self.path)
        return [urllib.parse.unquote(x) for x in p.path.strip("/").split("/")], urllib.parse.parse_qs(p.query)

    def body_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 100000:
            raise ValueError("Too much text.")
        return json.loads(self.rfile.read(n).decode("utf-8") or "{}")

    # ---- GET / HEAD
    def do_HEAD(self):
        self.do_GET(head=True)

    def do_GET(self, head=False):
        seg, q = self.parts()
        if seg[0] == "media" and len(seg) == 3:
            return self.media(seg[1], seg[2], head)
        if seg[0] == "u" and len(seg) == 3 and check_client(seg[1], seg[2]):
            i = clients.info(seg[1])
            return self.send(200, PAGE.replace("__NAME__", _esc(i["display_name"]))
                             .replace("__AI__", "true" if i.get("ai_made_default") else "false"))
        if seg[0] == "api" and len(seg) == 4 and seg[3] == "queue" and check_client(seg[1], seg[2]):
            return self.js(200, {"queue": queue(seg[1])})
        if seg[0] == "admin" and len(seg) == 2 and secrets.compare_digest(seg[1], admin_key()):
            base = public_url() or "http://%s" % self.headers.get("Host", "127.0.0.1:8080")
            def _topics(n):
                i = clients.info(n)
                return ("✓ " + _esc(i.get("business", "")[:70])) if i.get("business") else "⚠️ not set up"
            rows = "".join('<tr><td><b>%s</b><br><small>%s</small></td><td>%d in queue</td><td><a href="%s">%s</a></td><td><a href="%s">Content Studio</a> · <a href="%s">Dashboard</a></td></tr>' % (
                _esc(clients.label(n)), _topics(n), len(queue(n)), link_for(n, base), link_for(n, base),
                link_for(n, base).replace("/u/", "/radar/", 1), link_for(n, base).replace("/u/", "/dash/", 1)) for n in clients.names())
            return self.send(200, ADMIN.replace("__ROWS__", rows))
        if radar_web and radar_web.handle(self, "GET", seg, q, head):
            return
        if seg == [""]:
            return self.send(200, "<!doctype html><title>Upload</title><p style='font-family:sans-serif'>Private upload service.</p>")
        return self.send(404, "Not found")

    def add_client(self):
        """Admin page form: name + one sentence about the business -> new client with AI-made topics."""
        try:
            d = self.body_json()
            disp = re.sub(r"\s+", " ", str(d.get("display_name") or "")).strip()[:60]
            if len(disp) < 2:
                return self.js(400, {"error": "Write the client's name."})
            with _lock:
                n = clients.create(d.get("short") or disp, disp, auto_post=False)
            import content_profile
            prof, note = content_profile.setup_new(n, str(d.get("business") or ""), d.get("content_lang") or "en",
                                                   (d.get("market") or "US").upper())
            base = public_url() or "http://%s" % self.headers.get("Host", "127.0.0.1:8080")
            up = link_for(n, base)
            return self.js(200, {"client": n, "name": disp, "note": note, "searches": prof["trend_topics"],
                                 "upload": up, "studio": up.replace("/u/", "/radar/", 1), "dash": up.replace("/u/", "/dash/", 1)})
        except RuntimeError as e:
            return self.js(400, {"error": str(e)})
        except (ValueError, OSError) as e:
            return self.js(400, {"error": str(e)})

    def media(self, mid, fname, head):
        p = os.path.join(MEDIA, os.path.basename(mid), os.path.basename(fname))
        if not os.path.isfile(p):
            return self.send(404, "Not found")
        size = os.path.getsize(p)
        ext = os.path.splitext(p)[1].lower()
        ctype = {".mp4": "video/mp4", ".mov": "video/quicktime", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(ext, "application/octet-stream")
        start, end = 0, size - 1
        rng = self.headers.get("Range", "")
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1)); end = int(m.group(2)) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        if head:
            return
        with open(p, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                b = f.read(min(CHUNK, left))
                if not b:
                    break
                self.wfile.write(b)
                left -= len(b)

    # ---- PUT: one file of an upload
    def do_PUT(self):
        seg, q = self.parts()
        if not (seg[0] == "api" and len(seg) == 4 and seg[3] == "file" and check_client(seg[1], seg[2])):
            return self.send(404, "Not found")
        try:
            kind = (q.get("kind") or [""])[0]
            item = safe((q.get("item") or [""])[0], 80)
            fname = os.path.basename((q.get("name") or [""])[0])
            ext = os.path.splitext(fname)[1].lower()
            if kind not in KINDS:
                raise ValueError("Unknown type.")
            if ext not in KINDS[kind][1]:
                if ext == ".png" and kind != "youtube":
                    raise ValueError("Instagram only takes .jpg photos, not .png. Please save the photo as JPG.")
                raise ValueError("%s files can't be used for a %s." % (ext or "These", KINDS[kind][2]))
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_FILE:
                raise ValueError("File is empty or bigger than 1 GB.")
            stage = os.path.join(cdir(seg[1], "_uploading"), item)
            os.makedirs(stage, exist_ok=True)
            idx = int((q.get("idx") or ["0"])[0])
            dest = os.path.join(stage, "%02d_%s%s" % (idx + 1, safe(os.path.splitext(fname)[0], 30), ext))
            tmp = dest + ".part"
            with open(tmp, "wb") as f:
                left = n
                while left > 0:
                    b = self.rfile.read(min(CHUNK, left))
                    if not b:
                        raise ValueError("The upload was interrupted. Please try again.")
                    f.write(b)
                    left -= len(b)
            os.replace(tmp, dest)
            return self.js(200, {"ok": True})
        except ValueError as e:
            return self.js(400, {"error": str(e)})

    # ---- POST: finish / remove
    def do_POST(self):
        seg, q = self.parts()
        if seg[0] == "admin" and len(seg) == 3 and seg[2] == "add" and secrets.compare_digest(seg[1], admin_key()):
            return self.add_client()
        if radar_web and radar_web.handle(self, "POST", seg, q):
            return
        if not (seg[0] == "api" and len(seg) == 4 and check_client(seg[1], seg[2])):
            return self.send(404, "Not found")
        try:
            data = self.body_json()
            with _lock:
                if seg[3] == "finish":
                    return self.js(200, {"message": finish(seg[1], data)})
                if seg[3] == "remove":
                    return self.js(200, {"message": remove(seg[1], data)})
            return self.send(404, "Not found")
        except (ValueError, OSError) as e:
            return self.js(400, {"error": str(e)})


def _esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


ADMIN = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Upload links</title><style>body{font-family:system-ui,sans-serif;margin:24px;color:#1b2430}table{border-collapse:collapse;width:100%}
td{border-bottom:1px solid #ddd;padding:10px;word-break:break-all;vertical-align:top}a{color:#0b5cad}</style></head>
<body><h1>Clients</h1><p>Send each client only their own link. Anyone with a link can add posts to that client's queue.</p>
<table>__ROWS__</table>
<h2 style="margin-top:28px">➕ Add a client</h2>
<form id="add" style="display:grid;gap:10px;max-width:560px">
<label>Client's name<br><input id="aName" required maxlength="60" placeholder="e.g. Muscat Homes" style="width:100%;padding:9px"></label>
<label>What does the business do? (one sentence)<br><textarea id="aBiz" maxlength="300" rows="2" placeholder="e.g. Luxury real-estate agency in Muscat selling villas and apartments" style="width:100%;padding:9px"></textarea></label>
<div style="display:flex;gap:10px;flex-wrap:wrap">
<label>Video language<br><select id="aLang" style="padding:8px"><option value="en">English</option><option value="ar">Arabic</option><option value="fa">Persian</option></select></label>
<label>Search YouTube in<br><select id="aMarket" style="padding:8px"><option value="US">United States</option><option value="GB">United Kingdom</option><option value="AE">UAE</option><option value="SA">Saudi Arabia</option><option value="OM">Oman</option><option value="QA">Qatar</option><option value="KW">Kuwait</option><option value="BH">Bahrain</option><option value="IN">India</option><option value="WORLD">Whole world</option></select></label>
</div>
<button id="aGo" style="padding:11px;font-weight:700;cursor:pointer">Create client (AI sets up its topics, ~15 s)</button>
<div id="aMsg" role="status"></div>
</form>
<script>
document.getElementById("add").onsubmit = async e => {
  e.preventDefault(); const b = document.getElementById("aGo"), m = document.getElementById("aMsg");
  b.disabled = true; b.textContent = "Creating… (~15 s)"; m.textContent = "";
  try {
    const r = await fetch(location.pathname.replace(/[/]$/, "") + "/add", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({display_name: aName.value, business: aBiz.value, content_lang: aLang.value, market: aMarket.value})});
    const j = await r.json(); if (!r.ok) throw new Error(j.error || "Error " + r.status);
    m.innerHTML = "<p>✅ <b></b> created. <span></span></p><p>Searches: <i></i></p><p><a>Content Studio</a> · <a>Dashboard</a> · <a>Upload page</a></p><p>Next on the PC: connect this client's Instagram (button 1) and YouTube (button 15).</p>";
    m.querySelector("b").textContent = j.name; m.querySelector("span").textContent = j.note; m.querySelector("i").textContent = (j.searches || []).join(", ") || "none yet";
    const a = m.querySelectorAll("a"); a[0].href = j.studio; a[1].href = j.dash; a[2].href = j.upload;
    setTimeout(() => location.reload(), 60000);
  } catch (er) { m.textContent = "⚠️ " + er.message; }
  b.disabled = false; b.textContent = "Create client (AI sets up its topics, ~15 s)";
};
</script></body></html>"""

PAGE = open(os.path.join(HERE, "upload_page.html"), encoding="utf-8").read() if os.path.exists(
    os.path.join(HERE, "upload_page.html")) else "<p>upload_page.html is missing</p>"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--links", action="store_true", help="print the upload links and exit")
    ap.add_argument("--open", action="store_true", help="open your links page in the browser")
    ap.add_argument("--open-radar", action="store_true", help="open the active client's Content Radar")
    ap.add_argument("--open-dash", action="store_true", help="open the active client's dashboard")
    ap.add_argument("--open-home", action="store_true", help="open the public home page")
    a = ap.parse_args()
    base = public_url() or "http://%s:%d" % ("127.0.0.1" if a.host == "0.0.0.0" else a.host, a.port)
    print("Upload page for clients:")
    for n in clients.names():
        print("  %-28s %s" % (clients.label(n), link_for(n, base)))
    print("Your page with all links:  %s/admin/%s" % (base, admin_key()))
    if a.links:
        return
    cleanup_media()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print("\nRunning. Keep this window open. Press Ctrl+C to stop.")
    if a.open:
        import webbrowser
        webbrowser.open("%s/admin/%s" % (base, admin_key()))
    if a.open_radar:
        import webbrowser
        webbrowser.open(link_for(clients.current(), base).replace("/u/", "/radar/", 1))
    if a.open_home:
        import webbrowser
        webbrowser.open(base + "/")
    if a.open_dash:
        import webbrowser
        webbrowser.open(link_for(clients.current(), base).replace("/u/", "/dash/", 1))
    srv.serve_forever()


if __name__ == "__main__":
    main()
