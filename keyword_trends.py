# -*- coding: utf-8 -*-
"""
Keyword Trends - which YouTube searches are RISING (added 1 Nov 2026)
--------------------------------------------------------------------
vidIQ shows "+1461% this month" because it has years of search data. We build our own history:
every night (and whenever Claude asks) we save the YouTube autocomplete demand (0-100) of every phrase
for the client's watch words, then compare today with the last N days:

  NEW      a phrase that was NOT in the suggestions before and now is  -> something people just started typing
  RISING   same phrase, demand clearly higher than its average of the last N days
  FALLING  the opposite (shown briefly)

Free: uses only YouTube autocomplete (no API quota). Needs 2+ days of snapshots before it can say anything,
and gets better after a week. Demand is a rank inside each watch word's suggestions, not search volume.

Files: clients/<c>/keywords/watch.json (watch words) and keyword_history.sqlite3 (snapshots).
Command line:  python keyword_trends.py snapshot-all     (used by auto_snapshot.bat every night)
               python keyword_trends.py rising [client]
"""
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta

import clients
import keyword_finder as kf

MAX_WATCH = 12


def _db(client):
    p = os.path.join(kf._dir(client), "keyword_history.sqlite3")
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE IF NOT EXISTS snaps (day TEXT, seed TEXT, phrase TEXT, demand INTEGER, "
                "best_pos INTEGER, hits INTEGER, PRIMARY KEY (day, seed, phrase))")
    return con


def _profile(client):
    try:
        import content_profile
        return content_profile.get(client)
    except Exception:  # noqa
        return clients.info(client)


AVIATION_STEMS = ["why do planes", "why do pilots", "what happens if a plane", "why airplanes have",
                  "airplane secrets"]
MAX_STEMS = 8
MAX_AUTO = 10
AUTO_DAYS = 21          # an auto-added word with no NEW/RISING activity for 3 weeks is dropped


def _watch_path(client):
    return os.path.join(kf._dir(client), "watch.json")


def _watch(client):
    j = kf._read(_watch_path(client)) or {}
    if j.get("seeds") is None:                      # default: the client's trend topics
        j["seeds"] = (clients.info(client).get("trend_topics") or [])[:8]
    if j.get("stems") is None:                      # open sentence starts - catch topics we never named
        j["stems"] = AVIATION_STEMS[:] if (clients.info(client).get("niche") == "aviation") else []
    j.setdefault("auto", [])
    return j


def _save_watch(client, j):
    kf._write(_watch_path(client), j)


def watchlist(client, with_kind=False):
    """All words a snapshot covers: my words + open stems + auto-added discoveries."""
    j = _watch(client)
    out, seen = [], set()
    for kind, words in (("mine", j["seeds"][:MAX_WATCH]), ("stem", j["stems"][:MAX_STEMS]),
                        ("auto", [a["seed"] for a in j["auto"]][:MAX_AUTO])):
        for w in words:
            w = kf._clean(w)
            if w and w not in seen:
                seen.add(w)
                out.append((w, kind))
    return out if with_kind else [w for w, _ in out]


def set_watch(client, add="", remove="", add_stems="", remove_stems=""):
    j = _watch(client)
    split = lambda x: [kf._clean(v) for v in str(x or "").split(",") if v.strip()]
    for key, a, r, cap in (("seeds", add, remove, MAX_WATCH), ("stems", add_stems, remove_stems, MAX_STEMS)):
        lst = [kf._clean(v) for v in j[key]]
        for w in split(r):
            lst = [v for v in lst if v != w]
            j["auto"] = [x for x in j["auto"] if x["seed"] != w]
        for w in split(a):
            if w not in lst:
                lst.append(w)
        j[key] = lst[:cap]
    _save_watch(client, j)
    return j


_FILLER = set("why how what does do is are the a an on in of for to after before during meaning test explained".split())


def _short(word):
    """YouTube autocomplete ignores long phrases - keep at most 3 real words ('why cabin lights dim landing'
    -> 'cabin lights dim')."""
    w = [x for x in (word or "").split() if x.lower() not in _FILLER]
    return " ".join(w[:3])


def _add_auto(client, j, word, source, today):
    word = _short(kf._clean(word))
    if not word or len(word) < 3 or len(word) > 60 or word in watchlist(client):
        return False
    j["auto"].append({"seed": word, "source": source, "added": today, "last_active": today})
    if len(j["auto"]) > MAX_AUTO:                    # drop the one quiet for longest
        j["auto"].sort(key=lambda a: a.get("last_active", ""), reverse=True)
        j["auto"] = j["auto"][:MAX_AUTO]
    return True


def grow(client):
    """Layer 3: pull new topics into the watch list from Trend Radar breakouts and today's smart trend topics,
    and drop auto words that stayed quiet for AUTO_DAYS. Returns the words added."""
    j = _watch(client)
    today = datetime.now().strftime("%Y-%m-%d")
    cutoff = (datetime.now() - timedelta(days=AUTO_DAYS)).strftime("%Y-%m-%d")
    j["auto"] = [a for a in j["auto"] if a.get("last_active", a.get("added", today)) >= cutoff]
    added = []
    try:
        import content_profile
        fits = content_profile.matcher(client)
    except Exception:  # noqa
        fits = lambda t, e="": True
    try:                                            # breakouts across many channels (any niche) - keep ours
        import trend_breakout as tbr
        r = tbr.get_hot_trends() or {}
        for b in (r.get("breakouts") or [])[:15]:
            ex = " ".join(e.get("title", "") for e in (b.get("examples") or [])[:3])
            if fits(b.get("term", ""), ex) and _add_auto(client, j, b.get("term", ""), "trend radar", today):
                added.append(b["term"])
    except Exception:  # noqa
        pass
    sm = kf._read(os.path.join(clients.folder(client), "trends", ".smart_topics.json")) or {}
    for t in (sm.get("topics") or [])[:6]:          # Gemini's search phrases for this client
        if _add_auto(client, j, t, "smart trends", today):
            added.append(t)
    _save_watch(client, j)
    return added


def _mark_active(client, words):
    if not words:
        return
    j = _watch(client)
    today = datetime.now().strftime("%Y-%m-%d")
    for a in j["auto"]:
        if a["seed"] in words:
            a["last_active"] = today
    _save_watch(client, j)


def promote_new(client, r, min_demand=60, limit=3):
    """Strong NEW phrases that appeared under an open stem become watch words themselves."""
    j = _watch(client)
    today = datetime.now().strftime("%Y-%m-%d")
    stems = set(kf._clean(x) for x in j["stems"])
    added = []
    for x in r.get("new", []):
        if x["seed"] in stems and x["demand"] >= min_demand and _add_auto(client, j, x["phrase"], "new under '%s'" % x["seed"], today):
            added.append(x["phrase"])
            if len(added) >= limit:
                break
    _save_watch(client, j)
    return added


def snapshot(client, force=False):
    """Save today's autocomplete demand for every watch word. Returns (saved_today, phrases, problems)."""
    day = datetime.now().strftime("%Y-%m-%d")
    con = _db(client)
    try:
        grown = grow(client)
        seeds = watchlist(client)
        have = {r[0] for r in con.execute("SELECT DISTINCT seed FROM snaps WHERE day=?", (day,))}
        prof = _profile(client)
        lang = prof.get("content_lang") if prof.get("content_lang") in ("en", "ar", "fa") else "en"
        market = (prof.get("market") or "US").upper()
        n, problems = 0, []
        for seed in seeds:
            if seed in have and not force:
                continue
            rows, ok = kf.expand(seed, lang, market)
            if not ok:
                problems.append("no suggestions for '%s' (autocomplete didn't answer)" % seed)
                continue
            rows = kf._filter(rows, client, lang)[:120]
            con.execute("DELETE FROM snaps WHERE day=? AND seed=?", (day, seed))
            con.executemany("INSERT OR REPLACE INTO snaps VALUES (?,?,?,?,?,?)",
                            [(day, seed, r["phrase"], r["demand"], r["best_pos"], r["hits"]) for r in rows])
            n += len(rows)
        con.commit()
        if grown:
            problems.append("watching new topics: " + ", ".join(grown))
        return day, n, problems
    finally:
        con.close()


def rising(client, days=7, top=20):
    con = _db(client)
    try:
        dates = [r[0] for r in con.execute("SELECT DISTINCT day FROM snaps ORDER BY day DESC")]
        if not dates:
            return {"days_saved": 0, "new": [], "rising": [], "falling": []}
        last = dates[0]
        start = (datetime.strptime(last, "%Y-%m-%d") - timedelta(days=days)).strftime("%Y-%m-%d")
        base_days = [d for d in dates[1:] if d >= start]
        now = {(s, p): (d, bp) for s, p, d, bp in
               con.execute("SELECT seed, phrase, demand, best_pos FROM snaps WHERE day=?", (last,))}
        out = {"days_saved": len(dates), "last": last, "compared_days": len(base_days), "new": [], "rising": [],
               "falling": []}
        if not base_days:
            return out
        q = "SELECT seed, phrase, demand FROM snaps WHERE day IN (%s)" % ",".join("?" * len(base_days))
        hist = {}
        for s, p, d in con.execute(q, base_days):
            hist.setdefault((s, p), []).append(d)
        seeds_then = {s for s, _ in hist}
        for (s, p), (d, bp) in now.items():
            past = hist.get((s, p))
            if not past:
                if s in seeds_then:                 # the watch word existed before, the phrase didn't
                    out["new"].append({"seed": s, "phrase": p, "demand": d, "best_pos": bp})
                continue
            avg = sum(past) / len(base_days)        # missing days count as 0 demand
            grow = d - avg
            pct = int(round(100 * grow / max(avg, 5)))
            row = {"seed": s, "phrase": p, "demand": d, "before": round(avg), "growth_pct": pct}
            if grow >= 10 and pct >= 25:
                out["rising"].append(row)
        for (s, p), past in hist.items():
            avg = sum(past) / len(base_days)
            d = now.get((s, p), (0, 0))[0]
            if s in {k[0] for k in now} and avg >= 30 and d <= avg - 20:
                out["falling"].append({"seed": s, "phrase": p, "demand": d, "before": round(avg)})
        out["new"].sort(key=lambda r: (-r["demand"], r["best_pos"]))
        out["rising"].sort(key=lambda r: (-r["growth_pct"], -r["demand"]))
        out["falling"].sort(key=lambda r: r["demand"] - r["before"])
        for k in ("new", "rising", "falling"):
            out[k] = out[k][:top]
        return out
    finally:
        con.close()


def report(client, days=7, top=20):
    r = rising(client, days, top)
    _mark_active(client, {x["seed"] for x in r.get("new", []) + r.get("rising", [])})
    promoted = promote_new(client, r)
    w = watchlist(client, with_kind=True)
    lines = ["Keyword Trends - my words: %s" % (", ".join(x for x, k in w if k == "mine") or "-"),
             "  open stems: %s" % (", ".join(x for x, k in w if k == "stem") or "-"),
             "  auto-added: %s" % (", ".join(x for x, k in w if k == "auto") or "-")]
    if promoted:
        lines.append("  NEW strong searches now watched too: " + ", ".join(promoted))
    if r["days_saved"] < 2 or not r.get("compared_days"):
        lines.append("Saved %d day(s) of search data so far. Rising/NEW words appear from the 2nd day and get "
                     "reliable after ~7 days (a snapshot is saved every night at 23:00)." % r["days_saved"])
        return "\n".join(lines)
    lines.append("Today (%s) vs the %d earlier day(s) in the last %d days. demand = 0-100 rank in YouTube suggestions, "
                 "not search volume." % (r["last"], r["compared_days"], days))
    lines.append("\nNEW searches (weren't suggested before):" if r["new"] else "\nNo new searches since last time.")
    for x in r["new"]:
        lines.append("  NEW  %-50s demand %3d  (watch word: %s)" % (x["phrase"][:50], x["demand"], x["seed"]))
    if r["rising"]:
        lines.append("\nRISING:")
    for x in r["rising"]:
        lines.append("  +%d%%  %-48s %d -> %d  (watch word: %s)" % (x["growth_pct"], x["phrase"][:48], x["before"],
                                                                   x["demand"], x["seed"]))
    if r["falling"]:
        lines.append("\nFalling: " + ", ".join("%s (%d->%d)" % (x["phrase"], x["before"], x["demand"])
                                              for x in r["falling"][:8]))
    return "\n".join(lines)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa
        pass
    cmd = sys.argv[1] if len(sys.argv) > 1 else "rising"
    if cmd == "snapshot-all":
        for n in clients.names():
            if not watchlist(n):
                continue
            day, cnt, probs = snapshot(n)
            try:
                report(n)                           # updates auto words' activity + promotes strong NEW ones
            except Exception as e:  # noqa
                probs.append("report: %s" % e)
            print("%s  [%s] keyword snapshot: %d phrases %s" % (datetime.now().strftime("%Y-%m-%d %H:%M"), n, cnt,
                                                               ("; " + "; ".join(probs)) if probs else ""))
    else:
        print(report(sys.argv[2] if len(sys.argv) > 2 else clients.current()))
