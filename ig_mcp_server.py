# Aviation Daily - Instagram connector for Claude (local MCP server)
# Claude Desktop starts this file by itself. You never need to run it.
# It reuses ig_poster.py, so the .bat files keep working too.
import os, sys, io, json, threading
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(HERE)

import ig_poster as ig
import trend_finder as tf
import youtube_poster as yt
import deep_stats as ds
import weekly_report as wr
import competitor_watch as cw
import ig_music as im
import ig_competitors as ic
import video_reader as vr
import clients
from mcp.server.fastmcp import FastMCP

# ---------- capture what ig_poster prints ----------
# The connection to Claude uses the normal output channel, so ig_poster's
# print() is redirected into a buffer and sent back as the tool's answer.
_local = threading.local()


def _print(*args, sep=" ", end="\n", file=None, flush=False):
    text = sep.join(str(a) for a in args) + end
    buf = getattr(_local, "buf", None)
    (buf if buf is not None else sys.stderr).write(text)


def _no_input(prompt=""):
    raise RuntimeError("This step needs typing in a window. Use the .bat file for it.")


ig.print = _print
tf.print = _print  # keep trend_finder's progress lines off the protocol channel
yt.print = _print
ds.print = _print
wr.print = _print
cw.print = _print
im.print = _print
ic.print = _print
clients.print = _print
ig.input = _no_input


def _call(fn, *a, buf=None, **kw):
    """Run fn, collect its printed output + return value, never crash."""
    _local.buf = buf if buf is not None else io.StringIO()
    try:
        r = fn(*a, **kw)
        if isinstance(r, str) and r:
            _local.buf.write(r)
    except SystemExit:
        pass
    except RuntimeError as e:  # includes yt.YTError
        _local.buf.write("\nPROBLEM: %s" % e)
    except Exception as e:  # network errors etc.
        _local.buf.write("\nPROBLEM: %s: %s" % (type(e).__name__, e))
    out = _local.buf.getvalue().strip()
    _local.buf = None
    return "[Client: %s]\n%s" % (clients.label(), out or "Done.")


def _cfg():
    return ig.refresh_token(ig.load_config())


# ---------- background jobs (posting can take several minutes) ----------
JOBS = {}
_post_lock = threading.Lock()


def _start_job(kind, target, fn):
    if not _post_lock.acquire(blocking=False):
        running = [j for j, v in JOBS.items() if v["status"] == "running"]
        return "Another post is still being published (%s). Check it with job_status first." % ", ".join(running)
    jid = "%s-%s" % (kind, datetime.now().strftime("%H%M%S"))
    buf = io.StringIO()
    JOBS[jid] = {"kind": kind, "target": target, "client": clients.current(), "status": "running",
                 "started": datetime.now().strftime("%H:%M:%S"), "buf": buf}

    def worker():
        try:
            out = _call(fn, buf=buf)
            JOBS[jid]["status"] = "failed" if "PROBLEM:" in out else "done"
        finally:
            JOBS[jid]["finished"] = datetime.now().strftime("%H:%M:%S")
            _post_lock.release()

    threading.Thread(target=worker, daemon=True).start()
    return ("[Client: " + clients.label() + "]\nStarted publishing %s '%s' (job id: %s). It usually takes 1-5 minutes. "
            "Call job_status to see when it's live." % (kind, target, jid))


def _logged(kind, target, fn):
    def run():
        try:
            fn()
        except RuntimeError as e:
            ig.log("FAILED %s %s - %s" % (kind, target, e))
            raise
    return run


mcp = FastMCP(
    "aviationdaily-instagram",
    instructions=(
        "Tools for the Instagram accounts and YouTube channels Parisa manages, running on her own computer. "
        "MULTI-CLIENT: every account is a 'client' (aviationdaily = her own @aviationdaily.facts). All tools work on "
        "the ACTIVE client, and every answer starts with [Client: ...]. Use list_clients to see them and use_client "
        "to switch. Before posting, replying or sending anything, tell Parisa which client it is for. "
        "Posting, replying to comments and sending DMs are public and can't be undone: always show "
        "Parisa exactly what will be posted or sent and get her OK before calling post_reel, post_story, "
        "post_carousel, reply_to_comment or send_message. Posting runs in the background; follow up "
        "with job_status. find_trends searches YouTube for what is going viral in any niche "
        "(uses free YouTube quota, ~250 units per topic, runs in the background); latest_trends re-reads the last search for free. "
        "The youtube_* tools manage the active client's YouTube channel: queue in 'ready_youtube', "
        "youtube_upload publishes, youtube_reply_to_comment replies. Same rule: show her the exact title/description "
        "or reply text and get her OK before youtube_upload or youtube_reply_to_comment. "
        "Content Studio (radar_* tools, no news): keeps the client's content ideas + a calendar; radar_add_idea saves a new "
        "idea. When Parisa says 'write Content Studio idea <id>', call radar_get_idea, write accurate content "
        "following the brief and the client's rules, show it to her, and save it with radar_write_idea. "
        "Competitor Watch (competitor_* tools): the active client's competitor YouTube channels, saved nightly; "
        "competitor_report shows growth, posting rate, median views and OUTLIER videos (proven ideas) vs our channel. "
        "Instagram music (music_* tools): music_trending lists Instagram's trending/licensed songs (audio_id); "
        "music_set_for_reel attaches one to a Reel in 'ready', then post_reel/auto-post publishes it with that song. "
        "Show Parisa the song and get her OK first. Instagram competitors (ig_competitor_* tools): public Business/"
        "Creator accounts via Business Discovery - followers, median likes and OUTLIER posts."
    ),
)


# ---------- clients ----------
@mcp.tool()
def list_clients() -> str:
    """List all clients (Instagram/YouTube accounts this program manages), which one is active,
    whether Instagram and YouTube are connected for each, and whether daily auto-posting is on."""
    return _call(clients.show_all)


@mcp.tool()
def use_client(name: str, remember: bool = True) -> str:
    """Switch the active client. All other tools then work on that client's account, queue and stats.
    remember=True also makes it the active client for the numbered .bat buttons."""
    def f():
        if not _post_lock.acquire(blocking=False):
            return "A post is still being published. Wait until job_status says done, then switch."
        try:
            n = clients.switch(name, remember=remember)
        finally:
            _post_lock.release()
        return "Active client is now %s." % clients.label(n)
    return _call(f)


@mcp.tool()
def add_client(name: str, display_name: str = "", business: str = "", content_lang: str = "en", market: str = "US",
               trend_topics: str = "", youtube_category: str = "19") -> str:
    """Create a new client folder (clients/<name>/ with its own queue folders and stats) and make it active.
    name: short folder name, letters/numbers (e.g. globallandscape). display_name: e.g. 'Global Landscape'.
    business: ONE sentence about what the business does - the AI then sets up its topics (searches, topic words,
    block words) so trends and ideas fit it. content_lang en|ar|fa. market: US, GB, AE, SA, OM... or WORLD.
    trend_topics: optional comma-separated searches (override the AI's). youtube_category: 19 Travel, 26 Howto & Style,
    22 People & Blogs, 28 Science & Tech. Daily auto-posting starts OFF. Afterwards Parisa must run
    1_set_token.bat (client's Instagram token) and, if needed, 15_connect_youtube.bat."""
    def f():
        n = clients.create(name, display_name, auto_post=False, youtube_category=youtube_category,
                           trend_topics=[t.strip() for t in trend_topics.split(",") if t.strip()])
        clients.switch(n, remember=True)
        import content_profile
        prof, note = content_profile.setup_new(n, business, content_lang, market)
        if trend_topics.strip():
            prof = content_profile.save({"trend_topics": [t.strip() for t in trend_topics.split(",") if t.strip()]}, n)
        return ("Created client %s and made it active. %s Searches: %s. Next: double-click 1_set_token.bat and paste "
                "this client's Instagram token; optional: 15_connect_youtube.bat for its YouTube channel."
                % (clients.label(n), note, ", ".join(prof["trend_topics"]) or "none yet"))
    return _call(f)


@mcp.tool()
def client_settings(auto_post: str = "", auto_stats: str = "", auto_weekly: str = "", display_name: str = "",
                    trend_topics: str = "", youtube_category: str = "") -> str:
    """Show or change the ACTIVE client's settings. Leave a field empty to keep it. auto_post/auto_stats/
    auto_weekly: 'on' or 'off' (daily 19:30 post, nightly 23:00 stats snapshot, Friday 21:00 Google Sheets report).
    Get Parisa's OK before turning auto_post on."""
    def f():
        d = clients.info()
        for k, v in (("auto_post", auto_post), ("auto_stats", auto_stats), ("auto_weekly", auto_weekly)):
            if v.strip():
                d[k] = v.strip().lower() in ("on", "true", "yes", "1")
        if display_name.strip():
            d["display_name"] = display_name.strip()
        if trend_topics.strip():
            d["trend_topics"] = [t.strip() for t in trend_topics.split(",") if t.strip()]
        if youtube_category.strip():
            d["youtube_category"] = youtube_category.strip()
        clients.save_info(d)
        clients.switch(clients.current())
        return json.dumps(d, ensure_ascii=False, indent=2)
    return _call(f)


@mcp.tool()
def upload_link() -> str:
    """The ACTIVE client's private upload-page link (where the client adds Reels, stories, carousels and
    YouTube Shorts to the queue). Only share it with that client."""
    def f():
        import upload_server as us
        base = us.public_url()
        link = us.link_for(clients.current(), base or "http://127.0.0.1:8080")
        return link + ("" if base else "\n(This is the test link on Parisa's PC. It works only while 29_upload_page.bat is running.)")
    return _call(f)


# ---------- account ----------
@mcp.tool()
def check_connection() -> str:
    """Check the Instagram connection: account name, number of posts, how many days the token
    is still valid (it renews itself), and how many Reels are waiting in the queue."""
    return _call(ig.check)


@mcp.tool()
def recent_activity(lines: int = 20) -> str:
    """Show the last lines of post_log.txt: what was posted (with links) and what failed."""
    def f():
        if not os.path.exists(ig.LOG):
            return "Nothing posted yet."
        with open(ig.LOG, encoding="utf-8") as fh:
            return "".join(fh.readlines()[-max(1, lines):])
    return _call(f)


# ---------- queue ----------
def _first_line(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return fh.read().strip().split("\n")[0][:80]
    except OSError:
        return None


@mcp.tool()
def list_queue() -> str:
    """List everything waiting to be posted: Reels in 'ready' (with their caption), stories in
    'ready_story' and carousel folders in 'ready_carousel'. Items post in alphabetical order."""
    def f():
        out = ["REELS (ready folder):"]
        vids = ig.list_ready()
        for v in vids:
            cap = _first_line(os.path.join(ig.READY, os.path.splitext(v)[0] + ".txt"))
            out.append("  - %s | caption: %s" % (v, cap if cap is not None else "MISSING (won't post)"))
        if not vids:
            out.append("  (empty)")
        out.append("STORIES (ready_story folder):")
        os.makedirs(ig.STORY_DIR, exist_ok=True)
        st = sorted(x for x in os.listdir(ig.STORY_DIR) if x.lower().endswith(ig.VIDEO_EXT + ig.IMG_EXT))
        out += ["  - " + x for x in st] or ["  (empty)"]
        out.append("CAROUSELS (ready_carousel folder):")
        os.makedirs(ig.CAROUSEL_DIR, exist_ok=True)
        albums = sorted(d for d in os.listdir(ig.CAROUSEL_DIR) if os.path.isdir(os.path.join(ig.CAROUSEL_DIR, d)))
        for a in albums:
            p = os.path.join(ig.CAROUSEL_DIR, a)
            n = len([x for x in os.listdir(p) if x.lower().endswith(ig.VIDEO_EXT + ig.IMG_EXT)])
            cap = _first_line(os.path.join(p, "caption.txt"))
            out.append("  - %s | %d slides | caption: %s" % (a, n, cap if cap is not None else "MISSING"))
        if not albums:
            out.append("  (empty)")
        return "\n".join(out)
    return _call(f)


@mcp.tool()
def write_caption(name: str, caption: str) -> str:
    """Save a caption (text + hashtags). `name` is either a video file in the 'ready' folder
    (saved as <video name>.txt next to it) or a carousel folder in 'ready_carousel' (saved as
    caption.txt inside it). Replaces any existing caption. Instagram's limit is 2200 characters
    and 30 hashtags."""
    def f():
        if len(caption) > 2200:
            raise RuntimeError("Caption is %d characters; Instagram allows 2200." % len(caption))
        if os.path.isfile(os.path.join(ig.READY, name)) and name.lower().endswith(ig.VIDEO_EXT):
            path = os.path.join(ig.READY, os.path.splitext(name)[0] + ".txt")
        elif os.path.isdir(os.path.join(ig.CAROUSEL_DIR, name)):
            path = os.path.join(ig.CAROUSEL_DIR, name, "caption.txt")
        else:
            raise RuntimeError("'%s' is not a video in 'ready' or a folder in 'ready_carousel'." % name)
        existed = os.path.exists(path)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(caption.strip() + "\n")
        return "Caption %s: %s" % ("replaced" if existed else "saved", os.path.relpath(path, HERE))
    return _call(f)


# ---------- posting ----------
@mcp.tool()
def post_reel(video_file: str = "") -> str:
    """Publish a Reel from the 'ready' folder (default: the first one alphabetically) using its
    caption .txt (and its song, if one was set with music_set_for_reel). Only call after Parisa confirmed.
    Runs in the background - use job_status."""
    vids = ig.list_ready()
    name = video_file or (vids[0] if vids else "")
    if not name:
        return "The 'ready' folder is empty."
    if name not in vids:
        return "'%s' is not in the 'ready' folder. Waiting: %s" % (name, ", ".join(vids) or "none")
    if not os.path.exists(os.path.join(ig.READY, os.path.splitext(name)[0] + ".txt")):
        return "'%s' has no caption file yet. Write one with write_caption first." % name
    return _start_job("reel", name, _logged("reel", name, lambda: ig.post_one(_cfg(), name)))


@mcp.tool()
def post_story(file_name: str = "") -> str:
    """Publish a story (vertical .jpg or .mp4) from 'ready_story' (default: the first one).
    Only call after Parisa confirmed. Runs in the background - use job_status."""
    target = file_name or "next story"
    return _start_job("story", target, _logged("story", target, lambda: ig.story(file_name or None)))


@mcp.tool()
def post_carousel(folder: str = "") -> str:
    """Publish a carousel (2-10 photos/videos + caption.txt) from a folder in 'ready_carousel'
    (default: the first folder). Only call after Parisa confirmed. Runs in the background."""
    target = folder or "next carousel"
    return _start_job("carousel", target, _logged("carousel", target, lambda: ig.carousel(folder or None)))


@mcp.tool()
def job_status(job_id: str = "") -> str:
    """Progress of a background job - a post or a trend search (default: the most recent one):
    running / done / failed, with the Instagram link once a post is live."""
    if not JOBS:
        return "No posts started since Claude was opened."
    jid = job_id or list(JOBS)[-1]
    j = JOBS.get(jid)
    if not j:
        return "Unknown job id. Known: " + ", ".join(JOBS)
    head = "%s | %s '%s' | %s | started %s%s" % (jid, j["kind"], j["target"], j["status"].upper(),
                                                j["started"], (", finished " + j["finished"]) if "finished" in j else "")
    return head + "\n\n" + j["buf"].getvalue().strip()


# ---------- stats ----------
@mcp.tool()
def get_stats(limit: int = 10) -> str:
    """Followers, and per-post views, reach, likes, comments, shares and saves for the latest posts."""
    return _call(ig.stats, max(1, min(limit, 25)))


# ---------- comments ----------
@mcp.tool()
def list_comments(limit: int = 10) -> str:
    """Comments on the latest posts that haven't been answered yet, with their comment_id."""
    def f():
        cfg = _cfg(); t = cfg["access_token"]
        media = ig._get("me/media", {"fields": "id,caption,comments_count,permalink", "limit": limit}, t).get("data", [])
        out = []
        for m in media:
            if not m.get("comments_count"):
                continue
            cs = ig._get(m["id"] + "/comments", {"fields": "id,text,username,timestamp,replies{username}"}, t).get("data", [])
            for c in cs:
                if any(r.get("username") == cfg["username"] for r in c.get("replies", {}).get("data", [])):
                    continue
                out.append("comment_id: %s\n  post: %s (%s)\n  @%s (%s): %s" % (
                    c["id"], (m.get("caption") or "").split("\n")[0][:60], m.get("permalink", ""),
                    c.get("username", "?"), c.get("timestamp", "")[:16].replace("T", " "), c.get("text", "")))
        return "\n\n".join(out) if out else "No unanswered comments on the last %d posts." % limit
    return _call(f)


@mcp.tool()
def reply_to_comment(comment_id: str, message: str) -> str:
    """Post a public reply to a comment. Only call after Parisa approved the exact text."""
    def f():
        t = _cfg()["access_token"]
        ig.http("POST", "%s/%s/replies" % (ig.BASE, comment_id), data={"message": message, "access_token": t})
        ig.log("REPLIED to comment %s: %s" % (comment_id, message[:60]))
    return _call(f)


# ---------- direct messages ----------
@mcp.tool()
def list_messages(limit: int = 10) -> str:
    """Latest DM conversations whose last message is from the other person (not answered yet),
    with recipient_id and the last 3 messages. Replies are only allowed within 24 hours."""
    def f():
        cfg = _cfg(); t = cfg["access_token"]; me = str(cfg["user_id"])
        out = []
        for c in ig._get_all_conversations(t, want=limit):
            msgs = ig._get(c["id"], {"fields": "messages.limit(3){id,created_time,from,message}"}, t).get("messages", {}).get("data", [])
            if not msgs or str(msgs[0].get("from", {}).get("id")) == me:
                continue
            s = msgs[0]["from"]
            lines = ["recipient_id: %s  (@%s, last message %s)" % (s.get("id"), s.get("username", "?"),
                                                                  msgs[0].get("created_time", "")[:16].replace("T", " "))]
            for m in reversed(msgs):
                who = "You" if str(m.get("from", {}).get("id")) == me else "@" + m.get("from", {}).get("username", "?")
                lines.append("  %s: %s" % (who, m.get("message") or "[photo/video/sticker]"))
            out.append("\n".join(lines))
        return "\n\n".join(out) if out else "No unanswered messages."
    return _call(f)


@mcp.tool()
def send_message(recipient_id: str, text: str) -> str:
    """Send a DM reply. Only call after Parisa approved the exact text. Instagram only allows it
    within 24 hours of the person's last message."""
    def f():
        t = _cfg()["access_token"]
        ig.http("POST", "%s/me/messages" % ig.BASE,
                body=json.dumps({"recipient": {"id": recipient_id}, "message": {"text": text}}).encode(),
                headers={"Content-Type": "application/json", "Authorization": "Bearer " + t})
        return "Sent."
    return _call(f)


# ---------- trends (YouTube Data API, free quota) ----------
def _trend_lines(meta, videos):
    head = ("Trends: %s | last %s days | %s | %d videos. x = views vs the channel's typical recent video (median of last ~30 uploads).\n"
            % (", ".join(meta.get("topics", [])), meta.get("days"), meta.get("type"), len(videos)))
    rows = []
    for i, v in enumerate(videos, 1):
        xs = "%sx%s" % (v.get("outlier_x"), " (new channel, capped)" if v.get("new_channel") else "")
        smart = ""
        if "smart_score" in v:
            smart = "SCORE %s | fit %s/10%s%s | " % (
                v["smart_score"], v.get("fit"), (" | ALREADY MADE (%s)" % v.get("same_as", ""))[:70] if v.get("repeat") else "",
                " | from %s" % v["source"] if v.get("source") in ("bank", "competitor", "live") else "")
        row = ("%d. %s%s | %s views | %s/day | %s%% eng | %ss | %s | %s | %s\n   %s"
               % (i, smart, xs, tf.fmt(v["views"]), tf.fmt(v["views_per_day"]),
                  v["engagement_pct"], v["duration_sec"], v["published"], v["channel"],
                  v["title"], v["url"]))
        if v.get("angle") or v.get("fit_why"):
            row += "\n   why: %s | our hook: %s" % (v.get("fit_why", ""), v.get("angle") or "-")
        if v.get("signals"):
            row += "\n   HOT SIGNALS (x%s): %s" % (v.get("boost"), " · ".join(v["signals"]))
        rows.append(row)
    if any("smart_score" in v for v in videos):
        head += ("SMART mode: noise filtered (news/air shows/military/regional/>90s), fit = how well it fits OUR "
                 "formula (Gemini), SCORE = x (log) * fit * speed * small-channel bonus; includes our 30-day bank "
                 "and competitor outliers. HOT SIGNALS = extra boost from Trend Live speed, breakout words, rising YouTube "
                 "searches and Instagram Reels on the same topic (capped x2).\n")
    return head + "\n".join(rows)


_trend_lock = threading.Lock()


@mcp.tool()
def find_trends(topics: str = "", days: int = 7, long_videos: bool = False,
                language: str = "en", top: int = 25, smart: bool = True) -> str:
    """Find what is going viral on YouTube in any niche: the most viewed videos of the last `days`
    days and how many times they beat their own channel's typical recent video (the 'x' outlier score;
    channels with fewer than 10 measured uploads are marked 'new channel' and capped at 20x).
    topics: comma-separated, in the language you want results in (e.g. "aviation facts, pilot explains");
    empty = the client's default topics. long_videos=True for 4-20 min videos instead of Shorts.
    language: 'en' (default), 'ar', 'fa'... or 'any'. Saves an HTML/CSV report in the trends folder.
    Runs in the background (a full search can take 2-5 minutes): if it isn't done within ~40 s this
    returns a job id - then call latest_trends (or job_status) a few minutes later.
    smart=True (default): topics are expanded from our own best videos (Gemini), noise is filtered out
    (news, air shows, military, regional, >90 s), every video gets a fit score 0-10 for OUR formula plus
    a hook idea for our version and an 'already made' flag, and the list is ranked by SCORE together with
    our 30-day idea bank and competitor outliers. smart=False = old plain keyword search sorted by x.
    Costs ~150-250 of the 10,000 free daily YouTube units per topic (plus free Gemini calls)."""
    tlist = [t.strip() for t in topics.split(",") if t.strip()] or tf.DEFAULT_TOPICS
    lang = None if language.lower() == "any" else language.lower()
    d = max(1, min(days, 365))

    def f():
        res = tf.find_trends(tlist, d, not long_videos, None, lang, 10000, max(5, min(top, 50)), smart=smart)
        if not res:
            return "No videos found. Try more days or a broader topic."
        used = tf.LAST_TOPICS or tlist
        html_path, _ = tf.save_reports(res, used, d, not long_videos)
        meta = {"topics": used, "days": d, "type": "long" if long_videos else "shorts"}
        return _trend_lines(meta, res) + "\n\nReport saved: " + html_path

    if not _trend_lock.acquire(blocking=False):
        running = [j for j, v in JOBS.items() if v["kind"] == "trends" and v["status"] == "running"]
        return ("A trend search is already running (%s). Call latest_trends in a few minutes."
                % ", ".join(running))
    jid = "trends-%s" % datetime.now().strftime("%H%M%S")
    buf = io.StringIO()
    JOBS[jid] = {"kind": "trends", "target": ", ".join(tlist), "client": clients.current(),
                 "status": "running", "started": datetime.now().strftime("%H:%M:%S"), "buf": buf}

    def worker():
        try:
            out = _call(f, buf=buf)
            JOBS[jid]["status"] = "failed" if "PROBLEM:" in out else "done"
        finally:
            JOBS[jid]["finished"] = datetime.now().strftime("%H:%M:%S")
            _trend_lock.release()

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t.join(40)
    if not t.is_alive():
        return buf.getvalue()
    return ("[Client: " + clients.label() + "]\nTrend search started in the background (job id: %s, %d topics). "
            "A full search takes 2-5 minutes; the first run of the day is the slowest. "
            "Call latest_trends in a few minutes for the results." % (jid, len(tlist)))


@mcp.tool()
def latest_trends(top: int = 25) -> str:
    """Re-read the results of the last trend search (from find_trends or 14_find_trends.bat).
    Free - uses no YouTube quota."""
    def f():
        path = os.path.join(tf.OUT_DIR, "latest_trends.json")
        if not os.path.exists(path):
            return "No trend search yet. Use find_trends first."
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        running = [j for j, v in JOBS.items() if v["kind"] == "trends" and v["status"] == "running"]
        note = ("NOTE: a new trend search is still running (%s) - these are the PREVIOUS results.\n"
                % ", ".join(running)) if running else ""
        return note + ("Searched: %s\n" % d["meta"].get("created")) + _trend_lines(d["meta"], d["videos"][:max(1, top)])
    return _call(f)


# ---------- YouTube channel (YouTube Data API with OAuth) ----------
@mcp.tool()
def youtube_check() -> str:
    """Check the YouTube connection: channel name, subscribers, videos, views."""
    return _call(yt.check)


@mcp.tool()
def youtube_list_queue() -> str:
    """Videos waiting in 'ready_youtube' with the title from their .txt file (no .txt = file name is used)."""
    return _call(yt.show_queue)


@mcp.tool()
def youtube_copy_from_instagram(video_file: str) -> str:
    """Copy a video from Instagram's 'ready' or 'posted' folder into 'ready_youtube' so the same
    Reel can also go up as a YouTube Short. Then write its details with youtube_write_details."""
    def f():
        for folder in (ig.READY, ig.POSTED):
            src = os.path.join(folder, video_file)
            if os.path.isfile(src):
                os.makedirs(yt.READY, exist_ok=True)
                import shutil
                shutil.copy2(src, os.path.join(yt.READY, video_file))
                return "Copied %s to ready_youtube." % video_file
        found = [x for d in (ig.READY, ig.POSTED) if os.path.isdir(d) for x in os.listdir(d)
                 if x.lower().endswith(ig.VIDEO_EXT)]
        return "Not found. Videos available: " + (", ".join(found) or "none")
    return _call(f)


@mcp.tool()
def youtube_add_from_url(url: str, file_name: str) -> str:
    """Download a finished video from a link (e.g. a Higgsfield result URL) into 'ready_youtube'
    as file_name (e.g. 'triangle_windows.mp4'), so it can be uploaded with youtube_upload.
    Use the link of the FINAL edited video, not raw clips."""
    def f():
        import re, urllib.request
        name = re.sub(r'[\\/:*?"<>|]+', "_", file_name.strip()) or "video.mp4"
        if not name.lower().endswith(yt.VIDEO_EXT):
            name += ".mp4"
        os.makedirs(yt.READY, exist_ok=True)
        dest = os.path.join(yt.READY, name)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=300) as r, open(dest, "wb") as fh:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                fh.write(b)
        return "Saved %s (%.1f MB) in ready_youtube." % (name, os.path.getsize(dest) / 1048576)
    return _call(f)


@mcp.tool()
def youtube_write_details(video_file: str, title: str, description: str = "", tags: str = "",
                          privacy: str = "public", ai_made: bool = True) -> str:
    """Save the YouTube title (max 100 chars), description, comma-separated tags and privacy
    (public/unlisted/private) for a video in 'ready_youtube'. ai_made=True ticks YouTube's
    'altered or synthetic content' label. #Shorts is added automatically on upload."""
    return _call(yt.save_details, video_file, title, description, tags, privacy, ai_made)


@mcp.tool()
def youtube_upload(video_file: str = "") -> str:
    """Upload a video from 'ready_youtube' (default: the first one) to YouTube with its .txt details.
    Only call after Parisa confirmed. Runs in the background - use job_status for the link.
    Note: until Google audits the app, YouTube may keep API uploads Private."""
    vids = yt.list_ready()
    name = video_file or (vids[0] if vids else "")
    if not name:
        return "The 'ready_youtube' folder is empty."
    if name not in vids:
        return "'%s' is not in 'ready_youtube'. Waiting: %s" % (name, ", ".join(vids) or "none")
    return _start_job("youtube", name, lambda: yt.upload(name))


@mcp.tool()
def youtube_set_thumbnail(video: str, image: str) -> str:
    """Set a custom cover (thumbnail) on a YouTube video that is already uploaded.
    video = the YouTube link or ID. image = a link to a JPG/PNG (e.g. a Higgsfield URL),
    or a file name in 'ready_youtube'. Max 2 MB, 9:16 for Shorts. Tip: a same-name image
    in 'ready_youtube' (window_triangle.jpg next to window_triangle.mp4) is set automatically
    by youtube_upload. YouTube may answer 403 if Shorts covers aren't open to the channel yet."""
    return _call(yt.set_thumbnail, video, image)


@mcp.tool()
def youtube_add_cover_from_url(url: str, video_file: str) -> str:
    """Download a cover image from a link into 'ready_youtube' with the same name as the video
    (e.g. video_file='window_triangle.mp4' -> window_triangle.jpg), so youtube_upload sets it automatically."""
    def f():
        import urllib.request
        base = os.path.splitext(os.path.basename(video_file))[0]
        ext = ".png" if url.lower().split("?")[0].endswith(".png") else ".jpg"
        os.makedirs(yt.READY, exist_ok=True)
        dest = os.path.join(yt.READY, base + ext)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as fh:
            fh.write(r.read())
        mb = os.path.getsize(dest) / 1048576
        return "Saved cover %s (%.2f MB)%s" % (os.path.basename(dest), mb, " - too big, YouTube allows max 2 MB!" if mb > 2 else ".")
    return _call(f)


@mcp.tool()
def youtube_stats(limit: int = 10) -> str:
    """Channel totals plus views, likes, comments and privacy of the latest YouTube videos."""
    return _call(yt.recent_videos, max(1, min(limit, 50)))


@mcp.tool()
def youtube_analytics(days: int = 28) -> str:
    """Deep YouTube Analytics for the last N days (default 28): watch time, average view
    duration and % watched, subscribers gained/lost, top videos, traffic sources
    (Shorts feed, search...), top countries and audience age/gender."""
    return _call(yt.analytics, days)


@mcp.tool()
def ig_post_details(limit: int = 10) -> str:
    """Instagram per-post deep stats: views, reach, average Reels watch time, interactions,
    shares, saves, follows gained and profile visits from each post."""
    return _call(ds.ig_posts, max(1, min(limit, 25)))


@mcp.tool()
def ig_account_insights(days: int = 7) -> str:
    """Instagram account totals for the last N days (max 30): accounts reached, views,
    accounts engaged, interactions, follows vs unfollows, new followers per day."""
    return _call(ds.ig_account, max(1, min(days, 30)))


@mcp.tool()
def ig_audience() -> str:
    """Instagram audience: age, gender, top countries and cities of followers and of
    people who engaged this month (Instagram needs ~100+ followers)."""
    return _call(ds.ig_audience)


@mcp.tool()
def ig_story_stats() -> str:
    """Stats of live Instagram stories (views, reach, replies, taps forward/back, exits)
    plus saved history of older stories. Also saves them, since Instagram deletes story stats after 24h."""
    return _call(ds.ig_stories)


@mcp.tool()
def youtube_retention(video: str = "") -> str:
    """YouTube audience retention: % still watching at each moment and the biggest drop-off
    seconds. Give a video link/ID, or leave empty for the top 3 videos of the last 28 days."""
    return _call(ds.yt_retention, video or None)


@mcp.tool()
def youtube_deep_stats(days: int = 28) -> str:
    """YouTube extra analytics: subscribers vs non-subscribers, Shorts vs long, day-by-day views
    and subs, and where each top video got its views."""
    return _call(ds.yt_deep, max(1, min(days, 365)))


@mcp.tool()
def youtube_sources(days: int = 28) -> str:
    """How people find the YouTube videos: the search words they typed, other videos that sent
    viewers (suggested), outside websites, and where videos were shared."""
    return _call(ds.yt_sources, max(1, min(days, 365)))


@mcp.tool()
def what_works() -> str:
    """Content formula from Parisa's own Instagram + YouTube posts: best topics, best posting
    hour and day (Oman time), video length, caption/title length and hashtags vs views and watch time."""
    return _call(ds.what_works)


@mcp.tool()
def youtube_reach(days: int = 28) -> str:
    """YouTube thumbnail impressions and click-through rate (CTR), per video and per traffic
    source (YouTube Reporting API). The first call switches the daily report on; data appears after 1-2 days."""
    return _call(ds.yt_reach, max(1, min(days, 365)))


@mcp.tool()
def weekly_report() -> str:
    """Write this week's Instagram + YouTube report into the Google Sheet (creates it the first time)
    and return the sheet link. Also runs automatically every Friday evening."""
    return _call(wr.run)


@mcp.tool()
def save_stats_snapshot() -> str:
    """Save today's Instagram + YouTube numbers to stats_history (also runs every night automatically)."""
    return _call(ds.snapshot)


@mcp.tool()
def stats_growth(days: int = 7) -> str:
    """Compare saved daily snapshots: follower, subscriber and view growth over N days, and
    which posts/videos grew most."""
    return _call(ds.growth, max(1, min(days, 365)))


@mcp.tool()
def youtube_list_comments(limit: int = 20) -> str:
    """Recent YouTube comments the channel hasn't replied to yet, with their comment_id."""
    return _call(yt.unanswered_comments, max(1, min(limit, 50)))


@mcp.tool()
def youtube_reply_to_comment(comment_id: str, message: str) -> str:
    """Post a public reply to a YouTube comment. Only call after Parisa approved the exact text."""
    return _call(yt.reply_comment, comment_id, message)


@mcp.tool()
def youtube_delete(video: str, confirm: bool = False) -> str:
    """Delete a video from the active client's YouTube channel (link or ID). It can't be undone.
    First call WITHOUT confirm to show Parisa the video (title, date, views); only call again with
    confirm=True after she clearly says to delete that exact video."""
    return _call(yt.delete_video, video, confirm)


def _ig_delete(link, confirm):
    import urllib.parse as _up
    link = (link or "").strip()
    if not link:
        _print("Give the Instagram post link (or media ID)."); return
    cfg = _cfg(); t = cfg["access_token"]
    code = ""
    if "instagram.com" in link:
        parts = [x for x in _up.urlparse(link if "://" in link else "https://" + link).path.split("/") if x]
        for i, x in enumerate(parts):
            if x in ("p", "reel", "reels", "tv") and i + 1 < len(parts):
                code = parts[i + 1]
    media = None
    if code:
        nxt = None
        for _ in range(10):
            params = {"fields": "id,permalink,caption,timestamp,media_product_type,like_count,comments_count", "limit": 50}
            if nxt: params["after"] = nxt
            r = ig._get("me/media", params, t)
            for m in r.get("data", []):
                if "/%s/" % code in (m.get("permalink", "") + "/"):
                    media = m; break
            nxt = r.get("paging", {}).get("cursors", {}).get("after")
            if media or not r.get("paging", {}).get("next"): break
        if not media:
            _print("Couldn't find that post on this account."); return
    else:
        try:
            media = ig._get(link, {"fields": "id,permalink,caption,timestamp,media_product_type,like_count,comments_count"}, t)
        except RuntimeError:  # stories have no likes/comments fields
            media = ig._get(link, {"fields": "id,permalink,timestamp,media_product_type"}, t)
    _print("Post:    %s (%s)" % (media.get("permalink", ""), media.get("media_product_type", "")))
    _print("Date:    %s" % media.get("timestamp", "")[:16].replace("T", " "))
    _print("Likes:   %s | comments: %s" % (media.get("like_count", "?"), media.get("comments_count", "?")))
    _print("Caption: %s" % (media.get("caption", "") or "").split("\n")[0][:100])
    fb_file = os.path.join(clients.folder(clients.current()), "facebook_token.json")
    fb = json.load(open(fb_file, encoding="utf-8")) if os.path.exists(fb_file) else {}
    if "instagram_manage_contents" not in fb.get("permissions", []):
        _print("\nCAN'T DELETE YET: Instagram only allows deleting through the Facebook connection with the "
              "'instagram_manage_contents' permission. One-time setup: add that permission to the Facebook Login "
              "configuration of the Meta app, then run 32_connect_facebook.bat again.")
        return
    if not confirm:
        _print("\nNOT deleted yet. Deleting can't be undone - ask Parisa, then call again with confirm=True.")
        return
    ig.http("DELETE", "https://graph.facebook.com/v26.0/%s" % media["id"], {"access_token": fb["user_token"]})
    ig.log("DELETED post %s" % media.get("permalink", media["id"]))
    _print("\nDeleted from Instagram.")


@mcp.tool()
def delete_post(link: str, confirm: bool = False) -> str:
    """Delete an Instagram post, Reel, story or whole carousel of the active client (post link or media ID).
    It can't be undone. First call WITHOUT confirm to show Parisa the post; only call again with confirm=True
    after she clearly says to delete that exact post."""
    return _call(_ig_delete, link, confirm)


# ---------- Content Studio (formerly Content Radar; news removed 1 Nov 2026) ----------
def _radar():
    import radar
    radar.print = _print
    return radar


@mcp.tool()
def radar_add_idea(title: str, format: str = "reel", angle: str = "") -> str:
    """Content Studio: save a new content idea for the ACTIVE client (what the video is about + optional angle/notes).
    format: reel | short | carousel | story. Then use radar_write_idea to write it."""
    def f():
        rd, info = _radar(), clients.info()
        idea = rd.add_idea({"title": title, "niche": info.get("niche", "")}, format, angle=angle)
        return "Saved idea %s: %s" % (idea["id"], idea["title"])
    return _call(f)


@mcp.tool()
def radar_ideas(status: str = "") -> str:
    """List the ACTIVE client's Content Studio ideas (status: idea | written | scheduled | posted | archived, or empty for all)."""
    def f():
        items = _radar().ideas(status=status or None)
        if not items:
            return "No content ideas yet."
        return "\n".join("[%s] %-9s %-8s %s%s" % (i["id"], i["status"], i["format"], i["title"],
                                                   "  (date %s)" % i["date"] if i.get("date") else "") for i in items)
    return _call(f)


@mcp.tool()
def radar_get_idea(idea_id: str) -> str:
    """Get one idea with its full writing brief (story, sources, the client's proven content rules) and current text.
    Read this before writing; then save the writing with radar_write_idea."""
    def f():
        rd = _radar()
        i = rd.get_idea(idea_id)
        cur = {k: i.get(k) for k in ("status", "format", "date", "hook", "second_hook", "script", "caption",
                                      "hashtags", "yt_title", "slides") if i.get(k)}
        return rd.brief(i) + "\n\nCurrent: " + json.dumps(cur, ensure_ascii=False, indent=1)
    return _call(f)


@mcp.tool()
def radar_write_idea(idea_id: str, hook: str = "", second_hook: str = "", script: str = "", caption: str = "",
                     hashtags: str = "", yt_title: str = "", slides: str = "", notes: str = "") -> str:
    """Save written content for an idea (only the fields you pass change). Status becomes 'written'.
    Show Parisa the text in chat as well. Nothing is posted."""
    def f():
        i = _radar().update_idea(idea_id, {"hook": hook or None, "second_hook": second_hook or None, "script": script or None,
                                           "caption": caption or None, "hashtags": hashtags or None,
                                           "yt_title": yt_title or None, "slides": slides or None, "notes": notes or None})
        return "Idea %s saved (status: %s). Parisa can edit it on the Content Studio page." % (i["id"], i["status"])
    return _call(f)


@mcp.tool()
def radar_schedule(idea_id: str, date: str, status: str = "") -> str:
    """Put an idea in the content calendar. date like 2026-10-30 or 2026-10-30 19:30 (Oman time).
    Optional status: idea | written | scheduled | posted | archived. This only plans; it does not post."""
    def f():
        fields = {"date": date}
        if status:
            fields["status"] = status
        i = _radar().update_idea(idea_id, fields)
        return "Idea %s planned for %s (status: %s)." % (i["id"], i["date"], i["status"])
    return _call(f)


@mcp.tool()
def radar_link() -> str:
    """The ACTIVE client's private Content Studio page link (ideas, AI writing, calendar)."""
    def f():
        import upload_server as us
        base = us.public_url()
        link = us.link_for(clients.current(), base or "http://127.0.0.1:8080").replace("/u/", "/radar/", 1)
        return link + ("" if base else "\n(Works on Parisa's PC while 31_content_radar.bat is running.)")
    return _call(f)


# ---------- Competitor Watch (YouTube, free API key quota) ----------
@mcp.tool()
def competitor_list() -> str:
    """The active client's competitor YouTube channels being watched."""
    return _call(cw.list_text)


@mcp.tool()
def competitor_add(channel: str) -> str:
    """Add a competitor YouTube channel: name, @handle, channel URL/ID or any video URL of that channel.
    Names seen in the last find_trends search cost nothing; other names use a YouTube search (100 units)."""
    return _call(cw.add, channel)


@mcp.tool()
def competitor_remove(channel: str) -> str:
    """Stop watching a competitor channel (by name or channel ID)."""
    return _call(cw.remove, channel)


@mcp.tool()
def competitor_snapshot() -> str:
    """Save competitors' numbers now (also runs every night at 23:00). ~3 YouTube units per channel."""
    return _call(cw.snapshot, True)


@mcp.tool()
def competitor_report(days: int = 7, top: int = 10) -> str:
    """Competitor report from saved snapshots (free, no quota): subscribers and change, new videos in `days`,
    median views, Shorts share, and OUTLIER videos (3x+ their channel's median) = proven ideas, plus our channel.
    Run competitor_snapshot first if no snapshot exists today."""
    return _call(cw.report, max(1, min(days, 60)), max(1, min(top, 30)))



# ---------- Instagram music for Reels (Facebook connection) ----------
@mcp.tool()
def music_trending(search: str = "", kind: str = "music", limit: int = 20) -> str:
    """Instagram's trending songs for Reels (or search by word). kind='music' (licensed songs) or 'sounds'
    (original sounds from other Reels). Each has an audio_id and a 'listen' link. Free (1 Meta call)."""
    return _call(im.trending, kind, search, max(1, min(limit, 50)))


@mcp.tool()
def music_set_for_reel(video_file: str, audio_id: str, music_volume: int = 100, video_volume: int = 100) -> str:
    """Attach a song (audio_id from music_trending) to a Reel waiting in 'ready'. It is used when that Reel is
    posted (post_reel or the daily auto-post). Volumes 0-100; lower video_volume to hide the video's own sound.
    Tell Parisa which song and get her OK first."""
    return _call(im.set_audio, video_file, audio_id, music_volume, video_volume)


@mcp.tool()
def music_clear_for_reel(video_file: str) -> str:
    """Remove the song chosen for a Reel in 'ready' (it will post with its own sound)."""
    return _call(im.clear_audio, video_file)


# ---------- Instagram competitors (Business Discovery) ----------
@mcp.tool()
def ig_competitor_check(username: str) -> str:
    """One-off look at any public Business/Creator Instagram account: followers, posting rate, median likes,
    Reels share, OUTLIER posts (3x+ their median likes) and latest posts. 1 Meta call."""
    return _call(ic.check, username)


@mcp.tool()
def ig_competitor_add(username: str) -> str:
    """Start watching an Instagram competitor (@username or profile link) for the active client."""
    return _call(ic.add, username)


@mcp.tool()
def ig_competitor_remove(username: str) -> str:
    """Stop watching an Instagram competitor."""
    return _call(ic.remove, username)


@mcp.tool()
def ig_competitor_list() -> str:
    """The active client's watched Instagram competitors."""
    return _call(ic.list_text)


@mcp.tool()
def ig_competitor_report(days: int = 7, top: int = 10) -> str:
    """Instagram competitors report: followers and growth vs `days` ago, median likes, Reels share,
    posts/week and the top OUTLIER posts (proven ideas). Saves today's numbers if not saved yet."""
    return _call(ic.report, max(1, min(days, 60)), max(1, min(top, 30)))


@mcp.tool()
def video_read(url: str, language: str = "en") -> str:
    """Video Reader: read and understand any PUBLIC YouTube video (Short or long) through Google's
    official Gemini API (no scraping): full transcript with timestamps, topic, summary, the 3-second hook,
    structure, why it works, style, CTA, 3 original ideas for the active client and facts to check.
    language: 'en' (English analysis, default) or 'fa' (Persian). The transcript stays in the video's own language.
    A Short takes ~20-60 s, a 10-min video a few minutes. Saved in clients/<c>/video_reader/.
    Needs gemini_api_key (37_set_gemini_key.bat). Instagram links are not supported."""
    box = {}

    def f():
        box["out"] = _call(lambda: vr.report(vr.read(url, language)))

    t = threading.Thread(target=f, daemon=True)
    t.start()
    t.join(170)
    if "out" in box:
        return box["out"]
    return ("[Client: " + clients.label() + "]\nStill reading this video (long videos take a few minutes). "
            "Call video_reads in a minute - the result appears at the top of the list.")


@mcp.tool()
def video_reads(item_id: str = "", n: int = 10) -> str:
    """Video Reader history for the active client. With item_id: the full saved reading
    (transcript + analysis); without: the latest n readings (id, title, topic)."""
    if item_id:
        return _call(lambda: vr.report(vr.get(item_id)))
    rows = vr.history(None, max(1, min(n, 50)))
    if not rows:
        return "[Client: %s]\nNo videos read yet." % clients.label()
    return "[Client: %s]\n" % clients.label() + "\n".join(
        "%s | %s | %s" % (r["id"], r["title"] or r["video_id"], r["topic"]) for r in rows)



@mcp.tool()
def video_pdf(item_id: str = "") -> str:
    """Video Reader: make a PDF report (white, printable, RTL for Persian) of a saved reading - empty
    item_id = the latest one. Saved next to the reading in clients/<c>/video_reader/ (uses Edge headless)."""
    def f():
        iid = item_id or ((vr.history(None, 1) or [{}])[0].get("id") or "")
        if not iid:
            return "No videos read yet."
        out = vr.make_pdf(iid)
        return ("PDF saved: " if out.endswith(".pdf") else "No Edge/Chrome found - HTML report saved (Print > Save as PDF): ") + out
    return _call(f)


@mcp.tool()
def channel_report_pdf(language: str = "en", refresh: bool = True) -> str:
    """Channel Report: one PDF with the state of the active client's Instagram + YouTube - KPIs (28 days),
    this week vs last week, YouTube views per day chart, follower growth, top posts, posts that need a look,
    Instagram audience, best time to post, insights + Lumi's last report, coming-up ideas.
    language 'en' (default) or 'fa'. Saved in clients/<c>/reports/ (made with Edge headless). Takes ~30-90 s."""
    import channel_report as crp

    def f():
        path, ok = crp.make(clients.current(), "fa" if language == "fa" else "en", refresh)
        return ("PDF saved: " if ok else "No Edge/Chrome found - HTML saved (Print > Save as PDF): ") + path
    return _call(f)


@mcp.tool()
def video_check(item: str = "", kind: str = "reel", language: str = "en", mode: str = "check") -> str:
    """Pre-post check of OUR OWN video with Gemini: hook score + 3 stronger openings, second hook (~5 s),
    first 12 seconds, the client's proven rules (pass/fail), issues with timestamps and fixes, title and caption
    ideas, full transcript. item = file name of a video in the posting queue (see list_queue); empty = the first
    video in that queue. kind = reel / youtube / story. mode='read' gives the normal Video Reader report instead
    (e.g. for a screen-recorded Reel). Takes 1-3 minutes (the file is uploaded to Gemini, then deleted there)."""
    def f():
        q = [v for v in vr.queue_videos() if v["kind"] == kind]
        it = item or (q[0]["item"] if q else "")
        if not it:
            return "No %s video waiting in the queue." % kind
        path = vr._queue_path(clients.current(), kind, it)
        return vr.report(vr.read_file(path, language, None, "read" if mode == "read" else "check"))
    box = {}
    t = threading.Thread(target=lambda: box.update(out=_call(f)), daemon=True)
    t.start()
    t.join(175)
    return box.get("out") or ("[Client: %s]\nStill checking the video - call video_reads in a minute; it appears at the top." % clients.label())


# ---------- Trend Radar (breakouts across many channels) ----------
import trend_breakout as tbr


def _breakout_lines(r, top):
    out = ["Trend Radar scan: %s (compared with %d earlier scans)" % (r["scan_ts"], r["baseline_scans"])]
    if not r["breakouts"]:
        out.append("No breakouts yet%s." % (" - the radar is still learning what is normal (needs 2-3 days of scans)"
                                             if r["baseline_scans"] < 4 else ""))
    for t in r["breakouts"][:top]:
        out.append("\n🔥 %s%s  x%s vs last week · %d channels · %s views" % (
            t["term"], " (NEW)" if t["is_new"] else "", t["growth"], t["channels"], f"{t['views']:,}"))
        if t.get("related"):
            out.append("   also: " + ", ".join(t["related"][:5]))
        for e in t["examples"][:2]:
            out.append("   - %s (%s views) %s" % (e["title"], f"{e['views']:,}", e["url"]))
    out.append("\nHottest Shorts now:")
    for v in r["hot_videos"][:8]:
        out.append("  %s/h · x%s vs subs · %s %s" % (f"{v['vph']:,}", v["outlier"], v["title"][:80], v["url"]))
    if r.get("small_channel_hits"):
        out.append("\nSmall channels with huge views:")
        for v in r["small_channel_hits"][:5]:
            out.append("  %s subs → %s views · %s %s" % (f"{v['subs']:,}", f"{v['views']:,}", v["title"][:70], v["url"]))
    return "\n".join(out)


@mcp.tool()
def trend_radar_scan(top: int = 10) -> str:
    """Trend Radar: scan YouTube Shorts across many niches (animation, stickman, psychology, history, science,
    aviation + rotating niches + trending charts) and detect BREAKOUTS - words/styles that suddenly appear in
    the hottest Shorts of many different channels, compared with the last 7 days (e.g. 'stickman' x4).
    Costs ~1,000 of the 10,000 free daily YouTube units. Runs automatically every 6 hours if
    INSTALL_TREND_RADAR_SCHEDULE.bat was run. Use trend_radar_latest to re-read for free."""
    def f():
        cfg = tbr.load_config()
        if not cfg.get("youtube_api_key"):
            return "No YouTube key found. Run 13_set_youtube_key.bat first."
        out_dir = os.path.join(tbr.HERE, cfg.get("output_dir", "trend_radar"))
        con = tbr.db_connect(os.path.join(tbr.HERE, cfg.get("db_file", "trend_breakout.sqlite3")))
        try:
            api = tbr.YouTube(cfg["youtube_api_key"])
            ts = tbr.scan(cfg, con, api)
            r = tbr.analyze(cfg, con, ts)
            tbr.write_outputs(r, out_dir)
            tbr.send_telegram(cfg, con, r)
        finally:
            con.close()
        return _breakout_lines(r, max(1, top)) + "\n\nReport: " + os.path.join(out_dir, "trends_latest.html")
    box = {}
    t = threading.Thread(target=lambda: box.update(out=_call(f)), daemon=True)
    t.start()
    t.join(170)
    return box.get("out") or "Trend Radar scan is still running - call trend_radar_latest in a minute."


@mcp.tool()
def trend_radar_latest(top: int = 10) -> str:
    """Re-read the last Trend Radar result (breakouts, hottest Shorts, small-channel hits). Free - no quota."""
    def f():
        r = tbr.get_hot_trends()
        return _breakout_lines(r, max(1, top)) if r else "No Trend Radar scan yet. Use trend_radar_scan first."
    return _call(f)


# ---------- Keyword research (vidIQ-style, free) - added 1 Nov 2026 ----------
import keyword_finder as kf

_kw_lock = threading.Lock()
_VERDICT = {"opportunity": "OPPORTUNITY (demand + small channels win)", "popular_hard": "popular but hard",
            "steady": "steady", "low_demand": "low demand", "unchecked": "not checked"}


def _kw_lines(d, top):
    rows = d.get("rows") or []
    out = ["Keyword research: '%s' | %s | %s | market %s | %s" % (d.get("seed"), d.get("format"), d.get("lang"),
                                                                  d.get("market"), d.get("generated"))]
    out.append("demand = 0-100 rank from YouTube search suggestions (how high/often it shows) - NOT monthly volume. "
               "Competition = top 10 videos for the phrase. fresh = median age of top videos.")
    checked = [r for r in rows if (r.get("comp") or {}).get("videos")]
    best = sorted(checked, key=lambda r: (r.get("label") != "opportunity", -r.get("demand", 0)))
    if best:
        out.append("\nChecked phrases (best first):")
    for r in best[:top]:
        c = r["comp"]
        out.append("  %-45s demand %3s | %s | top10 median %s views, %d%% small channels, %s/day, fresh %sd%s" % (
            r["phrase"][:45], r.get("demand", 0), _VERDICT.get(r.get("label"), r.get("label")),
            f"{c.get('median_views', 0):,}", round(100 * c.get("small_share", 0)), f"{c.get('views_per_day', 0):,}",
            c.get("median_age_days", "?"), (" | our views %s" % r["our_views"]) if r.get("our_views") else ""))
    rest = [r for r in rows if r not in checked and not r.get("ours_only")]
    if rest:
        out.append("\nMore suggestions (demand only): " + ", ".join(
            "%s (%s)" % (r["phrase"], r.get("demand", 0)) for r in rest[:max(10, top)]))
    ours = [r for r in rows if r.get("ours_only")]
    if ours:
        out.append("\nWords viewers typed to find OUR videos: " + ", ".join(
            "%s (%s views)" % (r["phrase"], r.get("our_views")) for r in ours[:10]))
    for g in d.get("groups") or []:
        out.append("\nTheme: %s\n   keywords: %s\n   ideas: %s" % (g.get("name"), ", ".join(g.get("keywords", [])[:8]),
                                                                 " | ".join(g.get("ideas", []))))
    for p in d.get("problems") or []:
        out.append("NOTE: " + p)
    out.append("\nYouTube units used: %s" % d.get("units_used", 0))
    return "\n".join(out)


@mcp.tool()
def keyword_research(word: str, long_videos: bool = False, refresh: bool = False, top: int = 15) -> str:
    """Keyword research for the ACTIVE client (free alternative to vidIQ keyword research):
    what people really type into YouTube search for `word` (autocomplete a-z + why/how forms, ranked into a
    0-100 demand score), the words viewers typed to find OUR videos (YouTube Analytics), a competition check of
    the top ~12 phrases (median views of the top 10 videos, share from small channels <100k subs, freshness)
    with a verdict (OPPORTUNITY / popular but hard / steady / low demand), and Gemini themes + video ideas.
    No real monthly search volume (only Google Ads has that). Cached 24 h per word (refresh=True re-checks).
    Costs up to ~1,200 of the 10,000 free daily YouTube units. Runs in the background: if not done in ~40 s
    it returns a job id - call job_status or keyword_latest a minute later."""
    client = clients.current()
    fmt = "long" if long_videos else "shorts"

    def f():
        return _kw_lines(kf.run(client, word, fmt=fmt, refresh=refresh), max(5, min(top, 40)))

    if not _kw_lock.acquire(blocking=False):
        return "A keyword research is already running. Call job_status in a minute."
    jid = "keywords-%s" % datetime.now().strftime("%H%M%S")
    buf = io.StringIO()
    JOBS[jid] = {"kind": "keywords", "target": word, "client": client, "status": "running",
                 "started": datetime.now().strftime("%H:%M:%S"), "buf": buf}

    def worker():
        try:
            out = _call(f, buf=buf)
            JOBS[jid]["status"] = "failed" if "PROBLEM:" in out else "done"
        finally:
            JOBS[jid]["finished"] = datetime.now().strftime("%H:%M:%S")
            _kw_lock.release()

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t.join(40)
    if not t.is_alive():
        return buf.getvalue()
    return ("[Client: %s]\nKeyword research for '%s' started in the background (job id: %s). "
            "Call job_status or keyword_latest in a minute." % (clients.label(), word, jid))


@mcp.tool()
def keyword_latest(word: str = "", top: int = 15) -> str:
    """Re-read saved keyword research for the ACTIVE client (free, no quota). Empty word = list of saved searches."""
    client = clients.current()

    def f():
        hist = kf.history(client, 20)
        if not hist:
            return "No keyword research yet. Use keyword_research first."
        if not word.strip():
            return "Saved keyword research:\n" + "\n".join(
                "  %s (%s, %s) %s - %d phrases" % (h["seed"], h["format"], h["market"], h["generated"], h["count"]) for h in hist)
        w = kf._clean(word)
        h = next((h for h in hist if h["seed"] == w), None)
        if not h:
            return "No saved research for '%s'. Saved: %s" % (word, ", ".join(x["seed"] for x in hist))
        return _kw_lines(kf.load(client, h["file"]), max(5, min(top, 40)))
    return _call(f)



# ---------- Keyword Trends: rising / NEW searches over time (added 1 Nov 2026) ----------
import keyword_trends as kt


@mcp.tool()
def keyword_watch(add: str = "", remove: str = "", add_stems: str = "", remove_stems: str = "") -> str:
    """Show or change the ACTIVE client's keyword watch list (all comma-separated). Three kinds:
    my words (add/remove, max 12) - topics we chose; open stems (add_stems/remove_stems, max 8) - sentence
    starts like 'why do people' or 'psychology of' that catch searches we never named; auto-added (max 10) -
    filled by the app from Trend Radar breakouts, smart-trend topics and strong NEW searches under a stem,
    dropped after 3 quiet weeks (remove also removes an auto word). Every night at 23:00 and whenever
    keyword_rising runs, the YouTube suggestions for all of them are saved. Free, no quota."""
    client = clients.current()

    def f():
        if add.strip() or remove.strip() or add_stems.strip() or remove_stems.strip():
            kt.set_watch(client, add, remove, add_stems, remove_stems)
        w = kt.watchlist(client, with_kind=True)
        j = kt._watch(client)
        src = {a["seed"]: a.get("source", "") for a in j["auto"]}
        return ("Keyword watch list:\n  my words: %s\n  open stems: %s\n  auto-added: %s" % (
            ", ".join(x for x, k in w if k == "mine") or "-", ", ".join(x for x, k in w if k == "stem") or "-",
            ", ".join("%s (%s)" % (x, src.get(x, "")) for x, k in w if k == "auto") or "-"))
    return _call(f)


@mcp.tool()
def keyword_rising(days: int = 7, top: int = 20) -> str:
    """Which YouTube searches are RISING for the ACTIVE client (our own version of vidIQ's rising keywords):
    saves today's search-suggestion snapshot for the watch words if it isn't saved yet, then compares it with
    the last `days` days -> NEW searches (weren't suggested before), RISING (+%), falling. Needs 2+ days of
    snapshots (one is saved every night); reliable after ~a week. Free - autocomplete only, no YouTube quota."""
    client = clients.current()

    def f():
        day, n, probs = kt.snapshot(client)
        note = ("Saved today's snapshot: %d phrases.\n" % n) if n else ""
        note += "".join("NOTE: %s\n" % p for p in probs)
        return note + kt.report(client, max(1, min(days, 60)), max(5, min(top, 50)))
    box = {}
    t = threading.Thread(target=lambda: box.update(out=_call(f)), daemon=True)
    t.start()
    t.join(170)
    return box.get("out") or "Still saving today's search snapshot - call keyword_rising again in a minute (it won't repeat the work)."

# ---------- LinkedIn (22 Nov 2026) ----------
import linkedin_poster as lip


@mcp.tool()
def linkedin_status() -> str:
    """LinkedIn for the ACTIVE client: is the LinkedIn app set up, is the client's personal LinkedIn connected
    (name, days left of the ~60-day sign-in), what is waiting in the LinkedIn queue, last posts."""
    def f():
        s = lip.status()
        s["history"] = lip.history()[:5]
        return json.dumps(s, ensure_ascii=False, indent=2)
    return _call(f)


@mcp.tool()
def linkedin_post(text: str, image_path: str = "") -> str:
    """Publish a post NOW on the ACTIVE client's personal LinkedIn (text up to 3000 chars, optional photo path
    .jpg/.png/.gif under 8 MB). #words become hashtags. Send PLAIN normal text (write #AI, (brackets), #1 as you want them to look) - never LinkedIn escapes or {hashtag|...}; the app formats it once. ALWAYS show Parisa the exact text and get her OK first."""
    def f():
        img = None
        if image_path:
            with open(image_path, "rb") as fh:
                img = fh.read()
        r = lip.post(text, img, os.path.basename(image_path) or "photo.jpg", source="claude")
        return "Posted on LinkedIn: " + r["url"]
    return _call(f)


@mcp.tool()
def linkedin_queue_add(text: str, image_path: str = "") -> str:
    """Add a post to the ACTIVE client's LinkedIn queue (ready_linkedin) without publishing it. Send PLAIN normal text (write #AI, (brackets), #1 as you want them to look) - never LinkedIn escapes or {hashtag|...}; the app formats it once."""
    def f():
        img = None
        if image_path:
            with open(image_path, "rb") as fh:
                img = fh.read()
        lip.add_to_queue(text, img, os.path.basename(image_path))
        return "Added to the LinkedIn queue (%d waiting)." % len(lip.queue_list())
    return _call(f)


@mcp.tool()
def linkedin_post_next() -> str:
    """Publish the first post waiting in the ACTIVE client's LinkedIn queue. Get Parisa's OK first."""
    return _call(lip.post_next)


# ---------- Facebook Pages (22 Nov 2026) ----------
import facebook_poster as fbp


@mcp.tool()
def facebook_status() -> str:
    """Facebook Page posting for the ACTIVE client: connected Page, other Pages, queue, last posts."""
    def f():
        s = fbp.status()
        s["history"] = fbp.history()[:5]
        return json.dumps(s, ensure_ascii=False, indent=2)
    return _call(f)


@mcp.tool()
def facebook_post(text: str, image_path: str = "", link: str = "") -> str:
    """Publish a post NOW on the ACTIVE client's chosen Facebook Page (optional photo path, or a link for a preview card).
    ALWAYS show Parisa the exact text and get her OK first."""
    def f():
        img = None
        if image_path:
            with open(image_path, "rb") as fh:
                img = fh.read()
        r = fbp.post(text, img, os.path.basename(image_path) or "photo.jpg", link=link, source="claude")
        return "Posted on Facebook: " + r["url"]
    return _call(f)


@mcp.tool()
def facebook_post_next() -> str:
    """Publish the first post waiting in the ACTIVE client's Facebook queue (ready_facebook). Get Parisa's OK first."""
    return _call(fbp.post_next)


if __name__ == "__main__":
    mcp.run()
