# Aviation Daily - weekly report in Google Sheets (free, standard library only)
#
#   python weekly_report.py         -> adds this week's row + refreshes the post tabs, prints the sheet link
#   python weekly_report.py link    -> just prints the sheet link
#   python weekly_report.py login   -> one-time Google sign-in for the sheet (separate from YouTube)
# The sheet is created by this app the first time. The app can only see sheets it created itself.
import json, os, sys, time, urllib.parse
from datetime import date, timedelta

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import youtube_poster as yt
import deep_stats as ds

SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
import clients
SHEETS_TOKEN = os.path.join(HERE, "google_sheets_token.json")
SHEETS_SCOPES = ["https://www.googleapis.com/auth/drive.file"]  # only files this app creates


def login():
    """Separate Google sign-in just for the report sheet (Google won't mix it with YouTube permissions)."""
    old = (yt.SCOPES, yt.TOKEN_FILE, yt.check)
    yt.SCOPES, yt.TOKEN_FILE = SHEETS_SCOPES, SHEETS_TOKEN
    yt.check = lambda: print("Google Sheets connected. The weekly report can now write its sheet.")
    try:
        yt.login()
    finally:
        yt.SCOPES, yt.TOKEN_FILE, yt.check = old


def sheets_token():
    try:
        with open(SHEETS_TOKEN, encoding="utf-8") as f:
            tok = json.load(f)
    except Exception:
        raise yt.YTError("Google Sheets is not connected yet. Double-click 27_connect_google_sheets.bat once.")
    if tok.get("access_token") and tok.get("expires_at", 0) > time.time():
        return tok["access_token"]
    c = yt.load_client()
    try:
        new = yt.http("POST", c["token_uri"], data={"client_id": c["client_id"], "client_secret": c["client_secret"],
                                                     "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"})
    except yt.YTError as e:
        if "invalid_grant" in str(e):
            raise yt.YTError("The Google Sheets sign-in expired. Double-click 27_connect_google_sheets.bat again.")
        raise
    tok["access_token"] = new["access_token"]
    tok["expires_at"] = int(time.time()) + int(new.get("expires_in", 3600)) - 60
    with open(SHEETS_TOKEN, "w", encoding="utf-8") as f:
        json.dump(tok, f, indent=2)
    return tok["access_token"]


def _set_paths(base, info=None):
    """Each client has its own report sheet (id saved in its stats_history)."""
    global CONF, TITLE
    CONF = os.path.join(base, "stats_history", "report_sheet.json")
    name = (info or {}).get("display_name") or "Aviation Daily"
    TITLE = "%s - Weekly Report" % ("Aviation Daily" if name == "aviationdaily" else name)


clients.register(sys.modules[__name__])

SUMMARY_HEAD = ["Week ending", "IG followers", "IG new follows (7d)", "IG unfollows (7d)", "IG accounts reached",
                "IG views", "IG interactions", "IG shares", "IG saves", "YT subscribers", "YT subs net (7d)",
                "YT views (7d)", "YT watch hours (7d)", "YT avg % watched", "Best IG post (views)",
                "Best IG post link", "Best YT video (views 7d)", "Best YT video link"]
IG_HEAD = ["Date", "Type", "Views", "Reach", "Avg watch (s)", "Likes", "Comments", "Shares", "Saves",
           "Interactions", "Follows", "Profile visits", "Caption", "Link"]
YT_HEAD = ["Published", "Title", "Length (s)", "Views", "Likes", "Comments", "% watched (365d)", "Link"]


def _sheets(method, path="", params=None, body=None):
    try:
        return yt.http(method, SHEETS + path, params=params, json_body=body,
                       headers={"Authorization": "Bearer " + sheets_token()})
    except yt.YTError as e:
        t = str(e)
        if "insufficient" in t.lower() or "scope" in t.lower():
            raise yt.YTError("The Google Sheets sign-in has no permission yet. Double-click "
                             "27_connect_google_sheets.bat, tick the box, then try again.")
        if "has not been used" in t or "accessNotConfigured" in t or "SERVICE_DISABLED" in t:
            raise yt.YTError("Google Sheets API is not turned on in 'My First Project'. Open "
                             "https://console.cloud.google.com/apis/library/sheets.googleapis.com"
                             "?project=buoyant-road-512407-d3 , click Enable, wait 2 minutes and try again.")
        raise


def _rng(tab, cell="A1"):
    return "/values/" + urllib.parse.quote("'%s'!%s" % (tab, cell), safe="")


def _load():
    try:
        with open(CONF, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _create():
    tabs = [("Summary", SUMMARY_HEAD), ("Instagram posts", IG_HEAD), ("YouTube videos", YT_HEAD)]
    r = _sheets("POST", body={"properties": {"title": TITLE},
                              "sheets": [{"properties": {"title": t, "gridProperties": {"frozenRowCount": 1}}}
                                         for t, _ in tabs]})
    sid = r["spreadsheetId"]
    ids = {s["properties"]["title"]: s["properties"]["sheetId"] for s in r["sheets"]}
    _sheets("PUT", "/%s%s" % (sid, _rng("Summary")), {"valueInputOption": "RAW"}, {"values": [SUMMARY_HEAD]})
    reqs = []
    for t, head in tabs:
        reqs.append({"repeatCell": {"range": {"sheetId": ids[t], "startRowIndex": 0, "endRowIndex": 1},
                                    "cell": {"userEnteredFormat": {"textFormat": {"bold": True},
                                                                   "backgroundColor": {"red": 0.87, "green": 0.92, "blue": 0.98}}},
                                    "fields": "userEnteredFormat.textFormat.bold,userEnteredFormat.backgroundColor"}})
    _sheets("POST", "/%s:batchUpdate" % sid, body={"requests": reqs})
    conf = {"id": sid, "url": r.get("spreadsheetUrl"), "tabs": ids}
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    with open(CONF, "w", encoding="utf-8") as f:
        json.dump(conf, f, indent=1)
    return conf


def _sheet():
    conf = _load()
    if conf:
        try:
            _sheets("GET", "/" + conf["id"], {"fields": "spreadsheetId"})
            return conf
        except yt.YTError as e:
            if "404" not in str(e) and "not found" not in str(e).lower():
                raise
    return _create()


def _num(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return ""


def build_week():
    end = date.today()
    s, e = (end - timedelta(days=7)).isoformat(), end.isoformat()
    row = {"Week ending": e}
    ig_rows, yt_rows, problems = [], [], []
    # ---- Instagram
    try:
        acc = ds.ig_account(7, quiet=True)
        fu = acc.get("follows_and_unfollows") or {}
        row.update({"IG followers": acc.get("followers"), "IG new follows (7d)": fu.get("FOLLOWER", "") if isinstance(fu, dict) else "",
                    "IG unfollows (7d)": fu.get("NON_FOLLOWER", "") if isinstance(fu, dict) else "",
                    "IG accounts reached": acc.get("reach"), "IG views": acc.get("views"),
                    "IG interactions": acc.get("total_interactions"), "IG shares": acc.get("shares"),
                    "IG saves": acc.get("saves")})
        posts = ds.ig_posts(25, quiet=True)
        for p in posts:
            w = p.get("ig_reels_avg_watch_time")
            ig_rows.append([p["date"], p["type"], _num(p.get("views")), _num(p.get("reach")),
                            round(w / 1000.0, 1) if isinstance(w, (int, float)) else "", _num(p.get("likes")),
                            _num(p.get("comments")), _num(p.get("shares")), _num(p.get("saved")),
                            _num(p.get("total_interactions")), _num(p.get("follows")), _num(p.get("profile_visits")),
                            p.get("caption", ""), p.get("link", "")])
        week = [p for p in posts if p["date"] >= s and isinstance(p.get("views"), int)]
        if week:
            b = max(week, key=lambda p: p["views"])
            row["Best IG post (views)"] = "%s (%s)" % (b["caption"][:60], b["views"])
            row["Best IG post link"] = b.get("link", "")
    except Exception as ex:
        problems.append("Instagram: %s" % ex)
    # ---- YouTube
    try:
        ch = yt._channel()
        row["YT subscribers"] = _num(ch.get("statistics", {}).get("subscriberCount"))
        tot = yt._report(s, e, "views,estimatedMinutesWatched,averageViewPercentage,subscribersGained,subscribersLost")
        if tot:
            t = tot[0]
            row.update({"YT views (7d)": _num(t.get("views")),
                        "YT watch hours (7d)": round(float(t.get("estimatedMinutesWatched") or 0) / 60, 1),
                        "YT avg % watched": round(float(t.get("averageViewPercentage") or 0), 1),
                        "YT subs net (7d)": _num(t.get("subscribersGained")) - _num(t.get("subscribersLost"))
                        if t.get("subscribersGained") is not None else ""})
        top = yt._report(s, e, "views", dimensions="video", sort="-views", max_results=1)
        uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
        ids = [i["contentDetails"]["videoId"] for i in yt.api("GET", "/playlistItems", {
            "part": "contentDetails", "playlistId": uploads, "maxResults": 50}).get("items", [])]
        if top and top[0]["video"] not in ids:
            ids.append(top[0]["video"])
        vids = yt.api("GET", "/videos", {"part": "snippet,statistics,contentDetails", "id": ",".join(ids)}).get("items", []) if ids else []
        ret = {}
        try:
            for r in yt._report((end - timedelta(days=365)).isoformat(), e, "views,averageViewPercentage",
                                dimensions="video", sort="-views", max_results=50):
                ret[r["video"]] = round(float(r["averageViewPercentage"]), 1)
        except Exception:
            pass
        titles = {}
        for v in vids:
            st = v.get("statistics", {})
            titles[v["id"]] = v["snippet"]["title"]
            yt_rows.append([v["snippet"]["publishedAt"][:10], v["snippet"]["title"],
                            ds._dur_seconds(v["contentDetails"].get("duration")), _num(st.get("viewCount")),
                            _num(st.get("likeCount")), _num(st.get("commentCount")), ret.get(v["id"], ""),
                            "https://youtube.com/shorts/" + v["id"]])
        yt_rows.sort(key=lambda r: r[0], reverse=True)
        if top:
            row["Best YT video (views 7d)"] = "%s (%s)" % (titles.get(top[0]["video"], top[0]["video"])[:60], top[0]["views"])
            row["Best YT video link"] = "https://youtube.com/shorts/" + top[0]["video"]
    except Exception as ex:
        problems.append("YouTube: %s" % ex)
    return row, ig_rows, yt_rows, problems


def run():
    conf = _sheet()
    sid = conf["id"]
    row, ig_rows, yt_rows, problems = build_week()
    line = [row.get(h, "") if row.get(h) is not None else "" for h in SUMMARY_HEAD]
    # replace this week's row if the report already ran today, else add a new row
    existing = _sheets("GET", "/%s%s" % (sid, _rng("Summary", "A:A"))).get("values", [])
    hit = next((i + 1 for i, v in enumerate(existing) if v and v[0] == row["Week ending"]), None)
    if hit:
        _sheets("PUT", "/%s%s" % (sid, _rng("Summary", "A%d" % hit)), {"valueInputOption": "USER_ENTERED"}, {"values": [line]})
    else:
        _sheets("POST", "/%s%s:append" % (sid, _rng("Summary", "A1")),
                {"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"}, {"values": [line]})
    for tab, head, rows in (("Instagram posts", IG_HEAD, ig_rows), ("YouTube videos", YT_HEAD, yt_rows)):
        if not rows:
            continue
        _sheets("POST", "/%s%s:clear" % (sid, _rng(tab, "A:Z")), body={})
        _sheets("PUT", "/%s%s" % (sid, _rng(tab)), {"valueInputOption": "USER_ENTERED"}, {"values": [head] + rows})
    print("Weekly report updated (%s): %s" % (row["Week ending"], conf.get("url") or
                                               "https://docs.google.com/spreadsheets/d/%s" % sid))
    print("  IG followers %s (+%s) | IG views %s | YT subscribers %s | YT views 7d %s" % (
        row.get("IG followers", "?"), row.get("IG new follows (7d)", "?"), row.get("IG views", "?"),
        row.get("YT subscribers", "?"), row.get("YT views (7d)", "?")))
    for p in problems:
        print("  PROBLEM %s" % p)


def link():
    conf = _load()
    print(conf.get("url") if conf else "No report sheet yet. Run the weekly report once.")


if __name__ == "__main__":
    clients.banner()
    try:
        cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
        login() if cmd == "login" else link() if cmd == "link" else run()
    except RuntimeError as e:
        print("\nPROBLEM: %s" % e)
        sys.exit(1)
