"""Channel Report (گزارش وضعیت کانال) - one printable PDF with the state of a client's Instagram + YouTube.

Uses only data the app already has (no new API setup):
  dashboard.summary()  -> KPIs, YouTube daily views (120 d), latest posts of both platforms, insights, calendar
  deep_stats.ig_audience() -> who follows / who engaged (age, gender, country, city), when Instagram gives it
  Pingo's agents       -> Lumi's last nightly report lines + Pingo's best-time-to-post bars (if they ran)
  stats_history/daily  -> follower growth from the nightly snapshots
Then prints it to PDF with Edge (pdf_print.py). Saved in clients/<c>/reports/.

CLI: python channel_report.py [--lang en|fa] [--no-refresh] [--client name]
"""
import html as _html, json, os, statistics, sys
from datetime import datetime, timedelta

import clients
import pdf_print

T = {
 "en": {"title": "Channel report", "period": "Last 28 days", "made": "Made", "kpi": "The numbers",
        "igf": "Instagram followers", "igv": "Instagram views · 28 d", "igr": "Accounts reached · 28 d",
        "ige": "Engagement · 28 d", "ytv": "YouTube views · 28 d", "yts": "YouTube subscribers", "ytn": "YouTube videos",
        "vs": "vs previous 28 days", "since": "since", "yt_chart": "YouTube views per day (last 8 weeks)",
        "avg7": "7-day average", "fol_chart": "Follower growth (nightly snapshots)", "week": "This week vs last week",
        "metric": "", "this_w": "Last 7 days", "last_w": "7 days before", "chg": "Change",
        "yt_views_w": "YouTube views", "yt_subs_w": "New YouTube subscribers",
        "top_ig": "Top Instagram posts", "top_yt": "Top YouTube videos", "post": "Post", "date": "Date", "views": "Views",
        "likes": "Likes", "cmts": "Comments", "watch": "Avg watch", "perday": "Views/day",
        "low": "Posts that need a look (less than half the typical views)", "typical": "Typical post",
        "aud": "Audience (Instagram)", "followers_a": "Your followers", "engaged_a": "People who engaged this month",
        "age": "Age", "gender": "Gender", "country": "Country", "city": "City",
        "best": "Best time to post", "insights": "What the data says", "lumi": "Lumi's last report",
        "tip": "Tip", "next": "Coming up (Content Studio)", "status_written": "written", "status_idea": "idea",
        "no_aud": "Instagram shows audience data only when the account has about 100+ followers.",
        "lag": "YouTube Analytics numbers arrive 2-3 days late, so the last days of the chart are not complete yet.",
        "foot": "All numbers come straight from the Instagram Graph API and the YouTube Data/Analytics APIs. Nothing is estimated except where it says so.",
        "app": "Social Hub · Channel Report", "problems": "Some parts could not be loaded"},
 "fa": {"title": "گزارش وضعیت کانال", "period": "۲۸ روز گذشته", "made": "تاریخ", "kpi": "عددها",
        "igf": "فالوئر اینستاگرام", "igv": "بازدید اینستاگرام · ۲۸ روز", "igr": "حساب‌های دیده‌شده · ۲۸ روز",
        "ige": "تعامل · ۲۸ روز", "ytv": "بازدید یوتیوب · ۲۸ روز", "yts": "سابسکرایبر یوتیوب", "ytn": "ویدیوهای یوتیوب",
        "vs": "نسبت به ۲۸ روز قبل", "since": "از", "yt_chart": "بازدید روزانه‌ی یوتیوب (۸ هفته‌ی اخیر)",
        "avg7": "میانگین ۷ روزه", "fol_chart": "رشد فالوئر (عکس‌های شبانه)", "week": "این هفته در برابر هفته‌ی قبل",
        "metric": "", "this_w": "۷ روز اخیر", "last_w": "۷ روز قبل از آن", "chg": "تغییر",
        "yt_views_w": "بازدید یوتیوب", "yt_subs_w": "سابسکرایبر جدید یوتیوب",
        "top_ig": "بهترین پست‌های اینستاگرام", "top_yt": "بهترین ویدیوهای یوتیوب", "post": "پست", "date": "تاریخ", "views": "بازدید",
        "likes": "لایک", "cmts": "کامنت", "watch": "میانگین تماشا", "perday": "بازدید در روز",
        "low": "پست‌هایی که باید بررسی شوند (کمتر از نصف بازدید معمول)", "typical": "پست معمولی",
        "aud": "مخاطبان (اینستاگرام)", "followers_a": "فالوئرها", "engaged_a": "کسانی که این ماه تعامل داشتند",
        "age": "سن", "gender": "جنسیت", "country": "کشور", "city": "شهر",
        "best": "بهترین زمان پست", "insights": "داده‌ها چه می‌گویند", "lumi": "آخرین گزارش لومی",
        "tip": "نکته", "next": "برنامه‌ی بعدی (Content Studio)", "status_written": "نوشته شده", "status_idea": "ایده",
        "no_aud": "اینستاگرام فقط وقتی حساب حدود ۱۰۰ فالوئر یا بیشتر دارد آمار مخاطب را نشان می‌دهد.",
        "lag": "عددهای YouTube Analytics با ۲ تا ۳ روز تأخیر می‌رسند؛ چند روز آخر نمودار هنوز کامل نیست.",
        "foot": "همه‌ی عددها مستقیم از Instagram Graph API و YouTube Data/Analytics API آمده‌اند و تخمینی نیستند مگر جایی که گفته شده.",
        "app": "Social Hub · گزارش کانال", "problems": "بعضی بخش‌ها بارگذاری نشدند"},
}
e = lambda x: _html.escape(str(x if x is not None else ""))


def _n(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return "–"
    if abs(x) >= 1e6:
        return "%.1fM" % (x / 1e6)
    if abs(x) >= 1e4:
        return "%.0fk" % (x / 1e3)
    if abs(x) >= 1e3:
        return "%.1fk" % (x / 1e3)
    return "{:,}".format(int(round(x)))


def _title(x, n=70):
    x = (x or "").strip()
    if len(x) >= 58 and x[-1:] not in ".!?…)":            # the dashboard cuts long titles at 60 characters
        x = x[:n].rstrip() + "…"
    return x[:n + 1]


def _pct(a, b):
    if not b:
        return None
    return round(100.0 * (a - b) / b)


def _chg(p):
    if p is None:
        return ""
    cls = "up" if p > 0 else "down" if p < 0 else "flat"
    return '<span class="%s">%s%d%%</span>' % (cls, "+" if p > 0 else "", p)


# ---------------------------------------------------------------- data
def _snapshots(client):
    d = os.path.join(clients.folder(client), "stats_history", "daily")
    out = []
    try:
        names = sorted(x for x in os.listdir(d) if x.endswith(".json"))
    except OSError:
        return out
    for name in names[-120:]:
        try:
            with open(os.path.join(d, name), encoding="utf-8") as f:
                s = json.load(f)
            out.append({"date": name[:-5],
                        "ig": int(((s.get("instagram") or {}).get("account") or {}).get("followers") or 0) or None,
                        "yt": int(((s.get("youtube") or {}).get("channel") or {}).get("subscribers") or 0) or None})
        except (OSError, ValueError, TypeError):
            pass
    return out


def collect(client, refresh=True):
    import dashboard
    data = {"client": client, "name": clients.info(client).get("display_name") or client,
            "made": datetime.now().strftime("%Y-%m-%d %H:%M"), "problems": []}
    data["dash"] = dashboard.summary(client, refresh=refresh)
    data["problems"] += data["dash"].get("problems") or []
    try:
        import pingo_agents as pa
        data["lumi"] = pa.latest(client, "lumi")
        data["best"] = pa.latest(client, "pingo")
        try:
            data["audience"] = pa._with_client(client, lambda ig, ds: ds.ig_audience(quiet=True))
        except Exception as ex:  # noqa
            data["audience"] = None
            data["problems"].append("Audience: %s" % str(ex)[:120])
    except Exception as ex:  # noqa
        data["problems"].append("Agents: %s" % str(ex)[:120])
    data["snapshots"] = _snapshots(client)
    return data


# ---------------------------------------------------------------- charts (inline SVG, print-safe)
def _bar_chart(days, avg_label):
    if not days:
        return ""
    W, H, P = 760, 210, 34
    vals = [d["views"] or 0 for d in days]
    mx = max(vals) or 1
    bw = (W - P - 10) / len(days)
    bars, labels = [], []
    for i, d in enumerate(days):
        h = (H - 40) * vals[i] / mx
        x = P + i * bw
        bars.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="1.5" fill="#BFB1FF"/>' % (x + 1, H - 22 - h, max(bw - 2, 1), h))
        if i % 7 == 0:
            labels.append('<text x="%.1f" y="%d" font-size="9" fill="#7680B0">%s</text>' % (x, H - 8, e(d["date"][5:])))
    pts = []
    for i in range(len(vals)):
        w = vals[max(0, i - 6):i + 1]
        a = sum(w) / len(w)
        pts.append("%.1f,%.1f" % (P + i * bw + bw / 2, H - 22 - (H - 40) * a / mx))
    grid = "".join('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="#EEF0F7"/><text x="2" y="%.1f" font-size="9" fill="#7680B0">%s</text>'
                   % (P, W, H - 22 - (H - 40) * f, H - 22 - (H - 40) * f, H - 19 - (H - 40) * f, _n(mx * f)) for f in (0, .5, 1))
    return ('<svg viewBox="0 0 %d %d" width="100%%" role="img">%s%s<polyline points="%s" fill="none" stroke="#5B3FD6" stroke-width="2.2"/>%s'
            '<rect x="%d" y="2" width="12" height="3" fill="#5B3FD6"/><text x="%d" y="8" font-size="9" fill="#5B3FD6">%s</text></svg>'
            % (W, H, grid, "".join(bars), " ".join(pts), "".join(labels), W - 130, W - 114, e(avg_label)))


def _line_chart(snaps):
    pts = [s for s in snaps if s.get("ig")]
    if len(pts) < 2:
        return ""
    W, H, P = 760, 150, 34
    vs = [s["ig"] for s in pts]
    lo, hi = min(vs), max(vs)
    rng = (hi - lo) or 1
    step = (W - P - 20) / (len(pts) - 1)
    xy = [(P + i * step, H - 24 - (H - 44) * (v - lo) / rng) for i, v in enumerate(vs)]
    dots = "".join('<circle cx="%.1f" cy="%.1f" r="3" fill="#1FC2B5"/><text x="%.1f" y="%.1f" font-size="9" text-anchor="middle" fill="#1B1F3B">%s</text>'
                   '<text x="%.1f" y="%d" font-size="9" text-anchor="middle" fill="#7680B0">%s</text>'
                   % (x, y, x, y - 7, v, x, H - 6, e(pts[i]["date"][5:])) for i, ((x, y), v) in enumerate(zip(xy, vs)))
    return ('<svg viewBox="0 0 %d %d" width="100%%" role="img"><polyline points="%s" fill="none" stroke="#1FC2B5" stroke-width="2.4"/>%s</svg>'
            % (W, H, " ".join("%.1f,%.1f" % p for p in xy), dots))


def _hbars(d, n=6):
    if not isinstance(d, dict) or not d:
        return '<p class="dim">–</p>'
    nums = {k: v for k, v in d.items() if isinstance(v, (int, float))}
    tot = sum(nums.values()) or 1
    rows = sorted(nums.items(), key=lambda kv: -kv[1])[:n]
    return "".join('<div class="hb"><span class="k">%s</span><span class="bar"><i style="width:%.0f%%"></i></span><span class="v">%.0f%%</span></div>'
                   % (e(k), 100.0 * v / rows[0][1], 100.0 * v / tot) for k, v in rows)


# ---------------------------------------------------------------- HTML
def report_html(data, lang="en"):
    lang = "fa" if lang == "fa" else "en"
    t = T[lang]
    d = data["dash"]
    k = d.get("kpi") or {}
    yt = d.get("youtube") or {}
    ig = d.get("instagram") or {}
    daily = yt.get("daily") or []
    H = []
    H.append('<header>%s<div class="kicker">%s</div><h1>%s</h1><div class="sub">%s · %s %s</div></header>'
             % (pdf_print.logo_html(dark=True), e(t["title"]), e(data["name"]), e(t["period"]), e(t["made"]), e(data["made"])))
    if data.get("problems"):
        H.append('<p class="warn">⚠️ %s: %s</p>' % (e(t["problems"]), e("; ".join(data["problems"])[:400])))

    # KPIs
    snaps = data.get("snapshots") or []
    first = next((s for s in snaps if s.get("ig")), None)
    igf_chg = ""
    if first and k.get("ig_followers") and first["ig"] and first["date"] != snaps[-1]["date"]:
        diff = k["ig_followers"] - first["ig"]
        igf_chg = '<small>%s%d %s %s</small>' % ("+" if diff >= 0 else "", diff, e(t["since"]), e(first["date"][5:]))
    yt28 = sum((x["views"] or 0) for x in daily[-28:])
    ytp = sum((x["views"] or 0) for x in daily[-56:-28])
    cards = [(t["igf"], _n(k.get("ig_followers")), igf_chg, "#FF5A7A"),
             (t["igv"], _n(k.get("ig_views_28d")), "", "#FF5A7A"),
             (t["igr"], _n(k.get("ig_reach_28d")), "", "#FF5A7A"),
             (t["ige"], ("%s%%" % k["ig_engagement_pct"]) if k.get("ig_engagement_pct") is not None else "–", "", "#FF5A7A"),
             (t["ytv"], _n(k.get("yt_views_28d")), ('<small>%s %s</small>' % (_chg(_pct(yt28, ytp)), e(t["vs"]))) if ytp else "", "#E03A3A"),
             (t["yts"], _n(k.get("yt_subscribers")), "", "#E03A3A"),
             (t["ytn"], _n(k.get("yt_videos")), "", "#E03A3A")]
    H.append('<section><h2>%s</h2><div class="kpis">%s</div></section>' % (e(t["kpi"]), "".join(
        '<div class="kpi" style="border-top-color:%s"><span>%s</span><b>%s</b>%s</div>' % (c, e(a), e(b), x) for a, b, x, c in cards)))

    # week vs week
    if len(daily) >= 14:
        w1, w0 = daily[-7:], daily[-14:-7]
        rows = [(t["yt_views_w"], sum(x["views"] or 0 for x in w1), sum(x["views"] or 0 for x in w0)),
                (t["yt_subs_w"], sum(x.get("subs") or 0 for x in w1), sum(x.get("subs") or 0 for x in w0))]
        H.append('<section><h2>%s</h2><table class="grid"><tr><th></th><th>%s</th><th>%s</th><th>%s</th></tr>%s</table></section>'
                 % (e(t["week"]), e(t["this_w"]), e(t["last_w"]), e(t["chg"]), "".join(
                     '<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>' % (e(a), _n(b), _n(c), _chg(_pct(b, c))) for a, b, c in rows)))

    # charts
    if daily:
        win = daily[-56:]
        first_i = next((i for i, x in enumerate(win) if x.get("views")), 0)
        win = win[max(0, first_i - 2):]                     # skip the empty weeks before the channel started
        H.append('<section><h2>%s</h2>%s<p class="dim small">%s</p></section>' % (e(t["yt_chart"]), _bar_chart(win, t["avg7"]), e(t["lag"])))
    lc = _line_chart(snaps)
    if lc:
        H.append('<section><h2>%s</h2>%s</section>' % (e(t["fol_chart"]), lc))

    # top posts
    def table(items, title, igmode):
        items = sorted(items, key=lambda p: -(p.get("views") or 0))
        if not items:
            return ""
        rows = []
        for p in items[:6]:
            w = ("%.0f s" % (p["watch_ms"] / 1000.0)) if igmode and p.get("watch_ms") else "–"
            rows.append('<tr><td class="pt">%s<a href="%s">%s</a></td><td>%s</td><td><b>%s</b></td><td>%s</td><td>%s</td><td>%s</td></tr>'
                        % (('<img src="%s" alt="">' % e(p["thumb"])) if p.get("thumb") else "", e(p.get("link", "")),
                           e(_title(p.get("title"))), e((p.get("date") or "")[5:]), _n(p.get("views")), _n(p.get("likes")),
                           _n(p.get("comments")), w if igmode else _n(p.get("per_day"))))
        return ('<section><h2>%s</h2><table class="grid posts"><tr><th>%s</th><th>%s</th><th>%s</th><th>%s</th><th>%s</th><th>%s</th></tr>%s</table></section>'
                % (e(title), e(t["post"]), e(t["date"]), e(t["views"]), e(t["likes"]), e(t["cmts"]), e(t["watch"] if igmode else t["perday"]), "".join(rows)))
    H.append(table(ig.get("posts") or [], t["top_ig"], True))
    H.append(table(yt.get("videos") or [], t["top_yt"], False))

    # low performers
    allp = [p for p in (ig.get("posts") or []) if p.get("views") is not None]
    if len(allp) >= 4:
        med = statistics.median(p["views"] for p in allp)
        low = [p for p in allp if p["views"] < med / 2]
        if low:
            H.append('<section><h2>%s</h2><p class="dim">%s: %s</p><ul>%s</ul></section>' % (
                e(t["low"]), e(t["typical"]), _n(med), "".join('<li>%s – <b>%s</b></li>' % (e(_title(p.get("title"), 80)), _n(p["views"])) for p in low[:5])))

    # audience
    aud = data.get("audience")
    if isinstance(aud, dict) and any(isinstance(v, dict) and v for part in aud.values() if isinstance(part, dict) for v in part.values()):
        blocks = []
        for metric, label in (("follower_demographics", t["followers_a"]), ("engaged_audience_demographics", t["engaged_a"])):
            part = aud.get(metric) or {}
            if not any(isinstance(v, dict) and v for v in part.values()):
                continue
            blocks.append('<div class="audcol"><h3>%s</h3>%s</div>' % (e(label), "".join(
                '<div class="audbox"><b>%s</b>%s</div>' % (e(t[bd]), _hbars(part.get(bd), 5 if bd != "gender" else 3))
                for bd in ("age", "gender", "country", "city"))))
        H.append('<section class="aud"><h2>%s</h2><div class="audgrid">%s</div></section>' % (e(t["aud"]), "".join(blocks)))
    elif aud is not None:
        H.append('<section><h2>%s</h2><p class="dim">%s</p></section>' % (e(t["aud"]), e(t["no_aud"])))

    # best time
    b = data.get("best")
    if b and b.get("bars"):
        mx = max((x.get("value") or 0) for x in b["bars"]) or 1
        H.append('<section><h2>%s: %s</h2>%s<ul>%s</ul><p class="dim small">Pingo · %s</p></section>' % (
            e(t["best"]), e(b.get("best", "")),
            "".join('<div class="hb"><span class="k">%s</span><span class="bar"><i style="width:%.0f%%"></i></span><span class="v">%s (%s)</span></div>'
                    % (e(x["label"]), 100.0 * (x.get("value") or 0) / mx, _n(x.get("value")), x.get("n", "")) for x in b["bars"]),
            "".join("<li>%s</li>" % e(x) for x in (b.get("lines") or [])[:3]), e(b.get("ran_at", ""))))

    # insights + lumi
    ins = d.get("insights") or []
    li = data.get("lumi") or {}
    if ins or li.get("lines"):
        body = "".join('<div class="ins"><b>%s</b> %s</div>' % (e(x.get("title", "")), e(x.get("text", ""))) for x in ins)
        if li.get("lines"):
            body += '<h3>%s <span class="dim small">(%s)</span></h3><ul>%s</ul>' % (e(t["lumi"]), e(li.get("ran_at", "")), "".join("<li>%s</li>" % e(x) for x in li["lines"]))
        if li.get("tip"):
            body += '<p class="tip">💡 <b>%s:</b> %s</p>' % (e(t["tip"]), e(li["tip"]))
        H.append('<section><h2>%s</h2>%s</section>' % (e(t["insights"]), body))

    cal = d.get("calendar") or []
    if cal:
        H.append('<section><h2>%s</h2><ul>%s</ul></section>' % (e(t["next"]), "".join(
            '<li>%s %s <span class="dim">(%s)</span></li>' % (e(c.get("date") or ""), e(c.get("title", "")[:90]),
                                                            e(t.get("status_" + str(c.get("status")), c.get("status", "")))) for c in cal[:8])))

    H.append('<footer>%s<br>%s · %s</footer>' % (e(t["foot"]), e(t["app"]), e(data["made"])))
    css = """
@page{size:A4;margin:14mm 12mm}
*{box-sizing:border-box}
body{font-family:"Segoe UI",Vazirmatn,Tahoma,Arial,sans-serif;color:#1B1F3B;font-size:10.5pt;line-height:1.55;margin:0;background:#fff}
.page{max-width:840px;margin:0 auto;padding:20px}
header{background:linear-gradient(135deg,#0B1028,#2A1F6B);color:#fff;border-radius:16px;padding:18px 20px;margin-bottom:12px;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.kicker{color:#4FD1FF;font-weight:800;font-size:9pt;text-transform:uppercase;letter-spacing:.6px}
h1{font-size:22pt;margin:2px 0}
.sub{color:#C9CDF0;font-weight:600}
section{margin:14px 0;page-break-inside:avoid}
h2{font-size:12.5pt;margin:0 0 7px;color:#5B3FD6;border-bottom:1px solid #E3E6F5;padding-bottom:3px}
h3{font-size:10.5pt;margin:8px 0 4px}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.kpi{border:1px solid #E3E6F5;border-top:4px solid;border-radius:12px;padding:8px 10px;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.kpi span{display:block;color:#5A6185;font-size:8.5pt;font-weight:700}
.kpi b{font-size:17pt;line-height:1.2}
.kpi small{display:block;font-size:8pt;color:#5A6185}
.up{color:#0E9F6E;font-weight:800}.down{color:#D6304F;font-weight:800}.flat{color:#7680B0;font-weight:800}
table.grid{border-collapse:collapse;width:100%}
.grid th,.grid td{padding:4px 6px;border-bottom:1px solid #EEF0F7;text-align:start;vertical-align:middle}
.grid th{font-size:8.5pt;color:#5A6185}
.posts td.pt{display:flex;align-items:center;gap:8px}
.posts img{width:46px;height:46px;object-fit:cover;border-radius:6px;flex:none}
.posts a{color:#1B1F3B;text-decoration:none;font-weight:600}
.dim{color:#7680B0}.small{font-size:8.5pt}
.warn{color:#9A6400;font-weight:700}
ul{margin:4px 0;padding-inline-start:20px}
.hb{display:grid;grid-template-columns:110px 1fr 90px;gap:8px;align-items:center;font-size:9.5pt;margin:2px 0}
.bar{height:9px;background:#EEF0F7;border-radius:9px;overflow:hidden;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.bar i{display:block;height:100%;background:#1FC2B5;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.audgrid{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.audbox{margin:6px 0}.audbox b{font-size:9pt;color:#5A6185}
.audcol .hb{grid-template-columns:90px 1fr 40px}
.ins{margin:4px 0}
.tip{background:#F2FCFB;border:1px solid #BDEDE8;border-radius:10px;padding:8px 10px}
footer{margin-top:16px;border-top:1px solid #E3E6F5;padding-top:8px;color:#7680B0;font-size:8.5pt}
svg text{font-family:inherit}
"""
    return ('<!doctype html><html lang="%s" dir="%s"><head><meta charset="utf-8"><title>%s</title><style>%s</style></head>'
            '<body><div class="page">%s</div></body></html>'
            % (lang, "rtl" if lang == "fa" else "ltr", e("%s - %s" % (t["title"], data["name"])), css, "\n".join(H)))


def make(client=None, lang="en", refresh=True):
    """Returns (path, is_pdf)."""
    client = client or clients.current()
    data = collect(client, refresh)
    d = os.path.join(clients.folder(client), "reports")
    os.makedirs(d, exist_ok=True)
    stem = "channel_report_%s_%s" % (datetime.now().strftime("%Y-%m-%d_%H%M"), lang)
    hp, pp = os.path.join(d, stem + ".html"), os.path.join(d, stem + ".pdf")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(report_html(data, lang))
    out = pdf_print.html_to_pdf(hp, pp)
    return (out, True) if out else (hp, False)


def pdf_name(client):
    return "Channel report - %s - %s.pdf" % (clients.info(client).get("display_name") or client, datetime.now().strftime("%Y-%m-%d"))


if __name__ == "__main__":
    a = sys.argv[1:]
    lg = a[a.index("--lang") + 1] if "--lang" in a else "en"
    cl = a[a.index("--client") + 1] if "--client" in a else None
    print("Collecting Instagram + YouTube numbers (about 30-60 s)...")
    path, ok = make(cl, lg, "--no-refresh" not in a)
    print(("PDF saved: " if ok else "No Edge/Chrome found - open this and use Print > Save as PDF: ") + path)
    if os.name == "nt":
        os.startfile(path)
