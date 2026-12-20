# Social Hub - desktop app (social media manager).
# One window with buttons for everything the numbered .bat files do.
#   - runs the upload/dashboard/radar server (upload_server.py) in the background on 127.0.0.1:8080
#   - runs a small private control server on 127.0.0.1 (random port + secret token) for the window
#   - opens a real app window with pywebview if installed, otherwise your browser
# Start it with the desktop shortcut made by INSTALL_DESKTOP_APP.bat (no black window).
import json, os, secrets, socket, subprocess, sys, threading, time, urllib.parse, urllib.request, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
sys.path.insert(0, ROOT)

if sys.stdout is None or sys.stderr is None:          # pythonw has no console
    _log = open(os.path.join(ROOT, "desktop_app_log.txt"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or _log
    sys.stderr = sys.stderr or _log

import clients

PAGE_FILE = os.path.join(ROOT, "desktop_page.html")
TOKEN = secrets.token_urlsafe(24)
WEB_PORT = 8080
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# ---------------------------------------------------------------- actions
# kind "run": runs inside the app, output shows in the app.  kind "console": needs typing, opens its own window.
ACTIONS = {
    # Instagram posting
    "post_reel":      ("run", "3_post_next_reel.bat"),
    "post_story":     ("run", "8_post_next_story.bat"),
    "post_carousel":  ("run", "9_post_next_carousel.bat"),
    # YouTube
    "yt_upload":      ("run", "16_upload_next_youtube.bat"),
    "yt_analytics":   ("run", "17_youtube_analytics.bat"),
    "yt_retention":   ("run", "20_youtube_retention.bat"),
    "yt_search":      ("run", "23_youtube_search_words.bat"),
    "yt_ctr":         ("run", "25_youtube_impressions_ctr.bat"),
    # Instagram stats
    "ig_check":       ("run", "2_check_connection.bat"),
    "ig_stats":       ("run", "4_my_stats.bat"),
    "ig_deep":        ("run", "18_instagram_deep_stats.bat"),
    "ig_audience":    ("run", "19_instagram_audience.bat"),
    "growth":         ("run", "21_growth_report.bat"),
    "what_works":     ("run", "24_what_works.bat"),
    "inbox":          ("run", "10_messages_inbox.bat"),
    "comments":       ("console", "5_reply_to_comments.bat"),
    # ideas
    "trends":         ("run", "14_find_trends.bat"),
    "competitors":    ("run", "33_competitor_watch.bat"),
    "ig_competitors": ("run", "36_instagram_competitors.bat"),
    "weekly_report":  ("run", "auto_weekly.bat"),
    "forecast":       ("console", "30_forecast.bat"),
    # automatic jobs (Windows Task Scheduler)
    "auto_post_on":   ("run", "6_turn_on_daily_post.bat"),
    "auto_post_off":  ("run", "7_turn_off_daily_post.bat"),
    "auto_stats_on":  ("run", "22_turn_on_daily_stats.bat"),
    "auto_weekly_on": ("run", "26_turn_on_weekly_report.bat"),
    # connections / setup (need typing or a browser sign-in)
    "set_token":      ("console", "1_set_token.bat"),
    "connect_yt":     ("console", "15_connect_youtube.bat"),
    "connect_fb":     ("console", "32_connect_facebook.bat"),
    "connect_sheets": ("console", "27_connect_google_sheets.bat"),
    "yt_key":         ("console", "13_set_youtube_key.bat"),
    "connect_claude": ("console", "12_connect_to_claude.bat"),
    "add_client":     ("console", "28_add_client.bat"),
    "dm_debug":       ("console", "11_dm_check.bat"),
}

FOLDERS = {"ready": "ready", "ready_story": "ready_story", "ready_carousel": "ready_carousel",
           "ready_youtube": "ready_youtube", "posted": "posted", "client": ""}

JOBS = {}
_job_lock = threading.Lock()


def _env(client):
    e = dict(os.environ)
    e["AVD_CLIENT"] = client
    e["PYTHONIOENCODING"] = "utf-8"
    e["PYTHONUTF8"] = "1"
    return e


def run_action(name, client):
    kind, bat = ACTIONS[name]
    path = os.path.join(ROOT, bat)
    if not os.path.exists(path):
        return {"ok": False, "error": "%s is missing" % bat}
    if kind == "console":
        subprocess.Popen('start "" cmd /c "%s"' % path, shell=True, cwd=ROOT, env=_env(client))
        return {"ok": True, "console": True,
                "message": "Opened '%s' in its own window - follow the steps there." % bat}
    if not _job_lock.acquire(blocking=False):
        busy = [j for j, v in JOBS.items() if v["status"] == "running"]
        return {"ok": False, "error": "Another task is still running (%s). Wait for it to finish." % ", ".join(busy)}
    jid = "%s-%s" % (name, time.strftime("%H%M%S"))
    job = {"id": jid, "name": name, "bat": bat, "client": client, "status": "running",
           "started": time.strftime("%H:%M:%S"), "out": []}
    JOBS[jid] = job

    def worker():
        try:
            p = subprocess.Popen(["cmd", "/c", path] if os.name == "nt" else ["sh", path],
                                 cwd=ROOT, env=_env(client), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
            for raw in iter(p.stdout.readline, b""):
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line.strip().lower().startswith("press any key"):
                    continue
                job["out"].append(line)
            p.wait()
            job["status"] = "done" if p.returncode == 0 else "failed"
        except Exception as e:  # noqa
            job["out"].append("PROBLEM: %s: %s" % (type(e).__name__, e))
            job["status"] = "failed"
        finally:
            job["finished"] = time.strftime("%H:%M:%S")
            _job_lock.release()

    threading.Thread(target=worker, daemon=True).start()
    return {"ok": True, "job": jid}


# ---------------------------------------------------------------- Instagram music (ig_music.py --json)
def music(client, *args):
    """Runs ig_music.py in JSON mode for one client and returns its answer as a dict."""
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        cand = exe[:-len("pythonw.exe")] + "python.exe"
        exe = cand if os.path.exists(cand) else exe
    try:
        p = subprocess.run([exe, os.path.join(ROOT, "ig_music.py"), "--json"] + [str(x) for x in args],
                           cwd=ROOT, env=_env(client), capture_output=True, timeout=90, creationflags=NO_WINDOW)
        out = p.stdout.decode("utf-8", "replace").strip()
        return json.loads(out[out.find("{"):]) if "{" in out else {"ok": False, "error": (p.stderr.decode("utf-8", "replace") or "no answer")[-300:]}
    except Exception as e:  # noqa
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


# ---------------------------------------------------------------- state
def _count(folder, exts):
    try:
        return len([f for f in os.listdir(folder) if f.lower().endswith(exts)])
    except OSError:
        return 0


def _count_dirs(folder):
    try:
        return len([d for d in os.listdir(folder) if os.path.isdir(os.path.join(folder, d))])
    except OSError:
        return 0


def _tail(path, n=12):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return [l.rstrip("\n") for l in f.readlines()[-n:]]
    except OSError:
        return []


def _web_links(client):
    try:
        import upload_server as us
        base = "http://127.0.0.1:%d" % WEB_PORT
        link = us.link_for(client, base)
        return {"upload": link, "dash": link.replace("/u/", "/dash/", 1),
                "radar": link.replace("/u/", "/radar/", 1), "chat": link.replace("/u/", "/chat/", 1), "agents": link.replace("/u/", "/agents/", 1), "niches": link.replace("/u/", "/niches/", 1), "trends": link.replace("/u/", "/trends/", 1), "ads": link.replace("/u/", "/ads/", 1), "reader": link.replace("/u/", "/reader/", 1), "report": link.replace("/u/", "/api/", 1).rstrip("/") + "/report/pdf", "home": base + "/",
                "admin": "%s/admin/%s" % (base, us.admin_key()), "forecast": "http://127.0.0.1:8090/forecast"}
    except Exception as e:  # noqa
        return {"error": str(e)}


def state(client):
    f = clients.folder(client)
    tok = os.path.exists(os.path.join(f, "config.json"))
    return {
        "client": client, "label": clients.label(client),
        "clients": [{"name": n, "label": clients.label(n)} for n in clients.names()],
        "queue": {"ready": _count(os.path.join(f, "ready"), (".mp4", ".mov")),
                  "ready_story": _count(os.path.join(f, "ready_story"), (".jpg", ".jpeg", ".mp4")),
                  "ready_carousel": _count_dirs(os.path.join(f, "ready_carousel")),
                  "ready_youtube": _count(os.path.join(f, "ready_youtube"), (".mp4", ".mov"))},
        "connected": {"instagram": tok,
                      "youtube": os.path.exists(os.path.join(f, "youtube_token.json")),
                      "facebook": os.path.exists(os.path.join(f, "facebook_token.json"))},
        "log": _tail(os.path.join(f, "post_log.txt")),
        "links": _web_links(client),
        "web_server": _port_busy(WEB_PORT),
        "contact": {"url": clients.settings().get("contact_url", ""),
                    "label": clients.settings().get("contact_label", "Contact support")},
    }


# ---------------------------------------------------------------- servers
def _port_busy(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


WEB_VERSION = "facebook-1"      # must match radar_web.VERSION; an older server is restarted


def _web_version():
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/__version" % WEB_PORT, timeout=2) as r:
            return r.read().decode("utf-8", "replace").strip()
    except Exception:  # noqa
        return ""


def _stop_old_web_server():
    """An old copy of the web server (from an earlier Social Hub or a black .bat window) still holds port 8080
    and doesn't know the new pages. Stop it, but only if it is a Python process."""
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, creationflags=NO_WINDOW).stdout
        pids = {l.split()[-1] for l in out.splitlines() if (":%d " % WEB_PORT) in l and "LISTENING" in l}
        stopped = False
        for pid in pids:
            if not pid.isdigit() or int(pid) == os.getpid():
                continue
            info = subprocess.run(["tasklist", "/FI", "PID eq %s" % pid, "/FO", "CSV", "/NH"], capture_output=True, text=True,
                                  creationflags=NO_WINDOW).stdout.lower()
            if "python" in info:
                subprocess.run(["taskkill", "/PID", pid, "/F"], capture_output=True, creationflags=NO_WINDOW)
                print("Stopped an old web server (PID %s)" % pid)
                stopped = True
        if stopped:
            time.sleep(1.5)
        return stopped
    except Exception as e:  # noqa
        print("Could not stop the old web server:", e)
        return False


def start_web_server():
    """The upload page / dashboard / Content Radar / Pingo chat server (same as buttons 29, 31, 33, 34)."""
    if _port_busy(WEB_PORT):
        if _web_version() == WEB_VERSION:
            print("Web server already running on port %d" % WEB_PORT)
            return
        print("An older web server is running on port %d - restarting it" % WEB_PORT)
        if not _stop_old_web_server() or _port_busy(WEB_PORT):
            print("Could not restart it. Close the black windows of buttons 29/31/33/34 (or restart the computer).")
            return
    try:
        import upload_server as us
        try:
            us.cleanup_media()
        except Exception:  # noqa
            pass
        srv = ThreadingHTTPServer(("127.0.0.1", WEB_PORT), us.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print("Web server running on http://127.0.0.1:%d" % WEB_PORT)
    except Exception as e:  # noqa
        print("Could not start the web server:", e)


class Control(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body if isinstance(body, bytes) else (json.dumps(body, ensure_ascii=False) if not isinstance(body, str) else body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _authed(self, q):
        return secrets.compare_digest(self.headers.get("X-Token", "") or q.get("t", [""])[0], TOKEN)

    def _client(self, q):
        c = clients.slug(q.get("client", [""])[0])
        return c if clients.exists(c) else clients.current()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/":
            if q.get("t", [""])[0] != TOKEN:
                return self._send(403, "Forbidden", "text/plain")
            try:
                page = open(PAGE_FILE, encoding="utf-8").read()
            except OSError:
                return self._send(500, "desktop_page.html is missing", "text/plain")
            return self._send(200, page.replace("__TOKEN__", TOKEN), "text/html; charset=utf-8")
        if u.path == "/icon.png":
            p = os.path.join(ROOT, "desktop_icon.png")
            if os.path.exists(p):
                return self._send(200, open(p, "rb").read(), "image/png")
            return self._send(404, "", "text/plain")
        if u.path.startswith("/static/radar/"):       # shared images (moved out of the pages to keep them light)
            name = os.path.basename(u.path)
            p = os.path.join(ROOT, "radar_static", name)
            if name.startswith("brand_") and os.path.isfile(p):
                import mimetypes
                mimetypes.add_type("image/webp", ".webp")
                return self._send(200, open(p, "rb").read(), mimetypes.guess_type(name)[0] or "application/octet-stream")
            return self._send(404, "", "text/plain")
        if not self._authed(q):
            return self._send(403, {"error": "forbidden"})
        if u.path == "/api/state":
            return self._send(200, state(self._client(q)))
        if u.path == "/api/music":
            kind = "sounds" if q.get("kind", [""])[0] == "sounds" else "music"
            return self._send(200, music(self._client(q), "trending", kind, q.get("search", [""])[0][:80]))
        if u.path == "/api/music_ready":
            return self._send(200, music(self._client(q), "ready"))
        if u.path == "/api/job":
            j = JOBS.get(q.get("id", [""])[0])
            if not j:
                return self._send(404, {"error": "no such job"})
            frm = int(q.get("from", ["0"])[0] or 0)
            return self._send(200, {"status": j["status"], "lines": j["out"][frm:], "next": len(j["out"]),
                                    "bat": j["bat"], "started": j["started"], "finished": j.get("finished")})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if not self._authed(q):
            return self._send(403, {"error": "forbidden"})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            data = {}
        client = clients.slug(data.get("client", "")) or clients.current()
        if not clients.exists(client):
            return self._send(400, {"error": "unknown client"})
        if u.path == "/api/run":
            a = data.get("action", "")
            if a not in ACTIONS:
                return self._send(400, {"error": "unknown action"})
            return self._send(200, run_action(a, client))
        if u.path == "/api/music_set":
            v, aid = str(data.get("video", "")), str(data.get("audio_id", ""))
            if not v or not aid.isdigit():
                return self._send(400, {"ok": False, "error": "pick a video and a song"})
            return self._send(200, music(client, "set", v, aid, int(data.get("music_volume", 100)),
                                         int(data.get("video_volume", 100))))
        if u.path == "/api/music_clear":
            return self._send(200, music(client, "clear", str(data.get("video", ""))))
        if u.path == "/api/client":
            clients.set_active(client)
            return self._send(200, {"ok": True, "client": client})
        if u.path == "/api/folder":
            sub = FOLDERS.get(data.get("folder", ""), None)
            if sub is None:
                return self._send(400, {"error": "unknown folder"})
            p = os.path.join(clients.folder(client), sub)
            os.makedirs(p, exist_ok=True)
            if os.name == "nt":
                os.startfile(p)
            return self._send(200, {"ok": True})
        if u.path == "/api/open":
            url = data.get("url", "")
            if url.startswith(("http://127.0.0.1:", "https://")):
                webbrowser.open(url)
                return self._send(200, {"ok": True})
            return self._send(400, {"error": "bad url"})
        return self._send(404, {"error": "not found"})


def start_control():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Control)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def main():
    start_web_server()
    port = start_control()
    url = "http://127.0.0.1:%d/?t=%s" % (port, TOKEN)
    if "--browser" not in sys.argv:
        try:
            import webview  # pip install pywebview
            webview.create_window("Social Hub", url, width=1280, height=860, min_size=(900, 640),
                                  background_color="#0B1633")
            webview.start()
            return
        except Exception as e:  # noqa
            print("App window not available (%s) - opening in the browser instead." % e)
    webbrowser.open(url)
    print("Social Hub is running at", url)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
