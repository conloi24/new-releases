#!/usr/bin/env python3
"""Monthly new-release report built from TMDB.

Collects English-language movies (US theatrical or on a major US streamer) and
new TV series premieres (major US networks or streamers) for one calendar
month, saves them to data/YYYY-MM.json and rebuilds docs/index.html.

Standard library only, so nothing needs to be installed.

Usage:
    python releases.py                  # report on the previous month
    REPORT_MONTH=2026-11 python releases.py
    python releases.py --render-only    # rebuild the page from saved data
    python releases.py --year           # year-end "sleeper hits" report (last year)
    REPORT_YEAR=2027 python releases.py --year
"""
import calendar
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DOCS_DIR = ROOT / "docs"
MY_LIST = ROOT / "my_list.json"

# ----------------------------------------------------------------------------
# SETTINGS - edit these to change what shows up
# ----------------------------------------------------------------------------
LANGUAGE = "en"            # original language
REGION = "US"
# How many titles to list per month, ranked by TMDB popularity. Anything lower is
# dropped, except a short "just missed the cut" list so a borderline title can
# still be spotted. Raise the numbers if you feel real releases are being cut.
SHOW_MOVIES = 25
SHOW_TV = 15
JUST_MISSED = 10
MAX_PAGES = 25             # 20 results per page, so 500 per query

# TMDB genre IDs to leave out. Documentary (99) and Animation (16) are kept.
EXCLUDE_MOVIE_GENRES = {10770}                     # TV Movie
EXCLUDE_TV_GENRES = {10762, 10763, 10764, 10767}   # Kids, News, Reality, Talk

# US theatrical release types: 2 = limited, 3 = wide
THEATRICAL_TYPES = "2|3"

# A movie must be at most this many days older than the report month to count as
# "new". This drops re-releases and anniversary screenings of old films, which
# TMDB lists as US theatrical releases. Raise it if you want to catch more.
NEW_WINDOW_DAYS = 365

# Holiday-themed titles are skipped when their release date falls in these months.
# A title is skipped if its name or description contains any of the words.
HOLIDAY_MONTHS = {10, 11, 12}
HOLIDAY_WORDS = ("christmas", "xmas", "hanukkah", "chanukah", "kwanzaa", "thanksgiving",
                 "santa claus", "holiday season", "the holidays", "festive")

# TMDB's "Family" genre only adds a small tag. It never blocks anything.
FAMILY_GENRE = 10751

# Year-end "sleeper hits": titles that were NOT on a monthly top list but are now
# popular and well rated. The first report is for SLEEPER_FIRST_YEAR and covers only
# that year; later reports cover the previous October-December plus the whole year.
SLEEPER_FIRST_YEAR = 2027
SLEEPER_MIN_VOTES_MOVIE = 300
SLEEPER_MIN_VOTES_TV = 150
SLEEPER_MIN_RATING = 6.5
SLEEPER_SHOW_MOVIES = 15
SLEEPER_SHOW_TV = 10

# Streaming services. They are found by NAME in TMDB's own provider list, so a
# changed ID can't break them. An entry matches a provider whose name starts with
# one of the words (or equals "max" exactly). Paid plans with ads are kept. Free
# ad-supported tiers, Kids profiles, channel add-ons and storefronts are skipped.
PROVIDER_MATCH = {
    "Netflix": ("netflix",),
    "Prime Video": ("amazon prime video",),
    "Disney+": ("disney plus", "disney+"),
    "Hulu": ("hulu",),
    "Max": ("hbo max", "max"),
    "Apple TV+": ("apple tv",),
    "Peacock": ("peacock",),
    "Paramount+": ("paramount",),
}
SKIP_PROVIDER_WORDS = ("store", "free", "kids", "channel")

# Used only if TMDB's provider list can't be fetched.
FALLBACK_PROVIDER_IDS = [8, 9, 337, 15, 1899, 350, 386, 531]

# TV networks and streamers (TMDB network IDs)
NETWORKS = {
    6: "NBC", 2: "ABC", 16: "CBS", 19: "FOX", 71: "The CW",
    49: "HBO", 3186: "HBO Max", 67: "Showtime", 88: "FX", 174: "AMC",
    318: "Starz", 80: "Adult Swim", 47: "Comedy Central", 68: "TBS",
    41: "TNT", 30: "USA Network", 1267: "Freeform", 2076: "Paramount Network",
    77: "Syfy", 213: "Netflix", 1024: "Prime Video", 453: "Hulu",
    2739: "Disney+", 2552: "Apple TV", 3353: "Peacock", 4330: "Paramount+",
}

# ----------------------------------------------------------------------------
KEY = os.environ.get("TMDB_API_KEY", "").strip()
HOLIDAY_RE = re.compile("|".join(re.escape(w) for w in HOLIDAY_WORDS), re.I)


class TMDBError(Exception):
    pass


def api(path, **params):
    """GET a TMDB v3 endpoint. Accepts either a v3 API key or a v4 read token."""
    headers = {"accept": "application/json"}
    if KEY.startswith("eyJ"):
        headers["Authorization"] = "Bearer " + KEY
    else:
        params["api_key"] = KEY
    url = "https://api.themoviedb.org/3%s?%s" % (path, urllib.parse.urlencode(params))
    last = None
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(2 * (attempt + 1))
                continue
            raise TMDBError("TMDB returned %s for %s (check your API key)" % (e.code, path))
        except urllib.error.URLError as e:
            last = str(e.reason)
            time.sleep(2 * (attempt + 1))
    raise TMDBError("TMDB request failed for %s: %s" % (path, last))


def fetch_all(path, **params):
    results = []
    page = 1
    while True:
        d = api(path, page=page, **params)
        results.extend(d.get("results", []))
        if page >= d.get("total_pages", 1):
            break
        if page >= MAX_PAGES:
            print("  WARNING: hit the %d-page cap on %s" % (MAX_PAGES, path))
            break
        page += 1
    return results


# ----------------------------------------------------------------------------
# Dates
# ----------------------------------------------------------------------------
def previous_month(today=None):
    today = today or dt.datetime.now(dt.timezone.utc).date()
    last = today.replace(day=1) - dt.timedelta(days=1)
    return "%04d-%02d" % (last.year, last.month)


def month_range(ym):
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", ym):
        raise SystemExit("REPORT_MONTH must look like 2026-11, got %r" % ym)
    y, m = int(ym[:4]), int(ym[5:])
    return "%s-01" % ym, "%s-%02d" % (ym, calendar.monthrange(y, m)[1])


# ----------------------------------------------------------------------------
# Collecting
# ----------------------------------------------------------------------------
def _add(items, r, tag, kind, exclude, stats, earliest=None,
         min_votes=0, min_rating=0.0, rich=False):
    if set(r.get("genre_ids") or []) & exclude:
        stats["genre"] += 1
        return
    if not r.get("poster_path") or not (r.get("overview") or "").strip():
        stats["empty"] += 1  # empty placeholder entries
        return
    title = r.get("title") if kind == "movie" else r.get("name")
    date = r.get("release_date") if kind == "movie" else r.get("first_air_date")
    if not title or not date or len(date) < 10:
        stats["empty"] += 1
        return
    if earliest and date < earliest:
        stats["old"] += 1  # re-release of an older title
        return
    if int(date[5:7]) in HOLIDAY_MONTHS and HOLIDAY_RE.search("%s %s" % (title, r.get("overview") or "")):
        stats["holiday"].add(title)  # holiday-themed
        return
    if (r.get("vote_count") or 0) < min_votes or (r.get("vote_average") or 0) < min_rating:
        stats["quality"] += 1
        return
    item = items.setdefault(r["id"], {
        "id": r["id"], "title": title, "date": date, "year": date[:4],
        "popularity": round(r.get("popularity") or 0, 1), "tags": [],
    })
    if rich:
        item["rating"] = round(r.get("vote_average") or 0, 1)
        item["votes"] = r.get("vote_count") or 0
    for t in (tag, "Family" if FAMILY_GENRE in (r.get("genre_ids") or []) else None):
        if t and t not in item["tags"]:
            item["tags"].append(t)


def new_stats():
    return {"genre": 0, "empty": 0, "old": 0, "quality": 0, "holiday": set()}


def report_stats(stats):
    print("  skipped: %d older titles (re-releases), %d excluded genres, %d without poster/description"
          % (stats["old"], stats["genre"], stats["empty"]))
    if stats["quality"]:
        print("  skipped: %d below the vote/rating minimum" % stats["quality"])
    if stats["holiday"]:
        names = sorted(stats["holiday"])
        print("  skipped %d holiday-themed: %s%s"
              % (len(names), "; ".join(names[:40]), " ..." if len(names) > 40 else ""))


def collect_movies(start, end, providers):
    items, stats = {}, new_stats()
    earliest = (dt.date.fromisoformat(start) - dt.timedelta(days=NEW_WINDOW_DAYS)).isoformat()
    common = dict(language="en-US", with_original_language=LANGUAGE,
                  include_adult="false", sort_by="popularity.desc")
    print("Movies: US theatrical releases")
    for r in fetch_all("/discover/movie", region=REGION,
                       with_release_type=THEATRICAL_TYPES,
                       **{"release_date.gte": start, "release_date.lte": end}, **common):
        _add(items, r, "Theatrical", "movie", EXCLUDE_MOVIE_GENRES, stats, earliest)
    print("  %d kept so far" % len(items))
    print("Movies: on a major US streamer")
    for r in fetch_all("/discover/movie", watch_region=REGION,
                       with_watch_providers="|".join(map(str, providers)),
                       with_watch_monetization_types="flatrate",
                       **{"primary_release_date.gte": start, "primary_release_date.lte": end},
                       **common):
        _add(items, r, "Streaming", "movie", EXCLUDE_MOVIE_GENRES, stats, earliest)
    print("  %d kept in total" % len(items))
    report_stats(stats)
    return list(items.values())


def collect_tv(start, end, providers):
    items, stats = {}, new_stats()
    common = dict(language="en-US", with_original_language=LANGUAGE,
                  sort_by="popularity.desc",
                  **{"first_air_date.gte": start, "first_air_date.lte": end})
    print("TV: US networks and streamers")
    for r in fetch_all("/discover/tv", with_networks="|".join(map(str, NETWORKS)), **common):
        _add(items, r, None, "tv", EXCLUDE_TV_GENRES, stats)
    print("  %d kept so far" % len(items))
    print("TV: on a major US streamer")
    for r in fetch_all("/discover/tv", watch_region=REGION,
                       with_watch_providers="|".join(map(str, providers)),
                       with_watch_monetization_types="flatrate", **common):
        _add(items, r, None, "tv", EXCLUDE_TV_GENRES, stats)
    print("  %d kept in total" % len(items))
    report_stats(stats)
    return list(items.values())


def year_window(year):
    start = "%d-01-01" % year if year == SLEEPER_FIRST_YEAR else "%d-10-01" % (year - 1)
    return start, "%d-12-31" % year


def shown_ids(start, end):
    """IDs that were on a monthly top list (not 'just missed') inside the window."""
    seen = {"movie": set(), "tv": set()}
    for f in DATA_DIR.glob("????-??.json"):
        if not (start[:7] <= f.stem <= end[:7]):
            continue
        d = json.loads(f.read_text())
        for kind, key, n in (("movie", "movies", SHOW_MOVIES), ("tv", "tv", SHOW_TV)):
            seen[kind].update(i["id"] for i in ranked(d.get(key, []))[:n])
    return seen


def collect_sleepers(start, end, movie_providers, tv_providers, seen):
    earliest = (dt.date.fromisoformat(start) - dt.timedelta(days=NEW_WINDOW_DAYS)).isoformat()
    movies, tv = {}, {}
    ms, ts = new_stats(), new_stats()
    mq = dict(language="en-US", with_original_language=LANGUAGE, include_adult="false",
              sort_by="popularity.desc", **{"vote_count.gte": SLEEPER_MIN_VOTES_MOVIE,
                                           "vote_average.gte": SLEEPER_MIN_RATING})
    tq = dict(language="en-US", with_original_language=LANGUAGE, sort_by="popularity.desc",
              **{"vote_count.gte": SLEEPER_MIN_VOTES_TV, "vote_average.gte": SLEEPER_MIN_RATING,
                 "first_air_date.gte": start, "first_air_date.lte": end})
    mk = dict(earliest=earliest, min_votes=SLEEPER_MIN_VOTES_MOVIE, min_rating=SLEEPER_MIN_RATING, rich=True)
    tk = dict(min_votes=SLEEPER_MIN_VOTES_TV, min_rating=SLEEPER_MIN_RATING, rich=True)
    print("Movies: US theatrical")
    for r in fetch_all("/discover/movie", region=REGION, with_release_type=THEATRICAL_TYPES,
                       **{"release_date.gte": start, "release_date.lte": end}, **mq):
        _add(movies, r, "Theatrical", "movie", EXCLUDE_MOVIE_GENRES, ms, **mk)
    print("Movies: on a major US streamer")
    for r in fetch_all("/discover/movie", watch_region=REGION,
                       with_watch_providers="|".join(map(str, movie_providers)),
                       with_watch_monetization_types="flatrate",
                       **{"primary_release_date.gte": start, "primary_release_date.lte": end}, **mq):
        _add(movies, r, "Streaming", "movie", EXCLUDE_MOVIE_GENRES, ms, **mk)
    print("TV: networks and streamers")
    for r in fetch_all("/discover/tv", with_networks="|".join(map(str, NETWORKS)), **tq):
        _add(tv, r, None, "tv", EXCLUDE_TV_GENRES, ts, **tk)
    for r in fetch_all("/discover/tv", watch_region=REGION,
                       with_watch_providers="|".join(map(str, tv_providers)),
                       with_watch_monetization_types="flatrate", **tq):
        _add(tv, r, None, "tv", EXCLUDE_TV_GENRES, ts, **tk)
    found = (len(movies), len(tv))
    movies = [i for i in movies.values() if i["id"] not in seen["movie"]]
    tv = [i for i in tv.values() if i["id"] not in seen["tv"]]
    print("  %d movies and %d series passed the vote/rating bar; %d and %d were not on a monthly top list"
          % (found[0], found[1], len(movies), len(tv)))
    report_stats(ms)
    return ranked(movies)[:SLEEPER_SHOW_MOVIES], ranked(tv)[:SLEEPER_SHOW_TV]


def main_year():
    if not KEY:
        raise SystemExit("TMDB_API_KEY is not set.")
    env = os.environ.get("REPORT_YEAR", "").strip()
    year = int(env) if env else dt.datetime.now(dt.timezone.utc).year - 1
    if year < SLEEPER_FIRST_YEAR:
        print("No year-end report for %d (they start with %d)." % (year, SLEEPER_FIRST_YEAR))
        return
    start, end = year_window(year)
    print("Year-end report for %d (releases %s to %s)\n" % (year, start, end))
    try:
        print("Streaming providers (movies):")
        movie_providers = resolve_providers("movie")
        print("Streaming providers (TV):")
        tv_providers = resolve_providers("tv")
        movies, tv = collect_sleepers(start, end, movie_providers, tv_providers, shown_ids(start, end))
    except TMDBError as e:
        raise SystemExit("ERROR: %s" % e)
    DATA_DIR.mkdir(exist_ok=True)
    (DATA_DIR / ("year-%d.json" % year)).write_text(
        json.dumps({"year": year, "start": start, "end": end, "movies": movies, "tv": tv}, indent=1),
        encoding="utf-8")
    print("\nSaved %d movies and %d TV series for the %d year-end report." % (len(movies), len(tv), year))
    render()


def resolve_providers(kind):
    """Find streaming-provider IDs by name in TMDB's US list for 'movie' or 'tv'."""
    try:
        listing = api("/watch/providers/%s" % kind, watch_region=REGION).get("results", [])
    except TMDBError:
        listing = []
    if not listing:
        print("  Could not fetch the provider list; using built-in IDs.")
        return list(FALLBACK_PROVIDER_IDS)
    ids, missing = [], []
    for label, pats in PROVIDER_MATCH.items():
        hits = []
        for p in listing:
            n = p["provider_name"].lower()
            if any(w in n for w in SKIP_PROVIDER_WORDS):
                continue
            if any(n == pat if pat == "max" else n.startswith(pat) for pat in pats):
                hits.append(p)
        if hits:
            ids.extend(p["provider_id"] for p in hits)
            print("  %-12s %s" % (label, ", ".join("%s=%s" % (p["provider_id"], p["provider_name"]) for p in hits)))
        else:
            missing.append(label)
            print("  %-12s NOT FOUND" % label)
    if missing:
        print("  All provider names TMDB lists for the US (%s): %s"
              % (kind, "; ".join(sorted(p["provider_name"] for p in listing))))
    return sorted(set(ids))


def verify_networks():
    bad = []
    for nid, label in NETWORKS.items():
        try:
            actual = api("/network/%d" % nid).get("name", "?")
        except TMDBError:
            actual = "NOT FOUND"
        if actual.lower() != label.lower():
            bad.append("  %s (%s): TMDB says %s" % (label, nid, actual))
    print("TV networks: %d checked, %d differ%s" % (len(NETWORKS), len(bad), ":" if bad else ""))
    for b in bad:
        print(b)


# ----------------------------------------------------------------------------
# Page
# ----------------------------------------------------------------------------
CSS = """
:root{color-scheme:light dark;--bg:#fafaf8;--fg:#1c1c1a;--mut:#6b6b66;--line:#e3e2dc;--card:#fff;--acc:#b4402b}
@media(prefers-color-scheme:dark){:root{--bg:#161615;--fg:#ececea;--mut:#9a9a94;--line:#2c2c2a;--card:#1e1e1c;--acc:#e8826c}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:760px;margin:0 auto;padding:20px 16px 80px}
h1{font-size:1.5rem;margin:.2em 0}
.sub{color:var(--mut);font-size:.9rem;margin:0 0 12px}
.opts{font-size:.9rem;color:var(--mut);margin:0 0 8px}
details.month{background:var(--card);border:1px solid var(--line);border-radius:12px;margin:14px 0;padding:0 16px}
details.month>summary{font-size:1.15rem;font-weight:600;padding:14px 0;cursor:pointer}
details.month>summary span{color:var(--mut);font-weight:400;font-size:.9rem;margin-left:8px}
h3{font-size:.8rem;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);margin:18px 0 6px}
.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:6px 0 4px;font-size:.85rem;color:var(--mut)}
.bar button{font:inherit;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:6px 10px;cursor:pointer}
.bar button:active{background:var(--line)}
ul{list-style:none;margin:0;padding:0}
li{display:flex;gap:10px;padding:9px 0;border-top:1px solid var(--line)}
li:first-child{border-top:0}
li input,li .cb{flex:none;width:20px;height:20px;margin:2px 0 0}
li .c{min-width:0}
.t{font-weight:600}.y{color:var(--mut)}
.meta{display:block;font-size:.85rem;color:var(--mut);margin-top:2px}
.meta a{color:var(--acc);text-decoration:none;margin-right:10px}
.tag{font-size:.72rem;border:1px solid var(--line);border-radius:99px;padding:1px 8px;margin-left:6px;color:var(--mut)}
.have .tag.l,.added .tag.l{color:#2e7d4f;border-color:#2e7d4f}
li.added,li.have{opacity:.5}
li.added .t{text-decoration:line-through}
.hideadded li.added,.hideadded li.have{display:none}
details.more{margin:6px 0 14px}
details.more>summary{cursor:pointer;color:var(--acc);font-size:.9rem;padding:6px 0}
.empty{color:var(--mut);font-size:.9rem}
#toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:var(--fg);color:var(--bg);padding:9px 16px;border-radius:99px;font-size:.9rem;opacity:0;transition:opacity .2s;pointer-events:none}
#toast.on{opacity:.95}
"""

JS = r"""
(function(){
  var K='newreleases.added.v1', added={};
  try{added=JSON.parse(localStorage.getItem(K)||'{}')}catch(e){}
  function save(){try{localStorage.setItem(K,JSON.stringify(added))}catch(e){}}
  function key(li){return li.dataset.kind+':'+li.dataset.id}
  function counts(){document.querySelectorAll('section[data-kind]').forEach(function(sec){
    var n=sec.querySelectorAll('li input:checked').length, el=sec.querySelector('.n');
    if(el)el.textContent=n?n+' selected':'';});}
  function refresh(){
    document.querySelectorAll('li[data-id]').forEach(function(li){
      var a=!!added[key(li)], cb=li.querySelector('input'), u=li.querySelector('.undo'), t=li.querySelector('.tag.l');
      li.classList.toggle('added',a);
      if(cb){cb.disabled=a; if(a)cb.checked=false;}
      if(u)u.hidden=!a;
      if(t&&!li.classList.contains('have'))t.hidden=!a;
    });counts();}
  var toastEl=document.getElementById('toast'),tt;
  function toast(m){toastEl.textContent=m;toastEl.classList.add('on');clearTimeout(tt);tt=setTimeout(function(){toastEl.classList.remove('on')},1800);}
  function copy(text,msg){
    function fallback(){var x=document.createElement('textarea');x.value=text;document.body.appendChild(x);x.select();
      try{document.execCommand('copy');toast(msg)}catch(e){toast('Copy failed')}document.body.removeChild(x);}
    if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(text).then(function(){toast(msg)},fallback);}
    else fallback();}
  document.addEventListener('change',function(e){if(e.target.matches('li input'))counts();
    if(e.target.id==='hide')document.body.classList.toggle('hideadded',e.target.checked);});
  document.addEventListener('click',function(e){
    var u=e.target.closest('.undo');
    if(u){e.preventDefault();delete added[key(u.closest('li'))];save();refresh();return;}
    var b=e.target.closest('button[data-act]'); if(!b)return;
    var sec=b.closest('section'), picks=[].slice.call(sec.querySelectorAll('li input:checked')).map(function(c){return c.closest('li')});
    if(!picks.length){toast('Nothing selected');return;}
    var act=b.dataset.act;
    if(act==='names')copy(picks.map(function(li){return li.dataset.title}).join('\n'),'Copied '+picks.length+' name'+(picks.length>1?'s':''));
    else if(act==='ids')copy(picks.map(function(li){return li.dataset.id}).join('\n'),'Copied '+picks.length+' ID'+(picks.length>1?'s':''));
    else if(act==='added'){picks.forEach(function(li){added[key(li)]=1});save();refresh();toast('Marked '+picks.length+' as added');}
  });
  refresh();
})();
"""


def load_my_list():
    try:
        d = json.loads(MY_LIST.read_text())
        return set(d.get("movies", [])), set(d.get("tv", []))
    except (OSError, ValueError):
        return set(), set()


def _fmt_date(iso):
    try:
        d = dt.date.fromisoformat(iso)
        return "%s %d" % (d.strftime("%b"), d.day)
    except ValueError:
        return iso


def _row(item, kind, have):
    e = html.escape
    word = "movie" if kind == "movie" else "TV series"
    q = urllib.parse.quote_plus("%s %s %s" % (item["title"], item["year"], word))
    tmdb = "https://www.themoviedb.org/%s/%d" % ("movie" if kind == "movie" else "tv", item["id"])
    on_list = item["id"] in have
    tags = "".join('<span class="tag">%s</span>' % e(t) for t in item["tags"])
    tags += '<span class="tag l"%s>%s</span>' % ("" if on_list else " hidden", "on your list" if on_list else "added")
    box = '<span class="cb"></span>' if on_list else '<input type="checkbox" aria-label="select">'
    undo = "" if on_list else '<a href="#" class="undo" hidden>undo</a>'
    when = _fmt_date(item["date"])
    if item.get("rating"):
        when += " &middot; &#9733; %.1f (%s votes)" % (item["rating"], format(item.get("votes", 0), ","))
    return ('<li data-kind="%s" data-id="%d" data-title="%s"%s>%s<div class="c"><span class="t">%s</span> '
            '<span class="y">(%s)</span>%s<span class="meta">%s &middot; <a href="https://www.google.com/search?q=%s">Search</a>'
            '<a href="%s">TMDB</a>%s</span></div></li>'
            % (kind, item["id"], e(item["title"], quote=True), ' class="have"' if on_list else "",
               box, e(item["title"]), e(item["year"]), tags, when, q, tmdb, undo))


def ranked(items):
    return sorted(items, key=lambda i: (-i["popularity"], i["title"].lower()))


def _section(title, items, kind, have, show=None, missed=None):
    out = ['<section data-kind="%s"><h3>%s</h3>' % (kind, title)]
    if not items:
        out.append('<p class="empty">Nothing found.</p></section>')
        return "".join(out)
    out.append('<div class="bar"><button data-act="names">Copy names</button>'
               '<button data-act="ids">Copy IDs</button>'
               '<button data-act="added">Mark as added</button><span class="n"></span></div>')
    items = ranked(items)
    if show is None:
        show = SHOW_MOVIES if kind == "movie" else SHOW_TV
    if missed is None:
        missed = JUST_MISSED
    top, rest = items[:show], items[show:show + missed]
    out.append("<ul>%s</ul>" % "".join(_row(i, kind, have) for i in top))
    if rest:
        out.append('<details class="more"><summary>Just missed the cut (%d)</summary><ul>%s</ul></details>'
                   % (len(rest), "".join(_row(i, kind, have) for i in rest)))
    out.append("</section>")
    return "".join(out)


def render():
    have_movies, have_tv = load_my_list()
    months = sorted(DATA_DIR.glob("????-??.json"), reverse=True)
    blocks = []
    for f in sorted(DATA_DIR.glob("year-????.json"), reverse=True):
        d = json.loads(f.read_text())
        blocks.append(
            '<details class="month"><summary>%s year-end sleepers</summary>'
            '<p class="empty">Released %s to %s. Not on a monthly top list, but now popular and well rated.</p>%s%s</details>'
            % (d["year"], d["start"], d["end"],
               _section("Movies", d["movies"], "movie", have_movies, show=len(d["movies"]), missed=0),
               _section("TV series", d["tv"], "tv", have_tv, show=len(d["tv"]), missed=0)))
    for n, f in enumerate(months):
        d = json.loads(f.read_text())
        ym = f.stem
        label = "%s %s" % (calendar.month_name[int(ym[5:])], ym[:4])
        blocks.append(
            '<details class="month"%s><summary>%s</summary>%s%s</details>'
            % (" open" if n == 0 else "", label,
               _section("Movies", d["movies"], "movie", have_movies),
               _section("TV series", d["tv"], "tv", have_tv)))
    if not blocks:
        blocks.append('<p class="empty">No reports yet.</p>')
    page = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>New releases</title><style>%s</style></head><body><main>'
            '<h1>New releases</h1><p class="sub">English-language movies and new series, by release month. '
            'Each month lists the most popular titles first; a short "just missed the cut" list sits below.</p>'
            '<p class="opts"><label><input type="checkbox" id="hide"> Hide added and already-listed titles</label></p>'
            '%s</main><div id="toast"></div><script>%s</script></body></html>'
            % (CSS, "".join(blocks), JS))
    DOCS_DIR.mkdir(exist_ok=True)
    (DOCS_DIR / "index.html").write_text(page, encoding="utf-8")
    print("Page rebuilt from %d month(s)." % len(months))


# ----------------------------------------------------------------------------
def main():
    if "--render-only" in sys.argv:
        render()
        return
    if "--year" in sys.argv:
        main_year()
        return
    if not KEY:
        raise SystemExit("TMDB_API_KEY is not set.")
    ym = os.environ.get("REPORT_MONTH", "").strip() or previous_month()
    start, end = month_range(ym)
    print("Report month: %s (%s to %s)\n" % (ym, start, end))
    try:
        print("Streaming providers (movies):")
        movie_providers = resolve_providers("movie")
        print("Streaming providers (TV):")
        tv_providers = resolve_providers("tv")
        verify_networks()
        print()
        movies = collect_movies(start, end, movie_providers)
        tv = collect_tv(start, end, tv_providers)
    except TMDBError as e:
        raise SystemExit("ERROR: %s" % e)
    if not movies and not tv:
        raise SystemExit("ERROR: nothing came back for %s - something is probably wrong." % ym)
    print("\nFound %d movies and %d TV series before ranking." % (len(movies), len(tv)))
    movies = ranked(movies)[:SHOW_MOVIES + JUST_MISSED]
    tv = ranked(tv)[:SHOW_TV + JUST_MISSED]
    DATA_DIR.mkdir(exist_ok=True)
    (DATA_DIR / ("%s.json" % ym)).write_text(
        json.dumps({"month": ym, "movies": movies, "tv": tv}, indent=1), encoding="utf-8")
    print("Kept the top %d movies and %d TV series for %s (cutoff popularity: movies %.1f, TV %.1f)."
          % (len(movies), len(tv), ym, movies[-1]["popularity"] if movies else 0, tv[-1]["popularity"] if tv else 0))
    render()


if __name__ == "__main__":
    main()
