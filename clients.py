# Multi-client support.
# Every client (one Instagram account + optional YouTube channel) has its own folder:
#   clients/<name>/config.json         Instagram token
#   clients/<name>/youtube_token.json  YouTube sign-in
#   clients/<name>/client.json         settings (display name, automatic jobs, YouTube category, trend topics)
#   clients/<name>/ready, ready_story, ready_carousel, ready_youtube, posted, stats_history, trends, post_log.txt
# Shared by all clients (in the main folder): client_secret.json (Google app), google_sheets_token.json,
# app_settings.json (YouTube API key for trend search).
import json, os, re, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
CLIENTS = os.path.join(ROOT, "clients")
ACTIVE_FILE = os.path.join(CLIENTS, "active.txt")
SETTINGS = os.path.join(ROOT, "app_settings.json")
DEFAULT = "aviationdaily"
SUBDIRS = ["ready", "ready_story", "ready_carousel", "ready_youtube", "posted", "stats_history", "trends"]

_modules = []
_current = None


def slug(name):
    s = re.sub(r"[^a-z0-9_-]+", "", (name or "").strip().lower().replace(" ", "-"))
    return s[:40]


def names():
    if not os.path.isdir(CLIENTS):
        return []
    return sorted(d for d in os.listdir(CLIENTS)
                  if os.path.isdir(os.path.join(CLIENTS, d)) and not d.startswith((".", "_")))


def exists(name):
    return bool(name) and os.path.isdir(os.path.join(CLIENTS, name))


def saved_active():
    try:
        with open(ACTIVE_FILE, encoding="utf-8") as f:
            n = f.read().strip()
            return n if exists(n) else None
    except OSError:
        return None


def current():
    global _current
    if _current is None:
        env = slug(os.environ.get("AVD_CLIENT", ""))
        _current = env if exists(env) else (saved_active() or DEFAULT)
    return _current


def folder(name=None):
    return os.path.join(CLIENTS, name or current())


def info(name=None):
    name = name or current()
    d = {"name": name, "display_name": name, "auto_post": False, "auto_stats": True, "auto_weekly": True,
         "youtube_category": "19", "trend_topics": []}
    try:
        with open(os.path.join(folder(name), "client.json"), encoding="utf-8") as f:
            d.update(json.load(f))
    except (OSError, ValueError):
        pass
    d["name"] = name
    return d


def save_info(d, name=None):
    name = name or d.get("name") or current()
    with open(os.path.join(folder(name), "client.json"), "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)


def label(name=None):
    i = info(name)
    return "%s (%s)" % (i["display_name"], i["name"]) if i["display_name"] != i["name"] else i["name"]


def create(name, display_name="", auto_post=False, youtube_category="19", trend_topics=None):
    n = slug(name)
    if not n:
        raise RuntimeError("Please give the client a name made of letters or numbers, e.g. globallandscape")
    if exists(n):
        raise RuntimeError("A client called '%s' already exists." % n)
    for sub in SUBDIRS:
        os.makedirs(os.path.join(CLIENTS, n, sub), exist_ok=True)
    save_info({"name": n, "display_name": display_name or name, "auto_post": bool(auto_post),
               "auto_stats": True, "auto_weekly": True, "youtube_category": str(youtube_category),
               "trend_topics": list(trend_topics or [])}, n)
    return n


def register(module):
    """Each program module calls this once; its file paths then follow the chosen client."""
    if module not in _modules:
        _modules.append(module)
    module._set_paths(folder(), info())


def switch(name, remember=False):
    global _current
    n = slug(name)
    if not exists(n):
        raise RuntimeError("No client called '%s'. Clients: %s" % (name, ", ".join(names()) or "none"))
    _current = n
    for m in _modules:
        m._set_paths(folder(n), info(n))
    if remember:
        set_active(n)
    return n


def set_active(name):
    os.makedirs(CLIENTS, exist_ok=True)
    with open(ACTIVE_FILE, "w", encoding="utf-8") as f:
        f.write(name)


def settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(d):
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)


def banner():
    print("=== Client: %s ===" % label())


def _connected(n):
    p = folder(n)
    ig = os.path.exists(os.path.join(p, "config.json"))
    yt = os.path.exists(os.path.join(p, "youtube_token.json"))
    return "Instagram %s, YouTube %s" % ("yes" if ig else "not yet", "yes" if yt else "not yet")


def show_all():
    cur = current()
    print("Clients:")
    for i, n in enumerate(names(), 1):
        d = info(n)
        print("  %d. %s%s  |  %s  |  auto-post %s" % (i, label(n), "   <- active" if n == cur else "",
                                                     _connected(n), "ON" if d.get("auto_post") else "off"))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    if cmd == "show":
        banner()
    elif cmd == "list":
        show_all()
    elif cmd == "choose":
        show_all()
        lst = names()
        a = input("\nType the number or name of the client to work on: ").strip()
        n = lst[int(a) - 1] if a.isdigit() and 0 < int(a) <= len(lst) else slug(a)
        if not exists(n):
            print("No client called '%s'. Nothing changed." % a)
        else:
            set_active(n)
            print("\nActive client is now: %s. All numbered buttons now work on this client." % label(n))
    elif cmd == "add":
        print("NEW CLIENT")
        disp = input("Client's name as people know it (e.g. Global Landscape): ").strip()
        short = slug(input("Short folder name, letters only (Enter = %s): " % slug(disp)).strip() or disp)
        business = input("What does the business do? One sentence (e.g. Luxury real-estate agency in Muscat): ").strip()
        lang = (input("Video language - en / ar / fa (Enter = en): ").strip().lower() or "en")[:2]
        market = (input("Search YouTube in which country - US, GB, AE, SA, OM... or WORLD (Enter = US): ").strip().upper() or "US")
        try:
            n = create(short, disp, auto_post=False)
        except RuntimeError as e:
            print(e)
            sys.exit(1)
        set_active(n)
        print("\nCreated clients\\%s and made it the active client." % n)
        try:
            import content_profile
            print("Setting up the client's topics with AI..."); prof, note = content_profile.setup_new(n, business, lang, market)
            print(note); print("Searches: " + ", ".join(prof["trend_topics"]))
        except Exception as e:  # noqa
            print("Topics not set up (%s). Do it in Content Studio > My topics." % e)
        print("Next: 1) double-click 1_set_token.bat and paste THIS client's Instagram token,")
        print("      2) (optional) 15_connect_youtube.bat and sign in with the client's YouTube channel.")
        print("Daily auto-posting is OFF for new clients. Turn it on in clients\\%s\\client.json (\"auto_post\": true)." % n)
    else:
        print("Commands: show | list | choose | add")
